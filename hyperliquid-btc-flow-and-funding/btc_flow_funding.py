"""Export Hyperliquid five-minute taker flow and hourly funding in UTC.

    python btc_flow_funding.py
    python btc_flow_funding.py --days 7 --coin ETH --no-venue-funding
    python btc_flow_funding.py --start 2025-03-22T12:00Z --funding-start 2023-05-20T02:00Z

Outputs and cached responses stay under data/. Historical windows outside
30 days need a full-history key. Venue rates are fractions per settlement, not payment amounts.
"""
import argparse
import csv
import json
import math
import re
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, Inexact, localcontext
from typing import NamedTuple
from pathlib import Path

import requests

import oxa

BAR = 300_000
HOUR = 3_600_000
DEFAULT_SPAN = 29 * oxa.DAY_MS
REL = 1e-9
RATE_TOL = Decimal("1e-12")
DATA = Path("data")


def utc(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc)


def iso(t):
    return utc(t).isoformat().replace("+00:00", "Z")


def ms(value):
    if type(value) is int:
        return value
    if not isinstance(value, str) or re.search(r"[.,]\d{4}", value):
        raise ValueError("Expected an ISO timestamp at millisecond precision")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=timezone.utc)
    return round(dt.timestamp() * 1000)


# BTC fundingHistory switches from eight-hour to hourly event labels here.
# The summary tests both scales against the returned premiums at the switch.
FIRST_HOURLY = ms("2023-06-08T01:00Z")
BTC_EARLY = ms("2023-05-20T08:00Z")
CANDLE_FLOOR = ms("2025-03-22T12:00Z")


def number(x):
    if isinstance(x, bool) or not math.isfinite(float(x)):
        raise ValueError("Expected a finite number")
    return float(x)


class Archive(oxa.Client):
    """Use the shared transport and cache; check page identity and cursor state."""

    def rows(self, route, coin, start, end, interval=None):
        def identity(obj):
            expected = dict(venue="hyperliquid", symbol=coin, coin=coin, interval=interval)
            return all(obj[k] == v for k, v in expected.items() if k in obj)

        path = f"/v1/hyperliquid/{route}/{coin}"
        kind = {"candles": "candles", "cvd": "flat"}.get(route, "rows")
        params = dict(start=start, end=end - 1, interval=interval, limit=10000)
        seen = set()
        while True:
            page = self.get(path, params, kind)
            meta, rows = page["meta"], page["data"]
            if (not isinstance(meta, dict) or not isinstance(rows, list)
                    or type(meta.get("has_more")) is not bool or meta.get("count") != len(rows)
                    or not {"venue", "symbol"} <= meta.keys() or not identity(meta) or not identity(page)):
                raise ValueError(f"Invalid {route} page or symbol")
            for row in rows:
                if (not isinstance(row, dict) or not identity(row)
                        or route in ("funding", "trades") and not {"coin", "symbol"} <= row.keys()):
                    raise ValueError(f"Unexpected {route} symbol")
                t = ms(row["timestamp"])
                if not start <= t < end:
                    raise ValueError(f"{route} row outside requested wire bounds")
                yield t, row
            cursor = meta.get("next_cursor")
            if (cursor is not None and (not isinstance(cursor, str) or not cursor.strip())
                    or meta["has_more"] != bool(cursor) or cursor in seen):
                raise ValueError(f"Contradictory or repeated {route} cursor")
            if not cursor:
                return
            seen.add(cursor)
            params["cursor"] = cursor


def indexed(rows, step):
    result = {}
    for t, row in rows:
        if t % step or t in result:
            raise ValueError(f"Duplicate or off-grid row at {iso(t)}")
        result[t] = row
    return result


def windows(client, args):
    start, end = oxa.window(1 if args.start is not None else args.days, args.end)
    for value in (args.start, args.funding_start):
        if value is not None and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}(?:T[0-9]{2}:00(?::00)?Z)?", value):
            raise ValueError("Use dates or whole UTC hours: YYYY-MM-DD or YYYY-MM-DDTHH:00Z")
    if args.start is not None:
        start = ms(args.start)
    funding = ms(args.funding_start) if args.funding_start is not None else start
    if start >= end or funding > start or start % HOUR or funding % HOUR:
        raise ValueError("Use whole UTC hours with funding start <= flow start < end")
    # Consume bounded probes, including the cursor after the last row.
    floors = {}
    if start < ms("2025-03-23"):
        probe = client.rows("candles", args.coin, ms("2025-03-21"), ms("2025-03-23"), "5m")
        first = min(indexed(probe, BAR), default=None)
        floors["first_candle"] = iso(first) if first is not None else None
        if start < CANDLE_FLOOR:
            raise ValueError(f"Candle floor: {iso(CANDLE_FLOOR)}; first {args.coin} candle in probe: "
                             f"{floors['first_candle'] or 'none'}; use --start {iso(first or CANDLE_FLOOR)} or later")
    if funding < ms("2023-06-01"):
        probe = client.rows("funding", args.coin, ms("2023-05-01"), ms("2023-06-01"), "1h")
        first = min(indexed(probe, HOUR), default=None)
        floors["first_funding_hour"] = iso(first) if first is not None else None
    return start, funding, end, floors


