"""Did the widest Hyperliquid/Lighter funding gaps pay over the next week?

    python spread_payoff.py
    python spread_payoff.py --min-oi 0 --rank-hours 72  # no API key
    python spread_payoff.py --start 2026-01-05 --end 2026-12-29

Funding is modeled at equal fixed USD notionals, in basis points of one leg.
Order book costs, price-gap P&L and contracts delisted before the run are not included.
The default uses the last four complete weeks on the 29-full-day grid, with
open interest limited to hours the Free plan can read. Use explicit dates and
Build or above to read older open interest. Set OXARCHIVE_API_KEY for a nonzero floor.
Allow around 8–12 minutes cold for a month and around 1½ hours or more for a
full year at 100 markets; native funding is rate limited. Pages resume from data/cache/.
"""
import argparse
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
from statistics import fmean, median
import time
from urllib.parse import quote

import requests

import oxa
from settlements import HOUR, HL_URL, LT_URL, Settlements

CACHE = Path("data/cache")
OUTPUT = Path("output/spread_payoff.json")
HL, LT = "hyperliquid", "lighter"
DAY = 24  # All scoring timestamps are Unix hours, not milliseconds.
RATE_SCALE = 10**12  # Below native rate precision; avoid floating-point tie noise.
EPOCH = date(1970, 1, 1)


def hour_iso(hour):
    return datetime.fromtimestamp(hour * 3600, timezone.utc).isoformat(timespec="minutes")


def starts(start, end, held):
    # The final settlement must be strictly before the exclusive end.
    return range(start, end - held, held)


def one_side_usd(venue, row):
    oi = float(row["open_interest"])
    if venue == HL:
        mark = float(row["mark_price"] or 0)
        if not math.isfinite(mark) or mark <= 0:
            return None
        oi = oi / 2 * mark
    return oi if math.isfinite(oi) and oi >= 0 else None


def meets_floor(series, t, floor):
    for hour in range(t - 1, t - 73, -1):
        if hour in series:
            value = series[hour]
            return value is not None and value >= floor
    return False


