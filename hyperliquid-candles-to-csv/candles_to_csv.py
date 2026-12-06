"""Download Hyperliquid or Lighter OHLCV candles for a window of whole UTC days to CSV.

    export OXARCHIVE_API_KEY=0xa_...
    python candles_to_csv.py                         # Hyperliquid BTC, 1m, the 29 whole UTC days before today
    python candles_to_csv.py --coin ETH --interval 5m
    python candles_to_csv.py --coin xyz:TSLA         # HIP-3 builder perp on Hyperliquid
    python candles_to_csv.py --family lighter --coin BTC
    python candles_to_csv.py --no-compare            # skip the Hyperliquid candleSnapshot comparison

Writes data/<family>_<coin>_<interval>.csv, output/<family>_<coin>_<interval>.png
and output/summary.json.
"""
import argparse
import json
import os
from datetime import datetime, timezone
from urllib.parse import quote

import pandas as pd
import requests

import oxa

# Route family -> REST path. HIP-3 markets are builder-deployed perps on Hyperliquid, not a separate venue.
ROUTES = {
    "hyperliquid": "/v1/hyperliquid/candles/{coin}",
    "hip3": "/v1/hyperliquid/hip3/candles/{coin}",
    "lighter": "/v1/lighter/candles/{coin}",
}
FAMILY = {
    "hyperliquid": ("Hyperliquid", "Hyperliquid core perps"),
    "hip3": ("Hyperliquid", "Hyperliquid HIP-3 builder perps"),
    "lighter": ("Lighter", "Lighter mainnet"),
}
STEP_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
           "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000}
COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "quote_volume", "trade_count"]
EPOCH = pd.Timestamp(0, tz="UTC")