def compare(expected, observed, label, t):
    diff = abs(expected - observed)
    if diff > abs(expected) * REL:
        raise ValueError(f"{label} mismatch at {iso(t)}: expected {expected}, got {observed}")
    return diff, diff / abs(expected) if expected else 0


def flow_grid(candles, cvd, start, end, disagreements):
    bars = {}
    stats: dict = dict(relative_tolerance=REL, bars_compared=0, both_absent=0,
                 candle_only=0, cvd_only=0, max_abs_usd=0, max_relative_positive_quote=None,
                 zero_quote_mismatches=0, numeric_mismatches=0,
                 candle_rows=len(candles), cvd_rows=len(cvd))
    for t in range(start, end, BAR):
        c, v = candles.get(t), cvd.get(t)
        count = base = quote = buy = sell = total = delta = share = None
        if c is not None:
            count = c["trade_count"]
            base, quote = number(c["volume"]), number(c["quote_volume"])
            if (type(count) is not int or min(count, base, quote) < 0
                    or bool(base) != bool(count) or bool(quote) != bool(count)):
                raise ValueError(f"Invalid candle volume or count at {iso(t)}")
        if v is not None:
            buy, sell = number(v["buy_volume"]), number(v["sell_volume"])
            if min(buy, sell) < 0:
                raise ValueError(f"Invalid CVD volume at {iso(t)}")
            total = buy + sell
            delta = buy - sell
            share = buy / total if total else None
        if quote is not None and total is not None:
            stats["bars_compared"] += 1
            diff = abs(quote - total)
            stats["max_abs_usd"] = max(diff, stats["max_abs_usd"])
            if quote:
                stats["max_relative_positive_quote"] = max(diff / quote, stats["max_relative_positive_quote"] or 0)
            elif total:
                stats["zero_quote_mismatches"] += 1
            agree = diff <= quote * REL
            stats["numeric_mismatches"] += int(not agree)
        else:
            agree = None if c is None and v is None else False
            key = "both_absent" if agree is None else "cvd_only" if c is None else "candle_only"
            stats[key] += 1
        if agree is False:
            disagreements.append(dict(timestamp=iso(t), candle_usd=quote, cvd_usd=total))
        prices: dict = {k: number(c[k]) if c is not None and count else None for k in ("open", "high", "low", "close")}
        if count and not (0 < prices["low"] <= min(prices["open"], prices["close"])
                          <= max(prices["open"], prices["close"]) <= prices["high"]):
            raise ValueError(f"Invalid candle prices at {iso(t)}")
        bars[t] = dict(timestamp=iso(t), **prices, volume_base=base, quote_volume_usd=quote,
                       trade_count=count, taker_buy_usd=buy, taker_sell_usd=sell,
                       delta_usd=delta, taker_buy_share=share,
                       empty="false" if count or total else "true",
                       routes_agree=None if agree is None else str(agree).lower())
    return bars, stats


def aggressor(side, crossed):
    if side not in ("A", "B") or type(crossed) is not bool:
        raise ValueError("Expected side A/B and boolean crossed")
    return "buy" if (side == "B") == crossed else "sell"


