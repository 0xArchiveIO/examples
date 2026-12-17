"""Write one UTC day of BTC five-minute closes for BSE.py."""

import argparse
import csv
import math
from datetime import date
from io import BytesIO
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import pandas as pd

SAMPLE = (
    "https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample"
    "/resolve/073f382fd037b01dd42d0f2acd17489c0f9aa5b5"
)
VENUES = {"hyperliquid": "HL", "lighter": "Lighter"}


def five_minute_closes(candles, day):
    minutes = pd.date_range(day, periods=1440, freq="min", tz="UTC")
    times = pd.to_datetime(candles["timestamp"], utc=True)
    if times.duplicated().any() or not times.isin(minutes).all():
        raise ValueError(f"Expected distinct UTC minutes on {day}.")
    prices = candles.set_index(times)["close"]
    if not all(math.isfinite(p) and p > 0 for p in prices):
        raise ValueError("Expected positive, finite BTC closes.")

    # The 00:00 bar closes with the 00:04 candle. Leave a missing final
    # minute empty rather than substituting an earlier price.
    closes = prices.reindex(minutes).resample("5min").last(skipna=False).dropna()
    if closes.nunique() < 2:
        raise ValueError("BSE needs at least two distinct closing prices.")
    return closes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venue", choices=VENUES, default="hyperliquid")
    parser.add_argument("--date", type=date.fromisoformat, default="2026-11-12",
                        help="UTC day, 2026-11-09 through 2026-11-15")
    args = parser.parse_args()
    day = args.date
    if not date(2026, 11, 9) <= day <= date(2026, 11, 15):
        parser.error(f"{day} is not in the sample. Choose 2026-11-09 through 2026-11-15.")

    url = f"{SAMPLE}/{args.venue}/candles_1m/BTC/{day}.parquet"
    try:
        with urlopen(url, timeout=60) as response:
            data = BytesIO(response.read())
        candles = pd.read_parquet(data, columns=["timestamp", "close"])
        closes = five_minute_closes(candles, day)
    except (URLError, OSError, ValueError) as exc:
        parser.error(f"Could not load {args.venue} BTC for {day}: {exc}")

    path = Path(f"offset_BTC_{VENUES[args.venue]}_{day:%Y%m%d}.csv")
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        # Match the example shipped with BSE. Only Date and Close are read.
        writer.writerow(["Date", "Close", "% Change", "% Change vs Average", "Volume", "", "", ""])
        for start, price in closes.items():
            writer.writerow([f"{start:%Y-%m-%dT%H:%M:%S}.000Z", f"{price:,.2f}"] + [""] * 6)
    print(f"{args.venue} BTC {day} UTC: {len(candles)} one-minute candles, "
          f"{len(closes)} five-minute closes ({288 - len(closes)} missing)")
    print(f"{path}: first {closes.iloc[0]:,.2f}, last {closes.iloc[-1]:,.2f}")


if __name__ == "__main__":
    main()
