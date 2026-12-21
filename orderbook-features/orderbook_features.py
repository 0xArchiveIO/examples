"""Build one row per public top-10 snapshot. No API key or look-ahead."""

import argparse
import csv
import hashlib
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from time import sleep
from urllib.error import HTTPError, URLError
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

import pyarrow as pa
import pyarrow.parquet as pq

BASE = ("https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample/"
        "resolve/073f382fd037b01dd42d0f2acd17489c0f9aa5b5/")
MANIFEST_SHA256 = "088db8da871b627e9f0d57b5d3288a7140b87f90b7978389edf16877b612b3e0"
BANDS = (10, 25, 50)
SCHEMA = pa.schema([
    ("timestamp", pa.timestamp("ms", tz="UTC")), ("venue", pa.string()), ("coin", pa.string()),
    *[(key, pa.float64()) for key in ("best_bid", "best_ask", "mid", "spread_bps")],
    *[(f"depth_{b}bps_{side}", pa.float64()) for b in BANDS for side in ("bid", "ask")],
    ("imbalance", pa.float64()),
], metadata={"source": BASE, "depth": "At most 10 levels per side. Band depth can be understated."})


def features(book, family):
    # Compare decimal strings exactly at each boundary before writing floats.
    bids, asks = ([(Decimal(p["px"]), Decimal(p["sz"])) for p in book[side]]
                  for side in ("bids", "asks"))
    bid = max(price for price, _ in bids)
    ask = min(price for price, _ in asks)
    mid = (bid + ask) / 2
    row = {
        "timestamp": datetime.fromisoformat(book["timestamp"].replace("Z", "+00:00")),
        "venue": "hyperliquid" if family == "hyperliquid_hip3" else family,
        "coin": book["symbol"],
        "best_bid": float(bid), "best_ask": float(ask), "mid": float(mid),
        "spread_bps": float(10000 * (ask - bid) / mid),
    }
    for b in BANDS:
        width = mid * b / 10000
        # Some Lighter quotes cross. Use both bounds even on those snapshots.
        low, high = mid - width, mid + width
        buy = sum(size for price, size in bids if low <= price <= high)
        sell = sum(size for price, size in asks if low <= price <= high)
        row[f"depth_{b}bps_bid"] = float(buy)
        row[f"depth_{b}bps_ask"] = float(sell)
        if b == 10:
            row["imbalance"] = float((buy - sell) / (buy + sell)) if buy + sell else None
    return row


def download(path):
    request = Request(BASE + path, headers={"User-Agent": "0xarchive-examples/orderbook-features"})
    retries = 0
    while True:
        try:
            with urlopen(request, timeout=60) as response:
                return response.read()
        except (URLError, TimeoutError, ConnectionError) as exc:
            if retries == 2 or (isinstance(exc, HTTPError) and exc.code < 500):
                raise
            sleep(2 ** retries)
            retries += 1


def read_sample(path, checksum, root):
    data = download(path) if root is None else (root / path).read_bytes()
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"Checksum mismatch: {path}")
    return data


def build(output, root=None):
    manifest = read_sample("manifest.csv", MANIFEST_SHA256, root)
    total = 0
    # A failed download must not leave a partial file at the destination.
    with TemporaryDirectory(dir=output.parent) as tmp:
        target = Path(tmp) / output.name
        with pq.ParquetWriter(target, SCHEMA, compression="zstd") as writer:
            for item in csv.DictReader(manifest.decode().splitlines()):
                if item["dataset"] != "orderbook_top10_10s":
                    continue
                data = read_sample(item["file"], item["sha256"], root)
                books = pq.read_table(pa.BufferReader(data), columns=["timestamp", "symbol", "bids", "asks"])
                if len(books) != int(item["rows"]):
                    raise ValueError(f"Row count mismatch: {item['file']}")
                rows = [features(book, item["venue"]) for book in books.to_pylist()]
                writer.write_table(pa.Table.from_pylist(rows, schema=SCHEMA))
                total += len(rows)
        target.replace(output)
    return total


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, help="Local sample root instead of downloading from Hugging Face")
    parser.add_argument("--output", type=Path, default=Path("orderbook_features.parquet"))
    args = parser.parse_args()
    print(f"{build(args.output, args.sample):,} snapshots written to {args.output}")