def sample_hour(bars):
    # Use the lower quartile by count to keep raw page costs modest.
    counts = Counter()
    for t, bar in bars.items():
        counts[t - t % HOUR] += bar["trade_count"] or 0
    ordered = sorted((n, t) for t, n in counts.items() if n)
    if not ordered:
        raise ValueError("No trades to verify")
    return ordered[(len(ordered) - 1) // 4][1]


def reconcile(rows, bars, hour):
    groups = defaultdict(list)
    for t, row in rows:
        tid = row["trade_id"]
        if type(tid) is not int or not hour <= t < hour + HOUR:
            raise ValueError("Invalid trade ID or timestamp")
        if any(type(row[k]) not in (str, int) for k in ("price", "size")):
            raise ValueError("Expected exact trade price and size")
        price, size = Decimal(row["price"]), Decimal(row["size"])
        if not price.is_finite() or not size.is_finite() or min(price, size) <= 0:
            raise ValueError("Invalid price or size")
        groups[tid].append((t, price, size, row["crossed"], aggressor(row["side"], row["crossed"])))
    counts, sums = Counter(), defaultdict(Decimal)
    with localcontext() as ctx:
        ctx.prec = 60
        ctx.traps[Inexact] = True
        for legs in groups.values():
            # Equal inferred aggressors and opposite crossed flags imply opposite sides.
            t, price, size, crossed, side = legs[0]
            if len(legs) > 2 or len(legs) == 2 and legs[1] != (t, price, size, not crossed, side):
                raise ValueError(f"Inconsistent trade legs at {iso(t)}")
            bar = t - t % BAR
            counts[bar] += 1
            sums[bar, side] += price * size
    stats: dict = dict(rule="UTC hours with positive candle totals sorted by (reported trade count, time), index floor((n-1)/4)",
                 hour=iso(hour), distinct_trades=len(groups), single_leg=sum(len(g) == 1 for g in groups.values()),
                 paired=sum(len(g) == 2 for g in groups.values()), bars_compared=0,
                 counts_compared=0, buys_compared=0, sells_compared=0,
                 max_trade_count_diff=0, relative_tolerance=REL, max_buy_abs_usd=0, max_sell_abs_usd=0)
    for t in range(hour, hour + HOUR, BAR):
        count = bars[t]["trade_count"]
        if (count is None and counts[t]) or (count is not None and counts[t] != count):
            raise ValueError(f"Trade count mismatch at {iso(t)}: {counts[t]} vs {bars[t]['trade_count']}")
        stats["counts_compared"] += int(count is not None)
        stats["bars_compared"] += int(count is not None and bars[t]["taker_buy_usd"] is not None)
        for side in ("buy", "sell"):
            observed = bars[t][f"taker_{side}_usd"]
            if observed is None:
                if counts[t]:
                    raise ValueError(f"Missing flow for raw trades at {iso(t)}")
                continue
            stats[f"{side}s_compared"] += 1
            diff, _ = compare(float(sums[t, side]), observed, f"Trade {side} vs CVD", t)
            key = f"max_{side}_abs_usd"
            stats[key] = max(stats[key], diff)
    return stats


class Settlement(NamedTuple):
    time: int
    value: Decimal
    period: int | None
    premium: Decimal | None


def period_hours(coin, hour):
    if hour >= FIRST_HOURLY:
        return 1
    if coin == "BTC" and hour >= BTC_EARLY and hour % (8 * HOUR) == 0:
        return 8
    return None


def settled(coin, start, end, usage, refresh=False):
    """Read public settlement history without ever sharing the archive session."""
    result = {}
    cursor = start
    while cursor < end:
        cache = DATA / "cache" / f"venue-{coin}-{cursor}-{end}.json"
        cached = cache.exists() and not refresh
        if cached:
            rows = json.loads(cache.read_text())
            usage["venue_cache_hits"] += 1
        else:
            query = dict(type="fundingHistory", coin=coin, startTime=cursor, endTime=end - 1)
            rows = None
            for attempt in range(5):
                usage["venue_requests"] += 1
                r = requests.post("https://api.hyperliquid.xyz/info", json=query,
                                  allow_redirects=False, timeout=45)
                if r.status_code == 200:
                    rows = r.json()
                    break
                if attempt == 4 or r.status_code != 429 and r.status_code < 500:
                    raise ValueError(f"Hyperliquid fundingHistory returned HTTP {r.status_code}")
                time.sleep(2 ** attempt)
        if not isinstance(rows, list) or len(rows) > 500:
            raise ValueError("Expected a fundingHistory page of at most 500 rows")
        usage["venue_pages_from_empty_cache"] = usage.get("venue_pages_from_empty_cache", 0) + 1
        if not rows:
            raise ValueError("Empty or truncated fundingHistory; try --refresh-venue or --no-venue-funding")
        prev = cursor - 1
        for row in rows:
            t = row["time"]
            if type(t) is not int:
                raise ValueError("Expected integer settlement milliseconds")
            hour = t - t % HOUR
            if row["coin"] != coin or t <= prev or hour in result:
                raise ValueError("Unexpected, unordered or duplicate settlement")
            if not cursor <= t < end:
                raise ValueError("Settlement outside requested wire bounds")
            premium = row.get("premium")
            result[hour] = Settlement(t, rate(row["fundingRate"]), period_hours(coin, hour),
                                      rate(premium) if premium not in (None, "NaN") else None)
            prev = t
        if not cached:
            with tempfile.NamedTemporaryFile(mode="w", dir=cache.parent, delete=False) as out:
                json.dump(rows, out)
            Path(out.name).replace(cache)
        if prev // HOUR == end // HOUR - 1:
            break
        cursor = prev + 1
    return result


def rate(x):
    value = Decimal(str(x))
    if not value.is_finite():
        raise ValueError("Non-finite funding value")
    return value


def candidates(raw, hourly, start, end):
    groups = defaultdict(list)
    for t, row in sorted(raw.items()):
        groups[t - t % HOUR].append((t, rate(row["funding_rate"]), rate(row["premium"])))
    series = {key: {} for key in ("interval_1h", "last_within_180s_before_utc_hour", "first_strictly_after_utc_hour_in_hour", "mean", "previous_mean")}
    for t in range(start, end, HOUR):
        if t in hourly:
            series["interval_1h"][t] = hourly[t]
        values = groups[t]
        if values:
            first = next((v for v in values if v[0] > t), None)
            if first:
                series["first_strictly_after_utc_hour_in_hour"][t] = first[1:]
            series["mean"][t] = tuple(sum(v[i] for v in values) / len(values) for i in (1, 2))
        if t - HOUR in series["mean"]:
            series["previous_mean"][t] = series["mean"][t - HOUR]
        if groups[t - HOUR] and t - groups[t - HOUR][-1][0] <= 180_000:
            series["last_within_180s_before_utc_hour"][t] = groups[t - HOUR][-1][1:]
    return series


def differences(series, reference) -> dict:
    errors = [abs(series[t][0] - reference[t]) for t in reference.keys() & series.keys()]
    return dict(compared=len(errors), matches=sum(e <= RATE_TOL for e in errors),
                max_abs_difference=float(max(errors)) if errors else None)


def gaps(times, start, end, step):
    first, last = min(times), max(times)
    return dict(leading=(first - start) // step, trailing=(end - step - last) // step,
                internal=(last - first) // step + 1 - len(times))


def scale_check(venue):
    # Same formula shape as the venue docs. The historical clamp is inferred
    # from fundingRate - premium, not today's policy. Test both hypotheses.
    result = {}
    for name, lo, hi in (("early", BTC_EARLY, FIRST_HOURLY),
                         ("first_hourly_day", FIRST_HOURLY, FIRST_HOURLY + oxa.DAY_MS)):
        pairs = [(e.value, e.premium) for t, e in venue.items() if lo <= t < hi and e.premium is not None]
        if not pairs:
            continue
        limit = Decimal("0.0003")
        values = [(f, p + min(limit, max(-limit, Decimal("0.0001") - p))) for f, p in pairs]
        result[name] = dict(rows=len(values), inferred_clamp=float(limit), tolerance=1e-9,
                            as_8h=sum(abs(f - x) <= Decimal("1e-9") for f, x in values),
                            as_hourly=sum(abs(8 * f - x) <= Decimal("1e-9") for f, x in values))
    return result


def raw_check(raw, hourly, venue_rates, lo, end) -> dict:
    series = candidates(raw, hourly, lo, end)
    observed, archive = series["mean"], series["interval_1h"]
    counts = Counter(t - t % HOUR for t in raw)
    histogram = Counter(counts[t] for t in range(lo, end, HOUR))
    expected = (end - lo) // HOUR
    means = differences(archive, {t: v[0] for t, v in observed.items()})
    premiums = differences({t: (v[1],) for t, v in archive.items()}, {t: v[1] for t, v in observed.items()})
    if not means["compared"]:
        raise ValueError("No overlapping archive and raw funding hours to verify")
    if any(d["matches"] != d["compared"] for d in (means, premiums)):
        raise ValueError(f"Archive hour differs from raw mean: rates {means}, premiums {premiums}")
    return dict(start=iso(lo), end_exclusive=iso(end), expected_hours=expected, tolerance=float(RATE_TOL),
                hourly_venue_rows=sum(t >= lo for t in venue_rates), raw_rows=len(raw),
                coverage="partial" if means["compared"] != expected or min(histogram) < 60 else "all hours with at least 60 rows",
                raw_rows_per_hour=dict(sorted(histogram.items())),
                archive_only_hours=[iso(t) for t in sorted(archive.keys() - observed.keys())],
                raw_only_hours=[iso(t) for t in sorted(observed.keys() - archive.keys())],
                last_before_max_age_seconds=180, preceding_hour_available_at_start=False,
                boundary="UTC hour, not event time; first-after excludes the boundary and stops at hour end",
                interval_1h_vs_raw_mean=means, premium_vs_raw_mean=premiums,
                vs_settlements={k: differences(values, venue_rates) for k, values in series.items()})


def funding_grid(client, coin, start, end, check, usage, refresh=False):
    hourly = {}
    for lo in range(start, end, 30 * oxa.DAY_MS):
        chunk = client.rows("funding", coin, lo, min(end, lo + 30 * oxa.DAY_MS), "1h")
        for t, row in indexed(chunk, HOUR).items():
            hourly[t] = (rate(row["funding_rate"]), rate(row["premium"]))
    if not hourly:
        raise ValueError("No hourly funding for this window")
    column = "funding_rate_hourly_mean"
    stats: dict = dict(expected=(end - start) // HOUR, present=len(hourly),
                 missing_hours=[iso(t) for t in range(start, end, HOUR) if t not in hourly],
                 first_hour=iso(min(hourly)), rate_column=column,
                 blank_slots=gaps(hourly, start, end, HOUR),
                 funding_rate_8h="Native eight-hour fraction or 8 times hourly fraction; blank for unknown periods")
    venue = {}
    stats["missing_count"] = len(stats["missing_hours"])
    base = Decimal("0.0000125")
    stats["units_example"] = dict(hourly_fraction=float(base), hourly_bp=float(base * 10000),
                                  eight_hour_fraction=float(base * 8), eight_hour_bp=float(base * 80000))
    if check:
        venue = settled(coin, start, end, usage, refresh)
        times = sorted(venue)
        steps = Counter((b - a) // HOUR for a, b in zip(times, times[1:]))
        hourly_rates = {t: e.value for t, e in venue.items() if e.period == 1}
        early = [t for t in times if venue[t].period == 8]
        between_early = sum(7 for a, b in zip(early, early[1:]) if b - a == 8 * HOUR)
        missing = [t for t in range(start, end, HOUR) if t not in venue]
        offsets = [e.time - t for t, e in venue.items()]
        if times[0] > start and start >= FIRST_HOURLY:
            print(f"No venue row at the requested start. First settlement hour: {iso(times[0])}. "
                  "Use --refresh-venue to check for updates.")
        stats["venue"] = dict(expected=stats["expected"], present=len(venue), missing_count=len(missing),
                              spacing_hours=dict(sorted(steps.items())),
                              first_one_hour_step_end=next((iso(b) for a, b in zip(times, times[1:])
                                                            if b - a == HOUR), None),
                              missing_hours=[iso(t) for t in missing], blank_slots=gaps(times, start, end, HOUR),
                              between_eight_hour_events=between_early,
                              hourly_internal_gaps=[iso(t) for t in missing if t >= FIRST_HOURLY and times[0] < t < times[-1]],
                              first_hour=iso(times[0]), last_eight_hour_label=iso(max(early)) if early else None,
                              hourly_rows=len(hourly_rates), eight_hour_rows=len(early),
                              unknown_period_rows=len(venue) - len(hourly_rates) - len(early),
                              min_offset_ms=min(offsets), max_offset_ms=max(offsets),
                              offset_flag_above_ms=1000, flagged_offsets=sum(d > 1000 for d in offsets),
                              rate_column="funding_rate_settled_venue", comparison_period_hours=1,
                              archive_vs_settled=differences(hourly, hourly_rates))
        if coin == "BTC" and start < FIRST_HOURLY + oxa.DAY_MS:
            stats["venue"]["transition_scale_check"] = scale_check(venue)
        lo = max(start, end - DEFAULT_SPAN)
        raw = indexed(client.rows("funding", coin, lo, end), 1)
        stats["venue_check"] = raw_check(raw, hourly, hourly_rates, lo, end)
    grid = {}
    for t in range(start, end, HOUR):
        value, premium = hourly.get(t, (None, None))
        event = venue.get(t)
        grid[t] = dict(timestamp=iso(t), funding_rate_hourly_mean=value,
                       funding_rate_settled_venue=event.value if event else None,
                       funding_rate_8h=event.value * (8 // event.period) if event and event.period else None,
                       premium=premium, settlement_time_ms=event.time if event else None,
                       settlement_period_hours=event.period if event else None,
                       settlement_offset_gt_1s=event.time - t > 1000 if event else None)
    stats["monthly"] = monthly(grid, lambda row: row[column] is not None)
    if check:
        stats["venue"] = dict(stats["venue"], monthly=monthly(
            grid, lambda row: row["funding_rate_settled_venue"] is not None))
    return grid, stats


def alignment(bars, funding, start, end):
    counts = Counter(t - t % HOUR for t in bars)
    for t in range(start, end, HOUR):
        if t not in funding or counts[t] != 12:
            raise ValueError(f"Expected one funding row and 12 slots at {iso(t)}")
    return dict(overlap_hours=len(counts), slots_per_hour=12, scope="CSV rows, including placeholders")


def monthly(grid, present):
    months = defaultdict(lambda: dict(expected=0, present=0, empty=0))
    for row in grid.values():
        month = months[row["timestamp"][:7]]
        month["expected"] += 1
        month["present" if present(row) else "empty"] += 1
    return dict(months)


def cumulative_delta(bars):
    total = 0
    for row in bars.values():
        if row["delta_usd"] is None:
            total = 0
            yield None
        else:
            total += row["delta_usd"] / 1e6
            yield total


def plot_series(ax, x, y, **style):
    # A line cannot show a point with no segment on either side.
    isolated = [i for i, value in enumerate(y) if value is not None
                and (i == 0 or y[i - 1] is None)
                and (i == len(y) - 1 or y[i + 1] is None)]
    if isolated:
        style.update(marker="o", markevery=isolated, clip_on=False)
    ax.plot(x, y, **style)


def chart(path, bars, funding, summary, coverage):
    plt = oxa.style()
    import matplotlib.dates as dates
    from matplotlib.ticker import MaxNLocator, PercentFormatter

    plt.rcParams.update({"savefig.bbox": None, "font.family": "DejaVu Sans",
                         "xtick.labelsize": 14, "ytick.labelsize": 14})
    archive = summary["funding"]
    panels = [(summary["flow"], "5-minute slots with activity reported", oxa.GREEN, "first_bar"),
              (archive, "Hours with archive funding", oxa.AMBER, "first_hour")]
    if "venue" in archive:
        panels.append((archive["venue"], "Hours with a venue settlement row", oxa.INK, "first_hour"))
    fig, axes = plt.subplots(len(panels) if coverage else 3, sharex=True,
                             figsize=(6, 10.5 if coverage else 9.5), dpi=180)
    fig.subplots_adjust(left=.24 if coverage else .21, right=.94,
                        bottom=.15 if coverage else .13, top=.84 if coverage else .86,
                        hspace=1.05 if coverage else .62)
    coin = summary["coin"]
    title = "Monthly coverage" if coverage else "Price, flow and funding"
    fig.text(.035, .95, f"{coin} | {title}", fontsize=19, weight="bold", color=oxa.INK)
    begin, end = min(bars), max(bars) + BAR
    for ax in axes:
        ax.tick_params(length=0, pad=7, colors="#4B5563")
        ax.yaxis.set_major_locator(MaxNLocator(3))
        ax.spines["left"].set_visible(False)
    if coverage:
        fig.text(.035, .912, "Share of requested slots by month", fontsize=14)
        for ax, (data, label, color, first) in zip(axes, panels):
            months = data["monthly"]
            x = [utc(ms(m + "-01")) for m in months]
            y = [v["present"] / v["expected"] for v in months.values()]
            ax.plot(x, y, color=color, linewidth=2.2, marker="o", markersize=4)
            when = f"First seen: {data[first][:16].replace('T', ' ')} UTC" if data[first] else "No observations"
            ax.set_title(f"{label}\n{when}", linespacing=1.25, fontsize=14)
            span = next(s for s in (.002, .01, .02, .05, .1, .15, .25, .5, 1) if s >= 1 - min(y))
            ax.set_yticks([1 - span, 1 - span / 2, 1])
            ax.set_ylim(1 - 1.08 * span, 1 + .12 * span)
            ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=2 if span < .01 else 1 if span < .5 else 0))
        axes[-1].xaxis.set_major_locator(dates.YearLocator())
        axes[-1].xaxis.set_major_formatter(dates.DateFormatter("%Y"))
        note = f"Different scales. Through {utc(end - 1):%d %b %Y} UTC"
    else:
        price, flow, rates = axes
        x = [utc(t + BAR) for t in bars]
        price.set_title("5-minute close (USD)")
        plot_series(price, x, [r["close"] for r in bars.values()], color=oxa.INK, linewidth=1.5)
        oxa.thousands(price)
        cumulative = list(cumulative_delta(bars))
        flow.set_title("Delta resets at gaps ($M)" if None in cumulative else "Cumulative delta (USD millions)")
        flow.axhline(0, color=oxa.MUTED, linewidth=1)
        plot_series(flow, x, cumulative, color=oxa.GREEN, linewidth=2)
        peak = max((abs(v) for v in cumulative if v is not None), default=0)
        flow.yaxis.set_major_formatter("{x:,.0f}" if peak >= 10 else "{x:.3g}")
        rates.yaxis.set_major_locator(MaxNLocator(4))
        rates.margins(y=.16)
        column = archive.get("venue", archive)["rate_column"]
        rates.set_title("Mean funding (bp per hour)" if column.endswith("mean") else "Settled funding (bp per hour)")
        rates.axhline(0, color=oxa.MUTED, linewidth=1)
        points = [(utc(r["settlement_time_ms"] or t) if "venue" in archive else utc(t + HOUR),
                   float(r[column]) * 10000 if r[column] is not None else None)
                  for t, r in funding.items() if begin <= t < end]
        plot_series(rates, *zip(*points), color=oxa.AMBER, linewidth=1.6)
        rates.set_xlim(utc(begin), utc(end))
        if end - begin >= 21 * oxa.DAY_MS:
            oxa.date_axis(rates)
        else:
            rates.xaxis.set_major_locator(dates.AutoDateLocator(minticks=3, maxticks=5))
            rates.xaxis.set_major_formatter(dates.DateFormatter("%H:%M" if end - begin <= oxa.DAY_MS else "%b %d"))
        note = f"{utc(begin):%d %b %Y} to {utc(end - 1):%d %b %Y} UTC"
    fig.text(.035, .067 if coverage else .055, note, fontsize=14, color=oxa.INK)
    fig.text(.035, .022, "Source: 0xArchive, Hyperliquid" if "venue" in archive else "Source: 0xArchive", fontsize=14, color="#4B5563")
    fig.savefig(path, dpi=fig.dpi)
    plt.close(fig)


def publish(bars, funding, summary, coverage):
    prefix = f"hyperliquid_{summary['coin']}"
    dest = "summary_full.json" if coverage else "summary.json"
    image = "coverage.png" if coverage else "flow_and_funding.png"
    window = summary["window"]
    dates = "_".join(utc(ms(window[k])).strftime("%Y%m%dT%HZ")
                     for k in ("flow_start", "funding_start", "end_exclusive"))
    mode = "venue" if "venue" in summary["funding"] else "archive"
    parent = DATA / "exports"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DATA) as tmp:
        stage = Path(tmp) / "files"
        stage.mkdir()
        for suffix, rows in (("flow_5m", bars), ("funding_1h", funding)):
            with (stage / f"{prefix}_{suffix}.csv").open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=next(iter(rows.values())).keys())
                writer.writeheader()
                writer.writerows(rows.values())
        chart(stage / image, bars, funding, summary, coverage)
        (stage / dest).write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
        # Publish the complete set with one same-filesystem directory rename.
        target = parent / f"{prefix}_{dates}_{mode}_{Path(tmp).name}"
        stage.rename(target)
    print(f"Saved {dest}, {image} and both CSVs under {target}/")
    return target