def score(rates, oi, start, end, *, top=10, days_held=7, min_oi=1_000_000,
          fee_bps=9, rank_hours=1):
    """Score {HL symbol: (HL series, Lighter series)} rates and one-sided USD OI."""
    held = days_held * DAY
    gaps = {coin: {h: round(a * RATE_SCALE) - round(lighter[h] * RATE_SCALE)
                   for h, a in hl.items() if h in lighter}
            for coin, (hl, lighter) in rates.items()}
    by_start = []
    for t in starts(start, end, held):
        eligible = []
        for coin, ds in gaps.items():
            if not ds.get(t):
                continue
            if min_oi and not all(meets_floor(s, t, min_oi) for s in oi[coin]):
                continue
            try:
                signal = sum(ds[h] for h in range(t - rank_hours + 1, t + 1))
                paid = sum(ds[h] for h in range(t + 1, t + held + 1))
            except KeyError:
                continue  # No imputed settlements, including in the ranking window.
            if signal:
                eligible.append((abs(signal), coin, {
                    "symbol": coin,
                    "short": HL if signal > 0 else LT,
                    "showed_bps": abs(ds[t]) * held / (RATE_SCALE // 10_000),
                    "paid_bps": (paid if signal > 0 else -paid) / (RATE_SCALE // 10_000),
                }))
        ranked = sorted(eligible, key=lambda x: (-x[0], x[1]))
        picks = [pick for _, _, pick in ranked[:top]] if len(ranked) >= top else []
        by_start.append({"date": hour_iso(t), "eligible": len(ranked), "picks": picks,
                         "median_showed_bps": median(p["showed_bps"] for p in picks) if picks else None,
                         "median_paid_bps": median(p["paid_bps"] for p in picks) if picks else None})
    picks = [pick for row in by_start for pick in row["picks"]]
    counts = [row["eligible"] for row in by_start]
    paid = [p["paid_bps"] for p in picks]
    skipped = sum(not row["picks"] for row in by_start)
    return {
        "window": [hour_iso(start), hour_iso(end)], "top": top, "days_held": days_held,
        "min_oi_usd": min_oi, "fee_bps": fee_bps, "rank_hours": rank_hours,
        "starts": len(by_start) - skipped, "skipped_starts": skipped, "picks": len(picks),
        "eligible_per_start": {name: fn(counts) if counts else None
                               for name, fn in (("min", min), ("median", median), ("max", max))},
        "median_showed_bps": median(p["showed_bps"] for p in picks) if picks else None,
        "median_paid_bps": median(paid) if paid else None,
        "mean_paid_bps": fmean(paid) if paid else None,
        "share_above_fee": sum(v > fee_bps for v in paid) / len(paid) if paid else None,
        "share_below_zero": sum(v < 0 for v in paid) / len(paid) if paid else None,
        "contracts": {coin: {"first_paired_settlement_in_read": hour_iso(min(ds)) if ds else None}
                      for coin, ds in gaps.items()},
        "by_start": by_start,
    }


class PacedVenueSession(requests.Session):
    """Pace actual Hyperliquid requests, including retries, not cache hits."""
    def __init__(self):
        super().__init__()
        self.last_hl = float("-inf")

    def request(self, method, url, *args, **kwargs):
        if url == HL_URL:
            # A 16-day page has <=384 rows: budget 40 weight per request.
            # 2.25 s spacing keeps the script below 1,200 weight/minute.
            time.sleep(max(0, 2.25 - (time.monotonic() - self.last_hl)))
            self.last_hl = time.monotonic()
        return super().request(method, url, *args, **kwargs)


def active_pairs(venue):
    universe, ctxs = venue.get("hl-core-meta", HL_URL, lambda _: False,
                               json={"type": "metaAndAssetCtxs"})
    details = venue.get("lighter-details", LT_URL + "/orderBookDetails", lambda _: False)
    lt = {r["symbol"]: r for r in details["order_book_details"]
          if r["market_type"] == "perp" and r["status"] == "active"}
    pairs = {}
    for row, ctx in zip(universe["universe"], ctxs, strict=True):
        coin = row["name"]
        if row.get("isDelisted"):
            continue
        match = lt.get(coin) or (lt.get("1000" + coin[1:]) if coin.startswith("k") else None)
        if match:
            h, l = float(ctx["markPx"] or 0), float(match["mark_price"] or 0)
            if min(h, l) > 0 and max(h, l) / min(h, l) <= 1.10:
                pairs[coin] = (match["symbol"], match["market_id"])
    venue.market_ids = {h: market for h, (_, market) in pairs.items()}
    return dict(sorted(pairs.items()))


def oi_hours(client, venue, coin, start, end, market_id=None):
    if start >= end:
        return {}
    path = f"/v1/{venue}/openinterest/{quote(coin, safe='')}"
    result = {}
    for row in client.pages(path, {"start": start * HOUR, "end": end * HOUR - 1,
                                   "interval": "1h", "limit": 1000}):
        if market_id is not None and row.get("market_id") != market_id:
            continue  # Do not join a previous Lighter listing under the same name.
        h = int(datetime.fromisoformat(row["timestamp"]).timestamp()) // 3600
        if start <= h < end:
            if h in result:
                raise ValueError(f"Duplicate OI hour: {venue} {coin} at {hour_iso(h)}")
            result[h] = one_side_usd(venue, row)
    return result


def parse_args():
    parser = argparse.ArgumentParser(description="Did the widest funding gaps pay?")
    parser.add_argument("--start", type=date.fromisoformat, help="UTC date, YYYY-MM-DD")
    parser.add_argument("--end", type=date.fromisoformat, help="Exclusive UTC date, YYYY-MM-DD")
    parser.add_argument("--top", type=int, default=10, help="Widest gaps per start")
    parser.add_argument("--days-held", type=int, default=7)
    parser.add_argument("--min-oi", type=float, default=1_000_000, help="USD per venue; 0 skips OI")
    parser.add_argument("--fee-bps", type=float, default=9, help="Round trip: 4.5 in/out on HL, 0 on Lighter Standard")
    parser.add_argument("--rank-hours", type=int, default=1, help="Trailing settled hours for ranking and side")
    args = parser.parse_args()
    today = datetime.now(timezone.utc).date()
    end = ((args.end or today) - EPOCH).days * DAY
    start = (args.start - EPOCH).days * DAY if args.start else end - 29 * DAY
    if args.end and args.end > today:
        parser.error("--end must be today UTC or earlier")
    if min(args.days_held, args.top, args.rank_hours) < 1 or start >= end:
        parser.error("--top, --days-held and --rank-hours must be positive, and --start before --end")
    if any(not math.isfinite(v) or v < 0 for v in (args.min_oi, args.fee_bps)):
        parser.error("--min-oi and --fee-bps must be finite and nonnegative")
    return args, start, end


def main():
    args, start, end = parse_args()
    clock = time.monotonic()
    grid = starts(start, end, args.days_held * DAY)
    client = oxa.Client(str(CACHE)) if args.min_oi and grid else None
    if client:
        get = client.session.get

        def paced(*pos, **kw):
            time.sleep(0.08)  # Cache hits are free of network pacing.
            return get(*pos, **kw)

        client.session.get = paced
    venue = Settlements(CACHE)
    venue.session.close()
    venue.session = PacedVenueSession()
    pairs = active_pairs(venue)
    print(f"{len(pairs)} price-screened active pairs; {len(grid)} candidate starts.", flush=True)
    rates = {coin: ({}, {}) for coin in pairs}
    oi = {}
    read_start = start - args.rank_hours + 1
    read_end = grid[-1] + args.days_held * DAY + 1 if grid else start
    for coin, (lighter, market_id) in pairs.items():
        if not grid:
            break
        ds = venue.rates(coin, read_start * HOUR, read_end * HOUR)
        rates[coin] = ({h // HOUR: r for h, r in ds[HL].items()},
                       {h // HOUR: r for h, r in ds[LT].items()})
        if client:
            oi_start = grid[0] - 72
            if args.start is None and args.end is None:
                # Only request whole hours inside Free's rolling 30-day limit.
                # A minute of headroom covers the request and ordinary retries.
                oi_start = max(oi_start, (int(time.time()) + 60) // 3600 + 1 - 30 * DAY)
            oi[coin] = (oi_hours(client, HL, coin, oi_start, grid[-1]),
                        oi_hours(client, LT, lighter, oi_start, grid[-1], market_id))
    result = score(rates, oi, start, end, top=args.top, days_held=args.days_held, min_oi=args.min_oi,
                   fee_bps=args.fee_bps, rank_hours=args.rank_hours)
    for coin, (lighter, market_id) in pairs.items():
        result["contracts"][coin].update(lighter_symbol=lighter, lighter_market_id=market_id)
    result.update(venue_requests=venue.fetched, archive_requests=client.fetched if client else 0,
                  estimated_credits=client.fresh_credits if client else 0,
                  runtime_seconds=round(time.monotonic() - clock, 3))
    if client:
        result["usage"] = client.receipt()
    OUTPUT.parent.mkdir(exist_ok=True)
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    tmp.replace(OUTPUT)
    print(json.dumps(result, indent=2, allow_nan=False))
    print(f"Wrote {OUTPUT}")


if __name__ == "__main__":
    main()
