"""Pull and validate Hyperliquid core history for the recovery notebook."""

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import groupby, pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from oxa import DAY_MS

UTC = timezone.utc
MINUTE_MS = 60_000
MINUTES = DAY_MS // MINUTE_MS
DEPTH = 20
NODE_GRID_MS = 500
BOOK_GAP_MS = 3 * NODE_GRID_MS
TARGET_CREDITS = 2_500
BASE = "/v1/hyperliquid"
ROUTES = {
    "oi": "openinterest/{coin}",
    "funding": "funding/{coin}",
    "book": "orderbook/{coin}/history",
    "trades": "trades/{coin}",
}
# The order is the importer's asset_ctxs CSV order.
FIELDS = {
    "funding": ("funding", "funding_rate"),
    "open_interest": ("oi", "open_interest"),
    "prev_day_px": ("oi", "prev_day_price"),
    "day_ntl_vlm": ("oi", "day_ntl_volume"),
    "premium": ("funding", "premium"),
    "oracle_px": ("oi", "oracle_price"),
    "mark_px": ("oi", "mark_price"),
    "mid_px": ("oi", "mid_price"),
    "impact_bid_px": ("oi", "impact_bid_price"),
    "impact_ask_px": ("oi", "impact_ask_price"),
}


def ms(dt):
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    return (dt - epoch) // timedelta(milliseconds=1)


def midnight(day):
    return datetime.combine(day, time.min, tzinfo=UTC)


def utc_at(stamp):
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=stamp)


def iso(stamp):
    return utc_at(stamp).isoformat(timespec="milliseconds").replace(
        "+00:00", "Z"
    )


def check_parameters(start, end, coins, book_coins, book_days, plan):
    now = datetime.now(UTC)
    if not start < end <= now.date():
        raise SystemExit(
            "Choose START < END, with END no later than today UTC."
        )
    if plan not in {"free", "paid"}:
        raise SystemExit("Set PLAN to 'free' or 'paid'.")
    if plan == "free" and now - midnight(start) + timedelta(
        milliseconds=1
    ) > timedelta(days=30):
        raise SystemExit(
            "Free cannot read this START: the 30-day window rolls to the "
            "second. Choose a more recent START; paid plans can read older "
            "retained data (set PLAN = 'paid' only with a paid key)."
        )
    for symbols in (coins, book_coins):
        if len(symbols) != len(set(symbols)) or any(
            not re.fullmatch(r"[A-Za-z0-9_@-]+", coin) for coin in symbols
        ):
            raise SystemExit("Use unique Hyperliquid core symbols as listed.")
    if not (coins or book_coins):
        raise SystemExit("Choose at least one context or book symbol.")
    if book_days is not None and (
        type(book_days) is not int or book_days < 1
    ):
        raise SystemExit("BOOK_DAYS must be None or a positive integer.")