def export(client, args):
    coin = args.coin
    start, funding_start, end, floors = windows(client, args)
    usage: dict = dict(venue_requests=0, venue_cache_hits=0, venue_pages_from_empty_cache=0)
    bars = {}
    checks: dict = defaultdict(int)
    disagreements = []
    # Align chunks to the end so full history reuses recent cached pages.
    first = start + (end - start - 1) % DEFAULT_SPAN + 1
    for hi in range(first, end + 1, DEFAULT_SPAN):
        lo = max(start, hi - DEFAULT_SPAN)
        candles = indexed(client.rows("candles", coin, lo, hi, "5m"), BAR)
        cvd = indexed(client.rows("cvd", coin, lo, hi, "5m"), BAR)
        chunk, stats = flow_grid(candles, cvd, lo, hi, disagreements)
        bars.update(chunk)
        for key, value in stats.items():
            if key.startswith("max_") or key == "relative_tolerance":
                if checks.get(key) is None:
                    checks[key] = value
                elif value is not None:
                    checks[key] = max(value, checks[key])
            else:
                checks[key] += value
    hour = sample_hour(bars)
    sample = reconcile(client.rows("trades", coin, hour, hour + HOUR), bars, hour)
    funding, stats = funding_grid(client, coin, funding_start, end, not args.no_venue_funding, usage, args.refresh_venue)
    align = alignment(bars, funding, start, end)
    active = [t for t, row in bars.items() if row["empty"] == "false"]
    count = len(active)
    flow: dict = dict(expected=len(bars), present=count, empty=len(bars) - count,
                first_bar=iso(active[0]), blank_slots=gaps(active, start, end, BAR),
                first_close=bars[start]["close"], last_close=bars[end - BAR]["close"],
                net_delta_usd_billions=round(math.fsum(r["delta_usd"] for r in bars.values()) / 1e9, 1)
                if len(bars) == checks["cvd_rows"] else None,
                present_rule="Positive candle trade count or positive CVD notional",
                monthly=monthly(bars, lambda row: row["empty"] == "false"))
    usage.update(api_pages_from_empty_cache=client.requests, estimated_credits_from_empty_cache=client.credits,
                 api_pages_fetched=client.fetched, estimated_credits_this_run=client.fresh_credits,
                 api_cache_hits=client.cache_hits)
    checks["max_abs_usd_rounded"] = round(checks["max_abs_usd"], 7)
    checks["max_abs_usd_cents"] = round(checks["max_abs_usd"], 2)
    relative = checks["max_relative_positive_quote"]
    checks["max_relative_positive_quote_pct"] = round(100 * relative, 2) if relative is not None else None
    for group in (flow, stats):
        months = group["monthly"]
        group["monthly_pct"] = {m: round(100 * v["present"] / v["expected"], 2) for m, v in months.items()}
    if "venue" in stats:
        diff = stats["venue"]["archive_vs_settled"]
        if diff["compared"]:
            diff["max_abs_bp_rounded"] = round(diff["max_abs_difference"] * 10000, 2)
    usage["credit_schedule"] = dict(cvd_per_request=1, candles_rows_per_credit=oxa.ROWS_PER_CREDIT["candles"],
                                    trades_and_funding_rows_per_credit=oxa.ROWS_PER_CREDIT["rows"],
                                    free_monthly_credits=50000, source="https://docs.0xarchive.io/credits",
                                    free_plan="https://docs.0xarchive.io/free-tier")
    comparison = dict(checks, disagreements=dict(count=len(disagreements), bars=disagreements))
    summary = dict(venue="hyperliquid", coin=coin,
                   bar_minutes=BAR // 60000, max_days=30, default_days=DEFAULT_SPAN // oxa.DAY_MS,
                   window=dict(flow_start=iso(start), funding_start=iso(funding_start), end_exclusive=iso(end),
                               last_day=iso(end - 1)[:10],
                               flow_months_approx=round((end - start) / oxa.DAY_MS * 12 / 365.25),
                               funding_months_approx=round((end - funding_start) / oxa.DAY_MS * 12 / 365.25)),
                   coverage_probes=floors, flow=flow, funding=stats,
                   checks=dict(flow_vs_candles=comparison, sample=sample, alignment=align), usage=usage)
    print(f"{len(disagreements):,} flagged bars; see checks.flow_vs_candles.disagreements")
    print(client.receipt(), usage)
    print(f"{count:,} slots with reported activity; {stats['present']:,} funding hours; {stats['rate_column']}")
    return publish(bars, funding, summary, end - start > 30 * oxa.DAY_MS)


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--days", type=int, default=29, help="Whole days, 1 to 30 (default 29)")
    parser.add_argument("--end", help="Exclusive YYYY-MM-DD, default today UTC")
    parser.add_argument("--start", help="Date or ISO UTC hour, overrides --days")
    parser.add_argument("--funding-start", help="Date or UTC hour at or before the flow start")
    parser.add_argument("--coin", default="BTC", help="Hyperliquid core symbol (default BTC)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-venue-funding", action="store_true", help="Skip venue and raw funding checks; leave venue fields blank")
    mode.add_argument("--refresh-venue", action="store_true", help="Fetch fresh fundingHistory pages instead of reading cached ones")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.coin):
        parser.error("Expected a Hyperliquid core symbol")
    client = Archive()
    try:
        export(client, args)
    except (ValueError, KeyError, TypeError, ArithmeticError, OSError, requests.RequestException) as exc:
        raise SystemExit(f"Export stopped: {exc}. {client.receipt()}. No new outputs.") from None


if __name__ == "__main__":
    main()