def to_ms(times):
    return ((times - EPOCH) // pd.Timedelta(milliseconds=1)).astype("int64")


def archive_candles(client, family, coin, interval, start, end):
    rows = client.pages(
        ROUTES[family].format(coin=quote(coin, safe=":")),
        {"interval": interval, "start": start, "end": end - 1, "limit": 10_000},  # API ends are inclusive
        kind="candles",
    )
    df = pd.DataFrame(list(rows))
    if df.empty:
        return df
    absent = [c for c in COLUMNS if c not in df.columns]
    if absent:
        raise SystemExit(f"Candle rows are missing fields: {', '.join(absent)}")
    df = df[COLUMNS].copy()
    raw_ts = df["timestamp"]
    df["timestamp"] = pd.to_datetime(raw_ts, utc=True, format="ISO8601", errors="coerce")
    if df["timestamp"].isna().any():
        bad_ts = int(df["timestamp"].isna().sum())
        raise SystemExit(f"{bad_ts} candle rows have a null or unparseable timestamp; stopping.")
    for c in COLUMNS[1:]:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    if df[COLUMNS[1:]].isna().any().any():
        raise SystemExit("Candle rows contain non-numeric OHLCV values.")
    bad = (df["high"] < df[["open", "close", "low"]].max(axis=1)) | (df["low"] > df[["open", "close"]].min(axis=1))
    if bad.any():
        raise SystemExit(f"{int(bad.sum())} candles have high below or low above open/close.")
    # Keep the window half-open, [start, end), so back-to-back runs never overlap.
    lo, hi = pd.Timestamp(start, unit="ms", tz="UTC"), pd.Timestamp(end, unit="ms", tz="UTC")
    df = df[(df["timestamp"] >= lo) & (df["timestamp"] < hi)].drop_duplicates()
    if df["timestamp"].duplicated().any():
        raise SystemExit("The API returned two different candles for the same timestamp.")
    return df.sort_values("timestamp").reset_index(drop=True)


def expected_slots(df, interval, start, end):
    """Every interval open in [start, end). Intervals up to 1d align to UTC midnight;
    weekly candles are anchored on the first returned candle's open."""
    step = STEP_MS[interval]
    ms = to_ms(df["timestamp"])
    anchor = int(ms.iloc[0]) % step if interval == "1w" else 0
    if ((ms - anchor) % step != 0).any():
        raise SystemExit(f"Some candles do not open on the {interval} grid.")
    first = start + (anchor - start) % step
    return pd.DatetimeIndex(pd.to_datetime(list(range(first, end, step)), unit="ms", utc=True))


def gap_runs(missing, step_ms):
    """Contiguous runs of missing interval opens: [[start, length in intervals], ...]."""
    runs = []
    step = pd.Timedelta(milliseconds=step_ms)
    for t in missing:
        if runs and t - runs[-1][0] == step * runs[-1][1]:
            runs[-1][1] += 1
        else:
            runs.append([t, 1])
    return runs


class InvalidNative(ValueError):
    """A candleSnapshot reply that parsed as JSON but is not a list of candles with open times."""


def native_candles(coin, interval, start, end):
    """Hyperliquid's own info endpoint (candleSnapshot), filtered locally to [start, end)."""
    r = requests.post(
        "https://api.hyperliquid.xyz/info",
        json={"type": "candleSnapshot",
              "req": {"coin": coin, "interval": interval, "startTime": start, "endTime": end}},
        timeout=60,
    )
    r.raise_for_status()
    body = r.json()
    if not isinstance(body, list):
        raise InvalidNative("the response is not a list")
    if not body:
        return pd.DataFrame({"timestamp": pd.DatetimeIndex([], tz="UTC")})  # zero candles
    opens = [row.get("t") if isinstance(row, dict) else None for row in body]
    if any(isinstance(t, bool) or not isinstance(t, int) for t in opens):
        raise InvalidNative("a row has no integer open time t")
    df = pd.DataFrame({"timestamp": pd.to_datetime(opens, unit="ms", utc=True)})
    return df[(df["timestamp"] >= pd.Timestamp(start, unit="ms", tz="UTC"))
              & (df["timestamp"] < pd.Timestamp(end, unit="ms", tz="UTC"))]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--family", "--venue", dest="family", choices=ROUTES, default=None,
                    help="hyperliquid (core perps), hip3 (builder perps on Hyperliquid) or lighter "
                         "(default: hip3 for dex:COIN, else hyperliquid)")
    ap.add_argument("--coin", default="BTC")
    ap.add_argument("--interval", default="1m", choices=STEP_MS)
    ap.add_argument("--days", type=int, default=29, help="1 to 30 whole UTC days (default 29)")
    ap.add_argument("--end", default=None, help="Exclusive UTC end date, YYYY-MM-DD (default: today 00:00 UTC)")
    ap.add_argument("--no-compare", action="store_true",
                    help="Skip the live Hyperliquid candleSnapshot request")
    args = ap.parse_args()
    family = args.family or ("hip3" if ":" in args.coin else "hyperliquid")
    venue, family_label = FAMILY[family]

    start, end = oxa.window(args.days, args.end)
    client = oxa.Client()
    df = archive_candles(client, family, args.coin, args.interval, start, end)
    if df.empty:
        raise SystemExit("No candles returned for that market and window.")

    step = STEP_MS[args.interval]
    slots = expected_slots(df, args.interval, start, end)
    returned = pd.DatetimeIndex(df["timestamp"])
    missing = slots.difference(returned)
    # Every returned open is an expected slot, and returned plus missing accounts for every slot.
    if not returned.isin(slots).all() or len(returned) + len(missing) != len(slots):
        raise SystemExit(f"Candle opens do not reconcile with the {args.interval} grid; no CSV written.")
    runs = gap_runs(missing, step)

    # Write the CSV only after the grid, uniqueness and completeness checks above have passed.
    os.makedirs("data", exist_ok=True)
    os.makedirs("output", exist_ok=True)
    slug = f"{family}_{quote(args.coin.replace(':', '-'), safe='')}_{args.interval}"
    df.to_csv(f"data/{slug}.csv", index=False)

    native, compare_status, requested_at = pd.DataFrame(), "not available for Lighter", None
    if family != "lighter":
        compare_status = "skipped (--no-compare)"
        if not args.no_compare:
            requested_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            try:
                native = native_candles(args.coin, args.interval, start, end)
                compare_status = "ok"
            except InvalidNative as exc:
                compare_status = f"invalid native response ({exc})"
            except (requests.RequestException, ValueError, KeyError) as exc:
                compare_status = f"unavailable ({type(exc).__name__})"
            if compare_status != "ok":
                print(f"Skipping the candleSnapshot comparison: {compare_status}.")
    compared = compare_status == "ok"
    native_set = pd.DatetimeIndex(native["timestamp"]) if len(native) else pd.DatetimeIndex([], tz="UTC")
    native_first = native_set.min() if len(native_set) else None
    with_first = compared and native_first is not None

    summary = {
        "market": args.coin,
        "venue": venue,
        "family": family_label,
        "interval": args.interval,
        "window": [oxa.iso(start), oxa.iso(end)],
        "intervals_in_window": len(slots),
        "candles_from_0xarchive": int(len(df)),
        "intervals_without_a_candle": len(missing),
        "missing_interval_run_count": len(runs),
        "missing_interval_runs": [{"start": t.strftime("%Y-%m-%d %H:%M UTC"), "intervals": n} for t, n in runs],
        "days_with_a_missing_interval": int(pd.Index(missing.date).nunique()),
        "hyperliquid_candleSnapshot": {
            "status": compare_status,
            "requested_at": requested_at,
            "candles_in_window": int(len(native_set)) if compared else None,
            "first_candle": native_first.strftime("%Y-%m-%d %H:%M UTC") if with_first else None,
            "missing_intervals_after_its_first_candle": int((missing >= native_first).sum()) if with_first else None,
            "missing_intervals_it_returned_a_candle_for": int(missing.isin(native_set).sum()) if compared else None,
        },
        "usage": client.receipt(),
    }
    with open("output/summary.json", "w") as fh:
        json.dump(summary, fh, indent=2)
    print(json.dumps(summary, indent=2))

    plt = oxa.style()
    fig, axes = plt.subplots(
        2 if compared else 1, 1, figsize=(10, 5.6 if compared else 4.4), sharex=True,
        gridspec_kw={"height_ratios": [4, 1.1]} if compared else None,
    )
    ax = axes[0] if compared else axes
    # Reindex on every interval open so a missing candle breaks the line instead of bridging it.
    close = df.set_index("timestamp")["close"].reindex(slots)
    ax.plot(close.index, close.to_numpy(), color=oxa.INK, linewidth=0.8)
    first_day = pd.Timestamp(start, unit="ms", tz="UTC")
    last_day = pd.Timestamp(end - oxa.DAY_MS, unit="ms", tz="UTC")
    ax.set_title(f"{venue} {args.coin}, {args.interval} closes, {first_day:%b %-d} to {last_day:%b %-d, %Y} (UTC)")
    ax.set_ylabel("Close")
    oxa.thousands(ax)

    if compared:
        cov = axes[1]
        # Each bar runs from the first returned open to the last returned candle's close.
        window_end = pd.Timestamp(end, unit="ms", tz="UTC")
        span = pd.Timedelta(milliseconds=step)
        t0 = df["timestamp"].min()
        t1 = min(df["timestamp"].max() + span, window_end)
        cov.barh(1, t1 - t0, left=t0, height=0.55, color=oxa.GREEN)
        cov.text(t0, 1, f"  0xArchive: {len(df):,} candles", va="center", color="white", fontsize=11,
                 weight="bold")
        if native_first is not None:
            native_end = min(native_set.max() + span, window_end)
            cov.barh(0, native_end - native_first, left=native_first, height=0.55, color=oxa.MUTED)
            cov.text(native_first, 0, f"Hyperliquid candleSnapshot: {len(native_set):,} candles, "
                     f"first {native_first:%b %-d %H:%M} UTC  ", va="center", ha="right", color=oxa.INK, fontsize=11)
        else:
            cov.text(t0, 0, "  Hyperliquid candleSnapshot: 0 candles", va="center", color=oxa.INK, fontsize=11)
        cov.set_yticks([])
        cov.set_ylim(-0.6, 1.6)
        cov.grid(False)
        cov.spines["left"].set_visible(False)
        cov.set_title("Candles returned: first open to last close; internal gaps not shown",
                      fontsize=12, pad=6)
        ax = cov
    oxa.date_axis(ax)
    ax.set_xlim(pd.Timestamp(start, unit="ms", tz="UTC"), pd.Timestamp(end, unit="ms", tz="UTC"))
    note = f"Window {summary['window'][0]} to {summary['window'][1]}, end exclusive. Data: 0xArchive REST API"
    if compared:
        note += f"; Hyperliquid info endpoint, requested {requested_at}"
    oxa.source_note(fig, note + ".")
    fig.tight_layout()
    fig.savefig(f"output/{slug}.png")
    print(f"\nSaved data/{slug}.csv and output/{slug}.png ({client.receipt()})")


if __name__ == "__main__":
    main()