class History:
    def __init__(self, client, credit_limit):
        self.client = client
        self.credit_limit = credit_limit
        self.by_route = defaultdict(Counter)
        self.request_attempts = 0
        self.statuses = Counter()
        self.credit_header_pages = 0
        self.credit_header_delta = None
        adapter_send = client.session.send
        last_attempt = 0.0

        def counted_send(*args, **kwargs):
            nonlocal last_attempt
            # Sequential requests, paced below the Free 15 requests/s cap.
            sleep(max(0, 0.125 - (monotonic() - last_attempt)))
            last_attempt = monotonic()
            self.request_attempts += 1
            response = adapter_send(*args, **kwargs)
            self.statuses[response.status_code] += 1
            used = response.headers.get("x-credits-used", "")
            if response.ok and used.isdecimal():
                if self.credit_header_delta is None:
                    self.credit_header_delta = [int(used), int(used)]
                self.credit_header_delta[-1] = int(used)
                self.credit_header_pages += 1
            return response

        client.session.send = counted_send

    def get(self, dataset, path, query):
        client = self.client
        limit = self.credit_limit
        if limit is not None and client.credits >= limit:
            raise SystemExit(
                "Reached CREDIT_LIMIT before finishing. Reduce BOOK_DAYS "
                "or the symbols, or raise the limit if you intend to use "
                "more credits. Existing pages remain cached."
            )
        prev = client.credits
        fresh = client.fresh_credits
        body = client.get(path, query)
        self.by_route[dataset].update(
            pages=1,
            credits=client.credits - prev,
            fresh_credits=client.fresh_credits - fresh,
        )
        return body

    def rows(self, dataset, coin, start, end):
        fragment = ROUTES[dataset].format(coin=coin)
        path = f"{BASE}/{fragment}"
        query = {"start": start - 1, "end": end - 1, "limit": 1000}
        if dataset == "book":
            query["depth"] = DEPTH
        seen = set()
        previous = None
        while True:
            try:
                payload = self.get(dataset, path, query)
            except SystemExit as exc:
                if "Free keys read through yesterday UTC" in str(exc):
                    raise SystemExit(
                        "Free refused today's data (today_needs_build). "
                        "Use END at 00:00 UTC today or earlier."
                    ) from None
                raise
            data, meta = payload["data"], payload["meta"]
            assert payload["success"] is True and isinstance(data, list), path
            assert meta["count"] == len(data), f"Invalid page count: {path}"
            cursor = meta.get("next_cursor")
            more = meta["has_more"]
            assert more is bool(cursor), f"has_more/cursor mismatch: {path}"
            if more:
                assert data and cursor not in seen, f"Stuck cursor: {path}"
                seen.add(cursor)
            # Parse before filtering and before yielding anything.
            timed = [(row_time(row), row) for row in data]
            tail = timed[-1][0] if more and dataset == "book" else None
            for stamp, row in timed:
                assert start - 1 <= stamp < end, f"Out-of-window row: {path}"
                assert row["symbol"] == coin, f"Wrong symbol: {path}"
                if stamp == start - 1:
                    continue  # possible inclusive pre-roll; never exported
                assert previous is None or stamp >= previous, path
                if tail is not None and stamp == tail:
                    continue  # L2 timestamp-only cursor can split a tie
                previous = stamp
                yield stamp, row
            if not more:
                break
            if tail is not None:
                # Audit top-book continuation: start just before the cursor
                # to re-read the entire possibly clipped timestamp group.
                assert str(tail) == str(cursor), f"Not a time cursor: {path}"
                assert tail - 1 > query["start"], f"Stuck L2 boundary: {path}"
                query["start"] = tail - 1
            else:
                query["cursor"] = cursor

    def usage(self):
        c = self.client
        headers = self.credit_header_delta
        return {
            "credits_if_cache_empty": c.credits,
            "pages_if_cache_empty": c.requests,
            "credits_this_run": c.fresh_credits,
            "pages_from_api": c.fetched,
            "pages_from_cache": c.cache_hits,
            "http_attempts": self.request_attempts,
            "http_statuses": dict(self.statuses),
            "pages_with_account_credit_header": self.credit_header_pages,
            "account_credit_delta_after_first_response": (
                headers[-1] - headers[0] if headers is not None else None
            ),
            "by_route": dict(self.by_route),
        }


def row_time(row):
    value = row["timestamp"]
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.utcoffset() == timedelta(0), "Expected a UTC timestamp"
    assert parsed.microsecond % 1000 == 0, "Expected millisecond precision"
    return ms(parsed)


