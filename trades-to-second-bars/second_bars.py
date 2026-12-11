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
import re
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, DecimalException, Inexact, localcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

import oxa

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MINUTE = 60_000
BINARY64_SCALE = 1 << 52
CHART_SPAN = 30_000
DEFAULT_INTERVALS = (1, 5, 15)
VENUES = {"hyperliquid": "Hyperliquid", "lighter": "Lighter"}
CANDLE_TYPES = {"trade", "liquidation"}
ZERO = Decimal(0)
COMPARE_FIELDS = ("open", "high", "low", "close", "volume", "trade_count")
CHART_RULE = ("First complete 30-second span aligned to :00 or :30 UTC with both a trade exactly "
              "on a 15s boundary and an empty 1s slot. Otherwise, show the aligned 30-second span "
              "containing the first trade, clipped to the window.")


@contextmanager
def exact_arithmetic():
    with localcontext() as ctx:
        ctx.prec = 50
        ctx.traps[Inexact] = True
        yield


def utc_ms(value):
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    if re.search(r"[.,]\d{4,}", value):
        raise ValueError("Use an ISO UTC timestamp at millisecond precision.")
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


class InvalidPage(RuntimeError):
    pass


class BarsClient(oxa.Client):
    _trade_bounds: ContextVar[tuple[int, int] | None] = ContextVar("trade_bounds", default=None)

    def get(self, path, params=None, kind="rows"):
        # The shared helper validates before writing the page to its cache.
        bounds = None
        if "/trades/" in path and params and "start" in params and "end" in params:
            bounds = (params["start"], params["end"])
        token = self._trade_bounds.set(bounds)
        try:
            return super().get(path, params, kind)
        finally:
            self._trade_bounds.reset(token)

    @staticmethod
    def _check(body, path):
        # oxa retries a cache entry on ValueError or SystemExit. An invalid
        # envelope is instead an input failure on both a cache hit and a live page.
        if not isinstance(body, dict) or body.get("success") is False:
            raise InvalidPage(f"Unexpected response shape on {path}.")
        if not isinstance(body.get("data"), list):
            raise InvalidPage(f"Expected a data list on {path}.")
        meta = body.get("meta")
        if not isinstance(meta, dict) or type(meta.get("has_more")) is not bool:
            raise InvalidPage(f"Expected pagination metadata with boolean has_more on {path}.")
        cursor = meta.get("next_cursor")
        if (cursor is not None and (not isinstance(cursor, str) or not cursor.strip())
                or meta["has_more"] != (cursor is not None)
                or meta["has_more"] and not body["data"]):
            raise InvalidPage(f"Contradictory pagination on {path}.")
        if "count" in meta and (type(meta["count"]) is not int or meta["count"] != len(body["data"])):
            raise InvalidPage(f"Page count does not match the data list on {path}.")
        _, _, venue, _, encoded_coin = path.split("/")
        if "venue" in meta and meta["venue"] != venue:
            raise InvalidPage(f"Page venue does not match the requested venue on {path}.")
        if "symbol" in meta and (not isinstance(meta["symbol"], str)
                                 or quote(meta["symbol"], safe="") != encoded_coin):
            raise InvalidPage(f"Page symbol does not match the requested symbol on {path}.")
        bounds = BarsClient._trade_bounds.get()
        if bounds is not None:
            for row in body["data"]:
                try:
                    trade_wire_timestamp(row, *bounds)
                except ValueError as exc:
                    # A malformed cached page must not be silently dropped and retried.
                    raise InvalidPage(str(exc)) from None

    def get_fresh(self, path, params):
        # The shared helper has no cache bypass. Keep its transport, retries and
        # tally, but never read from or write the persistent history cache here.
        history_cache = self.cache_dir
        with TemporaryDirectory(prefix="second-bars-probe-") as scratch:
            self.cache_dir = scratch
            try:
                return self.get(path, params)
            finally:
                self.cache_dir = history_cache


