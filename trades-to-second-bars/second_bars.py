"""Build UTC-aligned OHLCV bars from archived Hyperliquid or Lighter trades.

    python second_bars.py
    python second_bars.py --venue lighter
    python second_bars.py --coin ETH --intervals 1,3,5,15 --skip-empty

Writes derived CSVs to data/ and a chart and check receipt to output/.
"""
import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import oxa

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MINUTE = 60_000
CHART_SPAN = 30_000
DEFAULT_INTERVALS = (1, 5, 15)
VENUES = {"hyperliquid": "Hyperliquid", "lighter": "Lighter"}
CANDLE_TYPES = {"trade", "liquidation"}
ZERO = Decimal(0)
COMPARE_FIELDS = ("open", "high", "low", "close", "volume", "trade_count")
CHART_RULE = ("First complete 30-second span aligned to :00 or :30 UTC with both a trade exactly "
              "on a 15s boundary and an empty 1s slot. Otherwise, show the aligned 30-second span "
              "containing the first trade, clipped to the window.")


def utc_ms(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() != timedelta(0) or dt.microsecond % 1000:
        raise ValueError("Use an ISO UTC timestamp at millisecond precision.")
    return (dt - EPOCH) // timedelta(milliseconds=1)


def utc(ms):
    return EPOCH + timedelta(milliseconds=ms)


def iso(ms):
    return utc(ms).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def route(venue, name, coin):
    return f"/v1/{venue}/{name}/{quote(coin, safe='')}"


def choose_window(client, venue, coin, requested_start, duration, now):
    today = utc_ms(now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat())
    day = today - oxa.DAY_MS
    watermark = None
    rule = "Yesterday UTC at 12:00."
    if venue == "lighter":
        probe = client.get(route(venue, "trades", coin),
                           {"start": today - MINUTE, "end": today - 1, "limit": 1})
        raw = (probe.get("meta") or {}).get("finalized_through")
        if not isinstance(raw, str):
            raise ValueError("Lighter did not return a finalization watermark.")
        watermark = utc_ms(raw)
        # The watermark is inclusive; .999 at the end of a day finalizes that day.
        day = min(today, (watermark + 1) // oxa.DAY_MS * oxa.DAY_MS) - oxa.DAY_MS
        rule = "12:00 UTC on the latest whole day finalized by Lighter and before today."
    start = day + 12 * 60 * MINUTE if requested_start is None else requested_start
    end = start + duration
    if requested_start is None:
        if end > today:
            raise ValueError("Default-start window reaches today; use a shorter --minutes or set --start.")
        if utc(start) < now - timedelta(days=30):
            raise ValueError("Default window is older than the rolling 30-day Free history.")
    if watermark is not None and end >= watermark:
        raise ValueError(f"Lighter window must end before finalized_through {iso(watermark)}.")
    return start, end, watermark, rule if requested_start is None else "Explicit --start."


@dataclass(frozen=True)
class Trade:
    ms: int
    price: Decimal
    size: Decimal
    taker_side: str


def finite_decimal(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Non-finite numeric value in the response.")
    return number


def pair_trades(rows, start, end, venue):
    groups = defaultdict(list)
    rows_received = 0
    fields = ("side", "crossed", "price", "size")
    if venue == "lighter":
        fields += ("trade_type", "source", "is_maker")
    for row in rows:
        rows_received += 1
        tid = row["trade_id"]
        if type(tid) is not int:
            raise ValueError("Expected an integer trade_id.")
        # Keep only bar inputs here; the raw page stays in the ignored API cache.
        groups[tid].append((utc_ms(row["timestamp"]), {k: row[k] for k in fields if k in row}))

    trades = []
    types, leg_counts = Counter(), Counter()
    legs_in_window = excluded = 0
    for group in groups.values():
        in_window = sum(start <= stamp < end for stamp, _ in group)
        legs_in_window += in_window
        if not in_window:
            continue
        legs = []
        for stamp, row in group:
            side, crossed = row["side"], row["crossed"]
            if side not in ("B", "A") or type(crossed) is not bool:
                raise ValueError("Expected A/B side and boolean crossed on every trade leg.")
            kind = None
            if venue == "lighter":
                kind = row["trade_type"]
                if not isinstance(kind, str) or not kind or row.get("source") != "bucket":
                    raise ValueError("Expected finalized Lighter bucket rows with a trade_type.")
                if row.get("is_maker") is not (not crossed):
                    raise ValueError("Lighter crossed and is_maker disagree.")
            key = stamp, finite_decimal(row["price"]), finite_decimal(row["size"]), kind
            legs.append((key, side, crossed))
        key, side, crossed = legs[0]
        if len(legs) not in (1, 2):
            raise ValueError("Trade pairing failed: expected one or two legs per trade_id.")
        if len(legs) == 2:
            other_key, other_side, other_crossed = legs[1]
            if key != other_key or side == other_side or crossed == other_crossed:
                raise ValueError("Trade pairing failed: legs must agree on time, price, size and type, "
                                 "with opposite sides and exactly one taker.")
        leg_counts[len(legs)] += 1
        stamp, price, size, kind = key
        if kind is not None:
            types[kind] += 1
            if kind not in CANDLE_TYPES:
                excluded += 1
                continue
        if price <= 0 or size <= 0:
            raise ValueError("Expected positive price and size for a candle-eligible trade.")
        # A single maker leg still identifies the taker as its opposite side.
        taker_side = side if crossed else ("A" if side == "B" else "B")
        trades.append(Trade(stamp, price, size, taker_side))
    # Stable sort: at the same ms, retain first occurrence of each ID across API pages.
    trades.sort(key=lambda trade: trade.ms)
    return trades, {"rows_received": rows_received, "rows_in_window": legs_in_window,
                    "paired_trade_ids": leg_counts[2], "single_leg_trade_ids": leg_counts[1],
                    "trade_types_by_id": dict(sorted(types.items())), "excluded_trade_ids": excluded}


@dataclass(frozen=True)
class Bar:
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    close: Decimal | None = None
    volume: Decimal = ZERO
    quote_volume: Decimal = ZERO
    trade_count: int = 0
    buy_taker_volume: Decimal = ZERO
    sell_taker_volume: Decimal = ZERO

    @property
    def empty(self):
        return self.trade_count == 0


def slots(start, end, step):
    """Every epoch-grid slot that overlaps [start, end), including partial edges."""
    return range(start // step * step, end, step)


def build_bars(trades, start, end, step):
    groups = defaultdict(list)
    for trade in trades:
        groups[trade.ms // step * step].append(trade)
    bars = {}
    open_ties = close_ties = either_tie = open_price_ties = close_price_ties = 0
    for stamp in slots(start, end, step):
        items = groups[stamp]
        if not items:
            bars[stamp] = Bar()
            continue
        prices = [trade.price for trade in items]
        buy = sum((item.size for item in items if item.taker_side == "B"), ZERO)
        sell = sum((item.size for item in items if item.taker_side == "A"), ZERO)
        bars[stamp] = Bar(prices[0], max(prices), min(prices), prices[-1], buy + sell,
                          sum((item.price * item.size for item in items), ZERO), len(items), buy, sell)
        tied_open = len(items) > 1 and items[0].ms == items[1].ms
        tied_close = len(items) > 1 and items[-1].ms == items[-2].ms
        open_ties += tied_open
        close_ties += tied_close
        either_tie += tied_open or tied_close
        if tied_open:
            open_price_ties += any(item.ms == items[0].ms and item.price != prices[0] for item in items)
        if tied_close:
            close_price_ties += any(item.ms == items[-1].ms and item.price != prices[-1] for item in items)
    return bars, {"open_ties": open_ties, "close_ties": close_ties, "either_edge_ties": either_tie,
                  "open_price_ambiguous": open_price_ties, "close_price_ambiguous": close_price_ties}


def aggregate(bars, start, end, step):
    groups = defaultdict(list)
    for stamp, bar in bars.items():
        if not bar.empty:
            groups[stamp // step * step].append(bar)
    result = {}
    for stamp in slots(start, end, step):
        items = groups[stamp]
        result[stamp] = Bar(
            items[0].open, max(bar.high for bar in items), min(bar.low for bar in items), items[-1].close,
            sum((bar.volume for bar in items), ZERO), sum((bar.quote_volume for bar in items), ZERO),
            sum(bar.trade_count for bar in items), sum((bar.buy_taker_volume for bar in items), ZERO),
            sum((bar.sell_taker_volume for bar in items), ZERO),
        ) if items else Bar()
    return result


def totals(bars):
    return {"volume": sum((bar.volume for bar in bars), ZERO),
            "quote_volume": sum((bar.quote_volume for bar in bars), ZERO),
            "trade_count": sum(bar.trade_count for bar in bars)}


def interval_checks(trades, bars, start, end):
    expected = {"volume": sum((trade.size for trade in trades), ZERO),
                "quote_volume": sum((trade.price * trade.size for trade in trades), ZERO),
                "trade_count": len(trades)}
    conservation = {}
    for sec, items in bars.items():
        actual = totals(items.values())
        conservation[f"{sec}s"] = {"passed": actual == expected, "bar_totals": actual}
    rollups = {}
    for source, target in ((1, 5), (5, 15)):
        rebuilt = aggregate(bars[source], start, end, target * 1000)
        differences = [iso(t) for t in bars[target] if rebuilt[t] != bars[target][t]]
        rollups[f"{source}s_to_{target}s"] = {"passed": not differences, "bars_compared": len(rebuilt),
                                             "mismatch_timestamps": differences}
    return expected, conservation, rollups


def full_minutes(start, end):
    return range((start + MINUTE - 1) // MINUTE * MINUTE, end - MINUTE + 1, MINUTE)


def minute_check(client, venue, coin, seconds, start, end):
    minutes = full_minutes(start, end)
    rule = ("Only complete UTC minutes. OHLC and count must match exactly. "
            "Any volume difference is recorded; accept only binary64 roundoff within "
            "(trade_count + 2) * 2^-52 * max(abs(derived), abs(archive)).")
    checks = {"rule": rule, "minutes_compared": len(minutes), "matches": 0, "exact_matches": 0,
              "rounding_only_matches": [], "mismatches": []}
    if not minutes:
        return {**checks, "status": "skipped", "reason": "No complete UTC minute in the window."}
    lo, hi = minutes[0], minutes[-1] + MINUTE
    derived = aggregate(seconds, start, end, MINUTE)
    archived = {}
    for row in client.pages(route(venue, "candles", coin),
                            {"interval": "1m", "start": lo, "end": hi - 1, "limit": 10_000}, "candles"):
        stamp = utc_ms(row["timestamp"])
        if not lo <= stamp < hi:
            continue
        if stamp % MINUTE or stamp in archived:
            raise ValueError("Minute endpoint returned a duplicate or off-grid candle.")
        if type(row["trade_count"]) is not int:
            raise ValueError("Minute endpoint returned a non-integer trade_count.")
        archived[stamp] = {field: row[field] if field == "trade_count" else finite_decimal(row[field])
                           for field in COMPARE_FIELDS}
    for stamp in minutes:
        bar = derived[stamp]
        actual = {field: getattr(bar, field) for field in COMPARE_FIELDS}
        expected = archived.get(stamp)
        if expected is None:
            if bar.empty:
                checks["matches"] += 1
                checks["exact_matches"] += 1
            else:
                checks["mismatches"].append({"timestamp": iso(stamp), "derived": actual, "archive": None})
            continue
        changes = {field: {"derived": actual[field], "archive": expected[field]}
                   for field in COMPARE_FIELDS if actual[field] != expected[field]}
        record = {"timestamp": iso(stamp), "differences": changes}
        rounding_only = False
        if "volume" in changes:
            delta = abs(bar.volume - expected["volume"])
            bound = (bar.trade_count + 2) * Decimal(2) ** -52 * max(abs(bar.volume), abs(expected["volume"]))
            changes["volume"].update({"absolute_difference": delta, "roundoff_bound": bound})
            rounding_only = changes.keys() == {"volume"} and delta <= bound
        if not changes:
            checks["matches"] += 1
            checks["exact_matches"] += 1
        elif rounding_only:
            checks["matches"] += 1
            checks["rounding_only_matches"].append(record)
        else:
            checks["mismatches"].append(record)
    return {**checks, "status": "fail" if checks["mismatches"] else "pass"}


@dataclass(frozen=True)
class ChartSpan:
    start: int
    end: int
    boundary_trade: Trade | None
    meets_both_cases: bool


def chart_selection(trades, one_second, start, end):
    if not trades:
        return None
    boundary_by_span = {}
    for trade in trades:
        if trade.ms % 15_000 == 0:
            boundary_by_span.setdefault(trade.ms // CHART_SPAN * CHART_SPAN, trade)
    first_complete = (start + CHART_SPAN - 1) // CHART_SPAN * CHART_SPAN
    for stamp in range(first_complete, end - CHART_SPAN + 1, CHART_SPAN):
        if stamp in boundary_by_span and any(one_second[t].empty for t in range(stamp, stamp + CHART_SPAN, 1000)):
            return ChartSpan(stamp, stamp + CHART_SPAN, boundary_by_span[stamp], True)
    stamp = trades[0].ms // CHART_SPAN * CHART_SPAN
    return ChartSpan(max(start, stamp), min(end, stamp + CHART_SPAN), boundary_by_span.get(stamp), False)


def clock(ms):
    return utc(ms).strftime("%H:%M:%S")


def chart_details(bars, span):
    if span is None:
        return None
    return {"start_inclusive": iso(span.start), "end_exclusive": iso(span.end),
            "boundary_trade": iso(span.boundary_trade.ms) if span.boundary_trade else None,
            "meets_both_cases": span.meets_both_cases,
            "empty_1s_slots": [iso(t) for t in slots(span.start, span.end, 1000) if bars[1][t].empty],
            "bars": {f"{sec}s": len(slots(span.start, span.end, sec * 1000)) for sec in DEFAULT_INTERVALS}}


@contextmanager
def chart_fonts(family):
    """Keep one family for the chart, including hosts with variable-only Geist."""
    from fontTools.ttLib import TTFont
    from fontTools.varLib.instancer import instantiateVariableFont
    from matplotlib import font_manager as fm

    regular = fm.findfont(fm.FontProperties(family=family), fallback_to_default=False)
    if any(face.name == family and face.weight == 700 for face in fm.fontManager.ttflist):
        yield family, fm.findfont(fm.FontProperties(family=family, weight="bold"), fallback_to_default=False)
        return
    with TTFont(str(regular)) as font:
        axes = font["fvar"].axes if "fvar" in font else ()
        if any(axis.axisTag == "wght" and axis.minValue <= 700 <= axis.maxValue for axis in axes):
            # Agg otherwise paints only the default weight of this variable face.
            with TemporaryDirectory(prefix="second-bars-font-") as tmp:
                bold = Path(tmp) / "Bold.ttf"
                location = {axis.axisTag: 700 if axis.axisTag == "wght" else axis.defaultValue for axis in axes}
                instantiateVariableFont(font, location, inplace=True, updateFontNames=True).save(bold)
                yield family, bold
            return
    fallback = "DejaVu Sans"
    yield fallback, fm.findfont(fm.FontProperties(family=fallback, weight="bold"), fallback_to_default=False)


def draw_chart(bars, span, venue, coin, path):
    from matplotlib.patches import Rectangle
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    start, end, boundary = span.start, span.end, span.boundary_trade
    plt = oxa.style()
    style = {"text.parse_math": False, "axes.formatter.useoffset": False, "savefig.bbox": None,
             "axes.edgecolor": "#D4D4D4", "grid.color": "#E6E6E6", "hatch.linewidth": 2.2}
    with chart_fonts(plt.rcParams["font.family"][0]) as (family, bold), plt.rc_context(style):
        plt.rcParams["font.family"] = family
        fig, axes = plt.subplots(3, 1, sharex=True, sharey=True, figsize=(7.5, 8))
        w = 16  # At 160 dpi on a 1200px canvas, 16 pt becomes 11.56 px at 390px wide.
        stroke = 2.2  # 1.59 px at 390px wide.
        left, width = .175, .725
        panel_bottoms, panel_height = (.506, .338, .170), .115
        duration = (end - start) / 1000
        points_per_second = 72 * fig.get_figwidth() * width / duration
        # Give all opens the same small inset. The dot is tangent to the bar,
        # not painted over it; account for a clipped final boundary slot too.
        inset = 2.3 / points_per_second
        if boundary is not None:
            inset = min(inset, .18 * min(1, (end - boundary.ms) / 1000))
        gray = "#4B4B4B"
        start_time = clock(start) + (f".{start % 1000:03d}" if start % 1000 else "")
        end_time = clock(end) + (f".{end % 1000:03d}" if end % 1000 else "")
        date = f"{utc(start):%B} {utc(start).day}, {utc(start):%Y}"
        fig.text(.05, .962, f"{VENUES[venue]} {coin}, 1s, 5s and 15s\nbars from trades",
                 fontsize=24, font=Path(bold), va="top", color=oxa.INK, linespacing=.94)
        fig.text(.05, .846, f"{date}, {start_time} to {end_time} UTC", fontsize=w, va="top", color=gray)
        fig.text(.05, .801, "Green: close above open. Red: close below open.\nBlack: close equals open.",
                 fontsize=w, va="top", color=oxa.INK, linespacing=1.0)

        visible = {sec: [(t, bars[sec][t]) for t in slots(start, end, sec * 1000)] for sec in DEFAULT_INTERVALS}
        prices = [float(p) for items in visible.values() for _, bar in items if not bar.empty
                  for p in (bar.low, bar.high)]
        spread = max(prices) - min(prices)
        pad = spread * .10 if spread else max(abs(prices[0]) * .0002, 1e-12)
        decimals = max(0, min(12, 1 - math.floor(math.log10(max(spread, pad)))))
        boundary_x = (boundary.ms - start) / 1000 if boundary is not None else None
        gap = next((stamp for stamp, bar in visible[1] if bar.empty), None)
        gap_x = None
        if gap is not None:
            gap_x = ((max(start, gap) + min(end, gap + 1000)) / 2 - start) / 1000
        for ax, (sec, items), bottom in zip(axes, visible.items(), panel_bottoms):
            ax.set_position((left, bottom, width, panel_height))
            heading = .728 if sec == 1 else bottom + panel_height + .040
            fig.text(left, heading, f"{sec}s bars", fontsize=18, font=Path(bold), va="top", color=oxa.INK)
            for stamp, bar in items:
                lo = (max(start, stamp) - start) / 1000
                hi = (min(end, stamp + sec * 1000) - start) / 1000
                if bar.empty:
                    if sec == 1:
                        ax.axvspan(lo, hi, facecolor="#F0F0F0", edgecolor="#737373",
                                   hatch="//", linewidth=0, zorder=0)
                    continue
                body = (hi - lo) * .80
                body_left = lo + min(inset, (hi - lo) * .18)
                if hi == boundary_x:
                    # Leave room for the other half of the dot in the preceding slot.
                    body_left = max(lo, min(body_left, hi - inset - body))
                mid = body_left + body / 2
                o, h, low, c = map(float, (bar.open, bar.high, bar.low, bar.close))
                color = oxa.GREEN if c > o else oxa.RED if c < o else oxa.INK
                if low != h:
                    ax.vlines(mid, low, h, color=color, linewidth=2.9, zorder=2)
                if o == c:
                    ax.hlines(o, body_left, body_left + body, color=color,
                              linewidth=stroke, capstyle="butt", zorder=3)
                else:
                    ax.add_patch(Rectangle((body_left, min(o, c)), body, abs(c - o),
                                           facecolor=color, edgecolor="none", zorder=3))
            if boundary is not None:
                ax.axvline(boundary_x, color=oxa.AMBER, linewidth=1.5, zorder=1)
                ax.plot(boundary_x, float(boundary.price), "o", markersize=2 * inset * points_per_second,
                        markerfacecolor="#A84C05", markeredgewidth=0, zorder=5, clip_on=False)
            ax.tick_params(axis="both", labelsize=w, labelcolor=oxa.INK, color="#737373", width=stroke)
        axes[0].set_ylim(min(prices) - pad, max(prices) + pad)
        axes[0].set_xlim(0, duration)
        axes[0].yaxis.set_major_locator(MaxNLocator(2, min_n_ticks=2))
        axes[0].yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:,.{decimals}f}"))

        def annotate(target, label_x, label, color, *, y, target_y=1.0):
            axes[0].annotate(label, xy=(target, target_y), xycoords=("data", "axes fraction"),
                             xytext=(label_x, y), textcoords=("axes fraction", "figure fraction"),
                             annotation_clip=False, ha="center", va="top", fontsize=w,
                             color=oxa.INK, linespacing=1.0,
                             arrowprops={"arrowstyle": "-|>", "color": color, "linewidth": 2.4,
                                         "relpos": (.5, 0), "shrinkA": 2, "shrinkB": 0})

        if gap is not None:
            gap_fraction = gap_x / duration
            # Keep a centered label clear of the 1s heading when the gap is near the left edge.
            annotate(gap_x, gap_fraction, f"{clock(gap)}:\nno trades, no bar", gray,
                     y=.723 if gap_fraction >= .30 else .690, target_y=.90)
        if boundary is not None:
            at = clock(boundary.ms)
            label_x = .85 if gap_x is None or gap_x < duration / 2 else .15
            annotate(boundary_x, label_x, f"Trade at {at}.000\nopens the {at} bar", oxa.AMBER, y=.693)
        fig.supylabel("USD", x=.018, y=(panel_bottoms[0] + panel_height + panel_bottoms[-1]) / 2,
                     fontsize=w, color=gray)
        tick_ms = list(range((start + 4999) // 5000 * 5000, end + 1, 5000)) or [start]
        tick_labels = [clock(t) if t in (tick_ms[0], tick_ms[-1]) or t % MINUTE == 0 else utc(t).strftime(":%S")
                       for t in tick_ms]
        axes[-1].set_xticks([(t - start) / 1000 for t in tick_ms], tick_labels)
        axes[-1].tick_params(axis="x", pad=7)
        fig.text(.05, .112, "Source: 0xArchive trades API. Empty bars have no open,\n"
                           "high, low or close; the CSV carries the last trade price\n"
                           "in a separate prev_close column.",
                 fontsize=w, va="top", color=gray, linespacing=1.0)
        fig.savefig(path)
        plt.close(fig)


def write_csv(path, bars, skip_empty):
    fields = list(Bar.__dataclass_fields__)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["timestamp", *fields, "empty", "prev_close"])
        prev_close = None
        for stamp, bar in bars.items():
            if not (skip_empty and bar.empty):
                writer.writerow([iso(stamp), *(getattr(bar, field) for field in fields),
                                 str(bar.empty).lower(), prev_close])
            if not bar.empty:
                prev_close = bar.close


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    parser.add_argument("--venue", choices=VENUES, default="hyperliquid")
    parser.add_argument("--coin", default="BTC")
    parser.add_argument("--start", help="ISO UTC instant at millisecond precision, e.g. 2026-12-10T12:00:00Z")
    parser.add_argument("--minutes", default="3", help="Window length in minutes (default: 3); fractions allowed")
    parser.add_argument("--intervals", default="1,5,15", help="Comma-separated CSV intervals in seconds (default: 1,5,15)")
    parser.add_argument("--skip-empty", action="store_true", help="Omit empty rows in the CSVs, not in the checks or chart")
    args = parser.parse_args()
    try:
        requested_start = utc_ms(args.start) if args.start is not None else None
        duration = finite_decimal(args.minutes) * MINUTE
        if duration <= 0 or duration != int(duration):
            raise ValueError("--minutes must give a positive whole number of milliseconds.")
        intervals = sorted(set(int(sec) for sec in args.intervals.split(",")))
        if intervals[0] < 1:
            raise ValueError("--intervals must contain positive integer seconds.")
    except (InvalidOperation, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else "--minutes must be numeric.")
    client = oxa.Client()
    try:
        now = datetime.now(timezone.utc)
        start, end, watermark, window_rule = choose_window(client, args.venue, args.coin, requested_start, int(duration), now)
        iso(end)  # Validate the requested end before fetching.
        rows = client.pages(route(args.venue, "trades", args.coin), {"start": start, "end": end - 1, "limit": 1000})
        trades, trade_stats = pair_trades(rows, start, end, args.venue)
        bars, interval_stats = {}, {}
        for sec in sorted(set(DEFAULT_INTERVALS) | set(intervals)):
            step = sec * 1000
            bars[sec], ties = build_bars(trades, start, end, step)
            empty = sum(bar.empty for bar in bars[sec].values())
            interval_stats[f"{sec}s"] = {"bars": len(bars[sec]), "empty_bars": empty,
                                         "boundary_trades": sum(trade.ms % step == 0 for trade in trades), **ties}
        input_totals, conservation, rollups = interval_checks(trades, bars, start, end)
        comparison = minute_check(client, args.venue, args.coin, bars[1], start, end)
    except (ValueError, KeyError, TypeError, InvalidOperation, OverflowError) as exc:
        raise SystemExit(f"Cannot build bars: {exc}") from None
    selected = chart_selection(trades, bars[1], start, end)
    failed = (not all(result["passed"] for result in (*conservation.values(), *rollups.values()))
              or comparison["status"] == "fail")
    summary = {
        "venue": args.venue, "coin": args.coin, "window": {"start_inclusive": iso(start), "end_exclusive": iso(end)},
        "window_rule": window_rule, "duration_minutes": Decimal(args.minutes),
        "finalized_through": iso(watermark) if watermark is not None else None,
        "chart_selection_rule": CHART_RULE, "chart_span": chart_details(bars, selected),
        "tie_order": "Ascending milliseconds, then first occurrence of each trade_id in paged API order.",
        "trade_rows": trade_stats, "input_totals": input_totals, "intervals": interval_stats,
        "csv_intervals_seconds": intervals, "skip_empty_csv_rows": args.skip_empty,
        "checks": {"passed": not failed, "conservation": conservation, "rollups": rollups, "one_minute_reference": comparison},
        "usage": {"api_pages_from_empty_cache": client.requests, "estimated_credits_from_empty_cache": client.credits},
    }
    output = Path("output")
    output.mkdir(exist_ok=True)
    dest = output / ("summary_lighter.json" if args.venue == "lighter" else "summary.json")
    dest.write_text(json.dumps(summary, indent=2, default=lambda d: format(d, "f")) + "\n", encoding="utf-8")
    print(f"{client.receipt()} ({client.fetched:,} live pages this run).")
    if failed:
        raise SystemExit(f"Verification failed; see {dest} for differences. No CSV or chart written.")
    slug = f"{args.venue}_{quote(args.coin, safe='')}"
    for sec in intervals:
        write_csv(Path("data") / f"{slug}_{sec}s.csv", bars[sec], args.skip_empty)
    if selected is None:
        print(f"No trades in the window. No chart written; see {dest}.")
        return
    chart = output / f"{slug}_second_bars.png"
    draw_chart(bars, selected, args.venue, args.coin, chart)
    print(f"{len(trades):,} trades from {trade_stats['rows_in_window']:,} legs. Saved {dest} and {chart}.")


if __name__ == "__main__":
    main()