def measure(stamps, start):
    occupied = {(stamp - start) // MINUTE_MS for stamp in stamps}
    assert occupied <= set(range(MINUTES)), "Outside the UTC day"
    missing = sorted(set(range(MINUTES)) - occupied)
    intervals = []
    for _, group in groupby(enumerate(missing), key=lambda p: p[1] - p[0]):
        run = [value for _, value in group]
        a = start + run[0] * MINUTE_MS
        b = start + (run[-1] + 1) * MINUTE_MS
        intervals.append({"start": iso(a), "end_exclusive": iso(b),
                          "missing_minutes": len(run)})
    return {
        "rows_written": len(stamps),
        "minutes_covered": len(occupied),
        "minutes_missing": len(missing),
        "missing_minute_intervals": intervals,
        "max_inter_row_gap_ms": max(
            (b - a for a, b in pairwise(stamps)), default=None
        ),
    }


def unique_rows(rows):
    result = {}
    for stamp, row in rows:
        key = (row["symbol"], stamp)
        assert key not in result, f"Duplicate context join key: {key}"
        result[key] = row
    return result


def contexts(history, coin, start, end, day_writer):
    oi = unique_rows(history.rows("oi", coin, start, end))
    funding = unique_rows(history.rows("funding", coin, start, end))
    keys = sorted(oi.keys() & funding.keys())
    unmatched = {
        "open_interest_only": len(oi.keys() - funding.keys()),
        "funding_only": len(funding.keys() - oi.keys()),
    }
    print(f"  {coin} contexts: {len(keys):,} joined; unmatched {unmatched}")
    assert len(oi) == len(funding) == len(keys), (
        f"Join mismatch for {coin}: {unmatched}. No new outputs published."
    )
    stats = measure([stamp for _, stamp in keys], start)
    for interval in stats["missing_minute_intervals"]:
        a = row_time({"timestamp": interval["start"]})
        b = row_time({"timestamp": interval["end_exclusive"]})
        ids = set()
        for _, row in history.rows("trades", coin, a, b):
            trade_id = row["trade_id"]
            assert type(trade_id) in (int, str), "Invalid trade_id"
            ids.add(int(trade_id))
        interval["distinct_trade_ids"] = len(ids)
        print(f"    {interval['start']} to {interval['end_exclusive']}: "
              f"{len(ids):,} distinct trades")
    written = set()
    for key in keys:
        symbol, stamp = key
        # Keep the join exact; truncate only the exported time to seconds.
        time_text = utc_at(stamp).strftime("%Y-%m-%dT%H:%M:%SZ")
        assert time_text not in written, f"Repeated CSV second: {symbol}"
        written.add(time_text)
        streams = {"oi": oi[key], "funding": funding[key]}
        values = [streams[dataset].get(field)
                  for dataset, field in FIELDS.values()]
        assert all(values[i] is not None for i in (0, 1)), (
            f"Missing required funding or open interest: {symbol}"
        )
        day_writer.writerow([time_text, symbol, *values])
    return dict(stats, open_interest_rows=len(oi), funding_rows=len(funding),
                unmatched=unmatched)


def book_level(level):
    px, sz, n = (level[key] for key in ("px", "sz", "n"))
    try:
        finite = all(isinstance(value, str) and Decimal(value).is_finite()
                     for value in (px, sz))
    except InvalidOperation:
        finite = False
    assert finite, "Book px and sz must be finite decimal strings"
    assert type(n) is int, "Book order count must be an integer"
    return {"px": px, "sz": sz, "n": n}


def book(history, coin, start, end, stream):
    timestamps = []
    by_source = {"venue": [], "node": []}
    depth = {"bids": Counter(), "asks": Counter()}
    for stamp, row in history.rows("book", coin, start, end):
        source = row["source"]
        assert source in by_source, "Unexpected L2 source label"
        levels = []
        for side in ("bids", "asks"):
            entries = row[side]
            assert isinstance(entries, list) and len(entries) <= DEPTH
            depth[side][len(entries)] += 1
            levels.append([book_level(level) for level in entries])
        out = {
            "coin": coin, "time": stamp, "levels": levels, "source": source,
        }
        stream.write(json.dumps(out, separators=(",", ":")) + "\n")
        timestamps.append(stamp)
        by_source[source].append(stamp)
    stats = measure(timestamps, start)
    stats["rows_by_source"] = {
        name: len(stamps) for name, stamps in by_source.items()
    }
    stats["depth_histogram"] = depth
    stats["max_venue_inter_row_gap_ms"] = max(
        (b - a for a, b in pairwise(by_source["venue"])), default=None
    )
    stats["merged_gaps_over_threshold"] = [
        {"previous_row": iso(a), "next_row": iso(b), "gap_ms": b - a}
        for a, b in pairwise(timestamps) if b - a > BOOK_GAP_MS
    ]
    print(f"  {coin} book: {len(timestamps):,} snapshots")
    return stats


def dataset_totals(cells, label):
    subset = [c for c in cells if c["dataset"] == label]
    result = {
        "cells": len(subset),
        "rows_written": sum(c["rows_written"] for c in subset),
        "full_minute_cells": sum(c["minutes_covered"] == MINUTES
                                 for c in subset),
        "partial_cells": sum(0 < c["minutes_covered"] < MINUTES
                             for c in subset),
        "empty_cells": sum(c["minutes_covered"] == 0 for c in subset),
        "max_inter_row_gap_ms": max(
            (c["max_inter_row_gap_ms"] for c in subset
             if c["max_inter_row_gap_ms"] is not None), default=None,
        ),
    }
    if label == "book":
        result["rows_by_source"] = {
            name: sum(c["rows_by_source"][name] for c in subset)
            for name in ("venue", "node")
        }
        result["merged_gaps_over_threshold"] = sum(
            len(c["merged_gaps_over_threshold"]) for c in subset
        )
        result["max_venue_inter_row_gap_ms"] = max(
            (c["max_venue_inter_row_gap_ms"] for c in subset
             if c["max_venue_inter_row_gap_ms"] is not None), default=None,
        )
    else:
        result["unmatched_rows"] = sum(
            sum(c["unmatched"].values()) for c in subset
        )
        result["trade_check_windows"] = sum(
            len(c["missing_minute_intervals"]) for c in subset
        )
    return result


def write_summary(path, summary):
    path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")


def collect(history, latest, start, end, coins, book_coins, book_days, plan,
            data_dir=Path("data")):
    started_at = iso(ms(datetime.now(UTC)))
    days = [start + timedelta(days=i) for i in range((end - start).days)]
    book_start = start if book_days is None else max(
        start, end - timedelta(days=book_days)
    )
    cells = []
    data_dir.mkdir(exist_ok=True)
    # Publish raw files only after every symbol/day finishes validation.
    with TemporaryDirectory(prefix=".recovery-", dir=data_dir) as tmp:
        stage = Path(tmp)
        for day in days:
            print(day.isoformat(), flush=True)
            a = ms(midnight(day))
            b = a + DAY_MS
            compact = day.strftime("%Y%m%d")
            if coins:
                path = stage / "asset_ctxs" / f"{compact}.csv"
                path.parent.mkdir(exist_ok=True)
                with path.open("w", newline="", encoding="utf-8") as stream:
                    writer = csv.writer(stream, lineterminator="\n")
                    writer.writerow(["time", "coin", *FIELDS])
                    for coin in coins:
                        stats = contexts(history, coin, a, b, writer)
                        cells.append(dict(stats, day=str(day), coin=coin,
                                          dataset="contexts"))
            if book_coins and day >= book_start:
                for coin in book_coins:
                    path = stage / "market_data" / compact
                    path.mkdir(parents=True, exist_ok=True)
                    name = f"l2Book_{coin}.jsonl"
                    with (path / name).open("w", encoding="utf-8") as stream:
                        stats = book(history, coin, a, b, stream)
                    cells.append(dict(stats, day=str(day), coin=coin,
                                      dataset="book"))
        for source in stage.rglob("*"):
            if source.is_file():
                target = data_dir / source.relative_to(stage)
                target.parent.mkdir(parents=True, exist_ok=True)
                source.replace(target)

    usage = history.usage()
    cfg = {
        "archive_latest_day": latest,
        "start": str(start),
        "end_exclusive": str(end),
        "utc_days": len(days),
        "coins": list(coins),
        "book_coins": list(book_coins),
        "book_days_parameter": book_days,
        "book_start": str(book_start) if book_coins else None,
        "book_days_queried": (end - book_start).days if book_coins else 0,
    }
    receipt_path = data_dir / "cache" / "cold-run-receipt.json"
    cold = None
    if usage["pages_from_cache"] == 0:
        cold = {"started_at": started_at, "usage": usage}
        write_summary(receipt_path, {"config": cfg, "run": cold})
    elif receipt_path.exists():
        previous = json.loads(receipt_path.read_text(encoding="utf-8"))
        if previous["config"] == cfg and all(
            usage[k] == previous["run"]["usage"][k]
            for k in ("credits_if_cache_empty", "pages_if_cache_empty")
        ):
            cold = previous["run"]
    return dict(
        cfg, run_started_at=started_at, usage=usage, cold_run=cold,
        plan_assumptions={
            "selected_guard": plan, "free_rolling_days": 30,
            "free_daily_boundary_utc": "00:00",
            "free_credits_per_month": 50_000,
            "free_requests_per_second": 15,
            "free_concurrent_queries": 3,
            "default_credit_target": TARGET_CREDITS,
            "run_credit_limit": history.credit_limit,
            "rows_per_credit": 1_000, "minimum_credits_per_page": 1,
        },
        minutes_per_day=MINUTES, context_columns=["time", "coin", *FIELDS],
        book_depth_cap_per_side=DEPTH, node_grid_ms=NODE_GRID_MS,
        merged_book_gap_threshold_ms=BOOK_GAP_MS,
        totals={label: dataset_totals(cells, label)
                for label in ("contexts", "book")},
        checks={
            "half_open_window": True, "exact_context_join": True,
            "depth_and_finite_book_decimals": True, "page_integrity": True,
        },
        cells=cells,
    )