def validate_grid(start, end, intervals):
    steps = set(DEFAULT_INTERVALS) | set(intervals)
    if end - start >= MINUTE:
        steps.add(MINUTE // 1000)
    for seconds in sorted(steps):
        for edge, value in (("start", start), ("end", end)):
            if value % (seconds * 1000):
                raise ValueError(f"Window {edge} must align to the {seconds}s UTC grid.")


def choose_window(client, venue, coin, requested_start, duration, now):
    if requested_start is not None and utc(requested_start + duration) > now:
        raise ValueError("Window end must not be in the future (UTC).")
    today = utc_ms(now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat())
    day = today - oxa.DAY_MS
    watermark = None
    rule = "Yesterday UTC at 12:00."
    if venue == "lighter":
        probe = client.get_fresh(route(venue, "trades", coin),
                                 {"start": today - MINUTE, "end": today - 1, "limit": 1})
        raw = probe["meta"].get("finalized_through")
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
    if watermark is not None and end - 1 > watermark:
        raise ValueError(f"Lighter window extends beyond inclusive finalized_through {iso(watermark)}.")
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


def check_symbol(row, coin):
    for field in ("coin", "symbol"):
        if field in row and row[field] != coin:
            raise ValueError(f"Returned row {field} does not match the requested symbol.")


def trade_decimal(value):
    if type(value) not in (str, int):
        raise ValueError("Trade price and size must be decimal strings or integers.")
    return finite_decimal(value)


def trade_wire_timestamp(row, start, wire_end):
    try:
        stamp = utc_ms(row["timestamp"])
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("Expected a UTC trade timestamp at millisecond precision.") from None
    if not start <= stamp <= wire_end:
        raise ValueError("The API returned a trade outside the requested wire bounds.")
    return stamp


def pair_trades(rows, start, end, venue, coin):
    groups = defaultdict(list)
    rows_received = 0
    fields = ("side", "crossed", "price", "size")
    if venue == "lighter":
        fields += ("trade_type", "source", "is_maker")
    for row in rows:
        rows_received += 1
        check_symbol(row, coin)
        tid = row["trade_id"]
        if type(tid) is not int:
            raise ValueError("Expected an integer trade_id.")
        stamp = trade_wire_timestamp(row, start, end - 1)
        # Keep only bar inputs here; the raw page stays in the ignored API cache.
        groups[tid].append((stamp, {k: row[k] for k in fields if k in row}))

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
            key = stamp, trade_decimal(row["price"]), trade_decimal(row["size"]), kind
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
    tied_counts = [count for count in Counter(trade.ms for trade in trades).values() if count > 1]
    return trades, {"rows_received": rows_received, "rows_in_window": legs_in_window,
                    "tied_milliseconds": len(tied_counts), "trades_in_tied_milliseconds": sum(tied_counts),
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


@exact_arithmetic()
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


@exact_arithmetic()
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


@exact_arithmetic()
def totals(bars):
    return {"volume": sum((bar.volume for bar in bars), ZERO),
            "quote_volume": sum((bar.quote_volume for bar in bars), ZERO),
            "trade_count": sum(bar.trade_count for bar in bars)}


@exact_arithmetic()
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


@exact_arithmetic()
def minute_check(client, venue, coin, seconds, start, end):
    minutes = full_minutes(start, end)
    rule = ("Only complete UTC minutes. OHLC and count must match exactly. "
            "Accept a volume-only difference within (trade_count + 2) * 2^-52 * "
            "max(abs(derived), abs(archive)). This bound does not establish the cause of a difference.")
    checks = {"rule": rule, "complete_minutes": len(minutes), "candles_compared": 0,
              "both_absent": 0, "exact_value_matches": 0, "volume_within_tolerance": [], "mismatches": []}
    if not minutes:
        return {**checks, "status": "skipped", "reason": "No complete UTC minute in the window."}
    lo, hi = minutes[0], minutes[-1] + MINUTE
    derived = aggregate(seconds, start, end, MINUTE)
    archived = {}
    for row in client.pages(route(venue, "candles", coin),
                            {"interval": "1m", "start": lo, "end": hi - 1, "limit": 10_000}, "candles"):
        check_symbol(row, coin)
        stamp = utc_ms(row["timestamp"])
        if not lo <= stamp < hi:
            raise ValueError("Minute endpoint returned a candle outside the requested window.")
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
                checks["both_absent"] += 1
            else:
                checks["mismatches"].append({"timestamp": iso(stamp), "derived": actual, "archive": None})
            continue
        checks["candles_compared"] += 1
        changes = {field: {"derived": actual[field], "archive": expected[field]}
                   for field in COMPARE_FIELDS if actual[field] != expected[field]}
        record = {"timestamp": iso(stamp), "differences": changes}
        within_tolerance = False
        if "volume" in changes:
            delta = abs(bar.volume - expected["volume"])
            scaled_bound = (bar.trade_count + 2) * max(abs(bar.volume), abs(expected["volume"]))
            # Expanding a 50-significant-digit value by 2^-52 can add up to
            # 37 digits. Keep the reported bound exact too.
            with localcontext() as ctx:
                ctx.prec = 100
                bound = scaled_bound / BINARY64_SCALE
            changes["volume"].update({"absolute_difference": delta, "tolerance": bound})
            within_tolerance = changes.keys() == {"volume"} and delta <= bound
        if not changes:
            checks["exact_value_matches"] += 1
        elif within_tolerance:
            checks["volume_within_tolerance"].append(record)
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


def chart_example(bars, span):
    boundary = span.boundary_trade
    boundary_example = None
    if boundary is not None:
        opens = {f"{sec}s": bars[sec][boundary.ms].open for sec in DEFAULT_INTERVALS}
        if not all(price == boundary.price for price in opens.values()):
            raise ValueError("Chart boundary trade must set all three bar opens in tie order.")
        boundary_example = {"timestamp": iso(boundary.ms), "price": boundary.price, "bar_opens": opens}
    gap = next((t for t in slots(span.start, span.end, 1000) if bars[1][t].empty), None)
    empty_example = None
    if gap is not None:
        bar = bars[1][gap]
        previous = next((bars[1][t].close for t in range(gap - 1000, min(bars[1]) - 1, -1000)
                         if not bars[1][t].empty), None)
        empty_example = {"timestamp": iso(gap), "trade_count": bar.trade_count, "volume": bar.volume,
                         "quote_volume": bar.quote_volume, "open": bar.open, "high": bar.high,
                         "low": bar.low, "close": bar.close, "prev_close": previous}
    return {"boundary_trade": boundary_example, "empty_1s_slot": empty_example}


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
        body_floor = 2 * 72 * fig.get_figwidth() / 390  # Two display pixels at 390px wide.
        left, width = .175, .725
        panel_bottoms, panel_height = (.506, .338, .170), .115
        duration = (end - start) / 1000
        points_per_second = 72 * fig.get_figwidth() * width / duration
        # Fixed display gutter, not a growing hole at the end of longer bars.
        gutter = 5 / points_per_second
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
        min_body = body_floor * (spread + 2 * pad) / (72 * fig.get_figheight() * panel_height)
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
                body_left = lo
                body_right = hi - min(gutter, (hi - lo) * .25)
                mid = (body_left + body_right) / 2
                o, h, low, c = map(float, (bar.open, bar.high, bar.low, bar.close))
                color = oxa.GREEN if c > o else oxa.RED if c < o else oxa.INK
                if low != h:
                    ax.vlines(mid, low, h, color=color, linewidth=2.9, zorder=2)
                if abs(c - o) < min_body:
                    ax.hlines((o + c) / 2, body_left, body_right, color=color,
                              linewidth=body_floor, capstyle="butt", zorder=3)
                else:
                    ax.add_patch(Rectangle((body_left, min(o, c)), body_right - body_left, abs(c - o),
                                           facecolor=color, edgecolor="none", zorder=3))
            if boundary is not None:
                ax.axvline(boundary_x, color=oxa.AMBER, linewidth=1.5, zorder=1)
                ax.plot(boundary_x, float(bars[sec][boundary.ms].open), "o", markersize=9.2,
                        markerfacecolor=oxa.AMBER, markeredgecolor="white", markeredgewidth=1.6,
                        zorder=5, clip_on=False)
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
            annotate(gap_x, gap_fraction, f"{clock(gap)}: 0 trades,\nempty bar (no OHLC)", gray,
                     y=.723 if gap_fraction >= .30 else .690, target_y=.90)
        if boundary is not None:
            at = clock(boundary.ms)
            label_x = .85 if gap_x is None or gap_x < duration / 2 else .15
            annotate(boundary_x, label_x, f"Trade at {at}.000\nopens all three bars", oxa.AMBER, y=.693)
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


def publish(args, intervals, bars, selected, summary):
    slug = f"{args.venue}_{quote(args.coin, safe='')}"
    output = Path("output")
    dest = output / ("summary_lighter.json" if args.venue == "lighter" else "summary.json")
    chart = output / f"{slug}_second_bars.png"
    csv_paths = [Path("data") / f"{slug}_{sec}s.csv" for sec in intervals]
    # Stage everything before replacing any existing output. An error in CSV
    # serialization, chart rendering or summary generation leaves them intact.
    with TemporaryDirectory(dir=".", prefix=".second-bars-") as tmp:
        staged = Path(tmp)
        for sec, path in zip(intervals, csv_paths):
            write_csv(staged / path.name, bars[sec], args.skip_empty)
        draw_chart(bars, selected, args.venue, args.coin, staged / chart.name)
        (staged / dest.name).write_text(json.dumps(summary, indent=2, default=lambda d: format(d, "f")) + "\n",
                                        encoding="utf-8")
        output.mkdir(exist_ok=True)
        for path in (*csv_paths, chart, dest):
            (staged / path.name).replace(path)
    return dest, chart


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
        with exact_arithmetic():
            duration = finite_decimal(args.minutes) * MINUTE
        if duration <= 0 or duration != int(duration):
            raise ValueError("--minutes must give a positive whole number of milliseconds.")
        intervals = sorted(set(int(sec) for sec in args.intervals.split(",")))
        if intervals[0] < 1:
            raise ValueError("--intervals must contain positive integer seconds.")
        if requested_start is not None:
            validate_grid(requested_start, requested_start + int(duration), intervals)
    except (DecimalException, ValueError) as exc:
        parser.error(str(exc) if isinstance(exc, ValueError) else "--minutes must be an exact decimal duration.")
    client = BarsClient()
    try:
        now = datetime.now(timezone.utc)
        start, end, watermark, window_rule = choose_window(client, args.venue, args.coin, requested_start, int(duration), now)
        iso(end)  # Validate the requested end before fetching.
        validate_grid(start, end, intervals)
        rows = client.pages(route(args.venue, "trades", args.coin), {"start": start, "end": end - 1, "limit": 1000})
        trades, trade_stats = pair_trades(rows, start, end, args.venue, args.coin)
        bars, interval_stats = {}, {}
        for sec in sorted(set(DEFAULT_INTERVALS) | set(intervals)):
            step = sec * 1000
            bars[sec], ties = build_bars(trades, start, end, step)
            empty = sum(bar.empty for bar in bars[sec].values())
            interval_stats[f"{sec}s"] = {"bars": len(bars[sec]), "empty_bars": empty,
                                         "boundary_trades": sum(trade.ms % step == 0 for trade in trades), **ties}
        input_totals, conservation, rollups = interval_checks(trades, bars, start, end)
        comparison = minute_check(client, args.venue, args.coin, bars[1], start, end)
        selected = chart_selection(trades, bars[1], start, end)
        example = chart_example(bars, selected) if selected is not None else None
    except (ValueError, KeyError, TypeError, DecimalException, OverflowError, InvalidPage) as exc:
        raise SystemExit(f"Cannot build bars: {exc}") from None
    print(f"{client.receipt()} ({client.fetched:,} live pages this run, about {client.fresh_credits:,} live credits).")
    failures = {name: [key for key, result in checks.items() if not result["passed"]]
                for name, checks in (("conservation", conservation), ("rollups", rollups))}
    if any(failures.values()) or comparison["mismatches"]:
        failures["minute_mismatches"] = [item["timestamp"] for item in comparison["mismatches"]]
        raise SystemExit(f"Verification failed: {failures}. No CSV, chart or summary written.")
    if selected is None:
        print("No included trades in the window. No CSV, chart or summary written.")
        return
    summary = {
        "venue": args.venue, "coin": args.coin, "window": {"start_inclusive": iso(start), "end_exclusive": iso(end)},
        "window_rule": window_rule, "duration_minutes": Decimal(args.minutes),
        "finalized_through": iso(watermark) if watermark is not None else None,
        "chart_selection_rule": CHART_RULE, "chart_span": chart_details(bars, selected), "chart_example": example,
        "tie_order": "Ascending milliseconds, then first occurrence of each trade_id in paged API order.",
        "trade_rows": trade_stats, "input_totals": input_totals, "intervals": interval_stats,
        "csv_intervals_seconds": intervals, "skip_empty_csv_rows": args.skip_empty,
        "checks": {"passed": True, "conservation": conservation, "rollups": rollups, "one_minute_reference": comparison},
        "usage": {"api_pages_from_empty_cache": client.requests, "estimated_credits_from_empty_cache": client.credits},
    }
    if comparison["status"] == "skipped":
        summary["checks"]["skipped"] = ["one_minute_reference"]
    dest, chart = publish(args, intervals, bars, selected, summary)
    print(f"{len(trades):,} trades from {trade_stats['rows_in_window']:,} legs. Saved {dest} and {chart}.")


if __name__ == "__main__":
    main()
