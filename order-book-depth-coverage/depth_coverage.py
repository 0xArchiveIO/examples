"""Checkpoint-level depth measurement. Run order_book_depth_coverage.ipynb."""
import gzip
import hashlib
import json
import math
import statistics as st
import time
from bisect import bisect_left, bisect_right
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, Inexact, localcontext
from pathlib import Path
from types import SimpleNamespace

import oxa

BANDS = (100, 150, 450)
SIDES = ("bid", "ask")
VIEWS = (20, 50, None)
STATES = ("REACHED", "SHORT", "BOOK ENDED", "UNKNOWN")
HL, LT = "Hyperliquid", "Lighter"
HOUR = 3_600_000
DATA = Path("data")
SYMBOLS = ("BTC", "ETH", "TAO", "CASHCAT")


def digest(value):
    packed = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(packed.encode()).hexdigest()


def namespace(schema=4, validation=1, bands=BANDS, views=VIEWS):
    return "depth-" + digest([schema, validation, bands, views])[:20]


CACHE = DATA / "cache" / namespace()


def ms(timestamp):
    dt = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if dt.tzinfo is None or dt.microsecond % 1000:
        raise ValueError("Expected absolute millisecond time")
    return round(dt.timestamp() * 1000)


def iso(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def validate_window(start, end):
    if any(type(t) is not int or t % oxa.DAY_MS for t in (start, end)) or start >= end:
        raise ValueError("Use ordered UTC midnights in milliseconds")


def count(n):
    if type(n) is not int or n < 0:
        raise ValueError("Expected a nonnegative integer count")
    return n


def number(x):
    if isinstance(x, (bool, float)):
        raise ValueError("Expected decimal price or size")
    try:
        d = x if isinstance(x, Decimal) else Decimal(x)
    except (TypeError, InvalidOperation) as exc:
        raise ValueError("Invalid price or size") from exc
    if not d.is_finite() or d < 0:
        raise ValueError("Expected a finite nonnegative value")
    return d


def canonical(price):
    s = format(price, "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def ladder(levels, side):
    """Validate every supplied level, including empty prices beyond the bands."""
    prices, sizes = [], []
    previous = None
    for level in levels:
        p, size = number(level["px"]), number(level["sz"])
        if "n" in level:
            count(level["n"])
        if not p or (previous is not None and (p >= previous if side == "bid" else p <= previous)):
            raise ValueError("Expected positive, strictly best-first prices")
        if size:
            prices.append(p)
            sizes.append(size)
        previous = p
    return prices, sizes


def distances(prices, side, mid, sizes=None):
    sign = -1 if side == "bid" else 1
    ordered = [p.copy_negate() for p in prices] if sign == -1 else prices
    bands = {}
    running = Decimal(0)
    through = 0
    for b in BANDS:
        # Form the inclusive signed edge exactly. Inexact arithmetic here fails closed.
        edge = mid * (sign * 10000 + b) / 10000
        hit = bisect_left(ordered, edge)
        if hit == len(prices):
            break
        if sizes is not None:
            stop = bisect_right(ordered, edge)
            for i in range(through, stop):
                running += prices[i] * sizes[i]
            through = stop
        bands[str(b)] = [hit + 1, float(running) if sizes is not None else None]
    # Division can recur; only the distance display uses rounded ratios.
    with localcontext() as ctx:
        ctx.traps[Inexact] = False
        reach = {str(v or "all"): float(abs(prices[min(v or len(prices), len(prices)) - 1] - mid)
                                        * 10000 / mid) for v in VIEWS}
    return {"served": len(prices), "bands": bands, "reach_bps": reach}


def checkpoint(row, venue, symbol) -> dict:
    if row["symbol"] != symbol:
        raise ValueError("Mixed instruments")
    ladders = {s: ladder(row[s + "s"], s) for s in SIDES}
    zero = {s: len(row[s + "s"]) - len(ladders[s][0]) for s in SIDES}
    totals = {s: count(row[s + "_levels"]) if venue == HL else None for s in SIDES}
    if any(n is not None and n < len(ladders[s][0]) for s, n in totals.items()):
        raise ValueError("Resting prices exceed the reported total")
    out = {"t": ms(row["timestamp"]), "zero": zero}
    if any(not p for p, _ in ladders.values()):
        return dict(out, skip="empty")
    bid, ask = (ladders[s][0][0] for s in SIDES)
    if bid >= ask:
        return dict(out, skip="crossed_or_locked")
    with localcontext() as ctx:
        ctx.prec = 128
        ctx.traps[Inexact] = True
        mid = (bid + ask) / 2
        for side, (prices, sizes) in ladders.items():
            d = distances(prices, side, mid, sizes)
            d["total"] = totals[side]
            if venue == HL and symbol == "BTC":
                d["best"] = canonical(prices[0])
                d["prefix"] = digest([canonical(p) for p in prices[:1000]])
            out[side] = d
    return out


def project_l4(book, meta) -> dict:
    if meta.get("has_more") or meta.get("next_cursor"):
        raise ValueError("Partial L4 response")
    if book["coin"] != "BTC" or count(meta["count"]) != len(book["bids"]) + len(book["asks"]):
        raise ValueError("Wrong L4 instrument or order count")
    prices = {}
    for side in SIDES:
        orders = book[side + "s"]
        if count(book[side + "_count"]) != len(orders):
            raise ValueError("Partial L4 side")
        distinct = set()
        for o in orders:
            p, size = number(o["price"]), number(o["size"])
            if not p or not size:
                raise ValueError("L4 requires positive resting price and size")
            distinct.add(p)
        prices[side] = sorted(distinct, reverse=side == "bid")
    out = {"t": ms(book["timestamp"]), "orders": meta["count"]}
    if not all(prices.values()) or prices["bid"][0] >= prices["ask"][0]:
        return dict(out, skip="empty_or_crossed")
    with localcontext() as ctx:
        ctx.prec = 128
        ctx.traps[Inexact] = True
        mid = (prices["bid"][0] + prices["ask"][0]) / 2
        for side, ps in prices.items():
            d = distances(ps, side, mid)
            d.update(total=len(ps), top=[canonical(p) for p in ps[:1000]],
                     past_500=abs(ps[-1] - mid) * 10000 > mid * 500)
            out[side] = d
    return out


def classify(depth, band, view):
    served = depth["served"]
    held = min(served, view) if view is not None else served
    hit = depth["bands"].get(str(band))
    if hit and hit[0] <= held:
        return "REACHED", hit[1]
    if held < served:
        return "SHORT", None
    return ("BOOK ENDED" if served == depth["total"] else "UNKNOWN"), None


class CostStop(Exception):
    """Heuristic applied on a fresh L4 cache miss, never to a local read."""


def project_page(body, path, params):
    oxa.Client._check(body, path)
    data, meta = body["data"], body["meta"]
    _, _, venue, _, symbol, *_ = path.split("/")
    if (meta["symbol"], meta["venue"]) != (symbol, venue):
        raise ValueError("Wrong page instrument")
    if path.endswith("/l4"):
        reduced = project_l4(data, meta)
    else:
        if not isinstance(data, list) or len(data) != count(meta["count"]):
            raise ValueError("Checkpoint count mismatch")
        reduced = [checkpoint(r, HL if venue == "hyperliquid" else LT, symbol) for r in data]
    page = {"data": reduced, "meta": {k: meta[k] for k in
            ("count", "symbol", "venue", "has_more", "next_cursor", "capture_gaps") if k in meta}}
    page["checksum"] = digest([namespace(), path, params, page])
    return page


def validate_page(body, path, params):
    data, meta = body["data"], body["meta"]
    if body["checksum"] != digest([namespace(), path, params, {"data": data, "meta": meta}]):
        raise ValueError("Page checksum mismatch; use a separate empty cache")
    if path.split("/")[2:5] != [meta["venue"], "orderbook", meta["symbol"]]:
        raise ValueError("Cached page instrument mismatch")
    n = count(meta["count"])
    if path.endswith("/l4"):
        if meta.get("has_more") or meta.get("next_cursor") or n != count(data["orders"]):
            raise ValueError("Incomplete L4 page")
        rows = [data]
    else:
        if n != len(data) or n > params["limit"]:
            raise ValueError("Wrong projected checkpoint count")
        rows = data
    for r in rows:
        count(r["t"])
        if "skip" in r:
            continue
        for s in SIDES:
            d = r[s]
            served = count(d["served"])
            if not served or (d["total"] is not None and count(d["total"]) < served):
                raise ValueError("Wrong projected price count")
            for b, hit in d["bands"].items():
                if int(b) not in BANDS or not 1 <= count(hit[0]) <= served:
                    raise ValueError("Impossible crossing index")


class CompactPages:
    """Project before the shared helper caches JSON. Validate fresh and local reads."""
    def __init__(self, client, offline=False):
        self.client, self.http, self.offline = client, client.session, offline
        self.http.headers["Accept-Encoding"] = "gzip"
        client.session = self
        self.calls = self.download = self.decoded = 0
        self.last = 0
        self.manifest = []
        self.l4_costs = []

    def page(self, path, params):
        l4 = path.endswith("/l4")
        before = self.client.credits
        page = self.client.get(path, params, kind="l4" if l4 else "rows")
        validate_page(page, path, params)
        self.manifest.append(page["checksum"])
        if l4:
            self.l4_costs.append(self.client.credits - before)
        return page

    def get(self, url, **kwargs):
        # oxa only invokes the transport on a miss, including retry attempts.
        if self.offline:
            raise RuntimeError("Offline cache miss: download this window before using offline mode")
        if url.endswith("/l4") and self.client.fresh_credits + 2 * max(self.l4_costs, default=25) >= 2500:
            raise CostStop
        if self.calls >= 2500:
            raise RuntimeError("HTTP attempt limit exceeded")
        time.sleep(max(0, self.last + 0.075 - time.monotonic()))
        self.last = time.monotonic()
        self.calls += 1
        with self.http.get(url, **kwargs, stream=True) as response:
            if response.status_code != 200:
                response.content  # Buffer the error for oxa's retry handling.
                return response
            raw = response.raw.read(decode_content=False)
            self.download += len(raw)
            payload = gzip.decompress(raw) if response.headers.get("Content-Encoding") == "gzip" else raw
            self.decoded += len(payload)
            body = json.loads(payload, parse_float=Decimal)
            page = project_page(body, url[len(oxa.API):], kwargs["params"])
            return SimpleNamespace(status_code=200, headers=response.headers, json=lambda: page)


def validate_selection(snapshot, symbols):
    if set(snapshot) != {"observed_at", "ranked", "rule"}:
        raise ValueError("Unexpected ranking metadata")
    ms(snapshot["observed_at"])
    ranked = snapshot["ranked"]
    names = []
    sort_keys = []
    for rank, r in enumerate(ranked, 1):
        if set(r) != {"symbol", "rank", "dayNtlVlm"} or count(r["rank"]) != rank:
            raise ValueError("Expected consecutive ranks")
        names.append(r["symbol"])
        sort_keys.append((number(r["dayNtlVlm"]).copy_negate(), r["symbol"]))
    if len(set(names)) != len(names) or sort_keys != sorted(sort_keys):
        raise ValueError("Duplicate or incorrectly ordered markets")
    if len(names) < 40 or tuple(symbols) != SYMBOLS or tuple(names[i] for i in (0, 1, 19, 39)) != SYMBOLS:
        raise ValueError("Symbols do not match the saved ranking")
    return snapshot


def frozen_selection(symbols):
    return validate_selection(json.loads(Path(__file__).with_name("selection.json").read_text()), symbols)


def validate_window_row_order(rows):
    if any(a["t"] >= b["t"] for a, b in zip(rows, rows[1:])):
        raise ValueError("Duplicate or unordered checkpoints")


def history(wire, venue, symbol, start, end):
    params = {"start": start - 1, "end": end - 1, "limit": 100}
    suffix = "l2/history"
    if venue == LT:
        params.update(granularity="checkpoint", limit=250)
        suffix = "history"
    path = f"/v1/{venue.lower()}/orderbook/{symbol}/{suffix}"
    rows, gaps, seen = [], set(), set()
    while True:
        page = wire.page(path, params.copy())
        meta = page["meta"]
        rows.extend(r for r in page["data"] if start <= r["t"] < end)
        for gap in meta.get("capture_gaps", []):
            lo, hi = count(gap["start_ms"]), count(gap["end_ms"])
            if lo >= hi:
                raise ValueError("Invalid capture gap")
            if lo < end and hi > start:
                gaps.add((lo, hi))
        cursor = meta.get("next_cursor")
        if meta.get("has_more", bool(cursor)) != bool(cursor) or cursor in seen:
            raise ValueError("Missing, contradictory or repeated cursor")
        if not cursor:
            break
        seen.add(cursor)
        params["cursor"] = cursor
    validate_window_row_order(rows)
    # A later page may report an earlier gap. Apply the union only after pagination.
    valid = [r for r in rows if not any(lo <= r["t"] < hi for lo, hi in gaps)]
    info = coverage(valid, start, end)
    info.update(returned=len(rows), flagged_gaps=len(gaps), excluded_in_gaps=len(rows) - len(valid),
                zero_size_levels={s: sum(r["zero"][s] for r in rows) for s in SIDES})
    return [r for r in valid if "skip" not in r], info


def coverage(rows, start, end):
    ts = [r["t"] for r in rows if "skip" not in r]
    hours = {(t - start) // HOUR for t in ts}
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    return {"valid": len(ts), "empty": sum(r.get("skip") == "empty" for r in rows),
            "crossed_or_locked": sum(r.get("skip") == "crossed_or_locked" for r in rows),
            "hours_present": len(hours), "missing_hours": math.ceil((end - start) / HOUR) - len(hours),
            "minutes_present": len({t // 60000 for t in ts}),
            "median_gap_ms": st.median(gaps) if gaps else None, "max_gap_ms": max(gaps, default=None)}


def percentiles(values):
    if not values:
        return None
    values = sorted(values)
    return {"min": values[0], "p5": values[math.ceil(0.05 * len(values)) - 1], "median": st.median(values),
            "p95": values[math.ceil(0.95 * len(values)) - 1], "max": values[-1]}


def aggregate(rows, side):
    sides = [r[side] for r in rows if "skip" not in r]
    reported = [d for d in sides if d["total"] is not None]
    totals = [d["total"] for d in reported]
    levels = {"served": percentiles([d["served"] for d in sides]), "total": percentiles(totals),
              "served_lt_total": sum(d["served"] < d["total"] for d in reported) if totals else None,
              "served_ne_min_1000_total": sum(d["served"] != min(1000, d["total"]) for d in reported)
              if totals else None}
    cells, needed = {}, {}
    for band in BANDS:
        needed[str(band)] = summarize([outcome(d, band) for d in sides])
        cells[str(band)] = views = {}
        for view in VIEWS:
            outcomes = [classify(d, band, view) for d in sides]
            counts = Counter(state for state, _ in outcomes)
            sizes = [usd for _, usd in outcomes if usd is not None]
            cell = {"snapshots": len(sides), "median_usd": st.median(sizes) if sizes else None}
            for state in STATES:
                key = state.lower().replace(" ", "_")
                cell[key] = counts[state]
                cell[key + "_pct"] = 100 * counts[state] / len(sides)
            views[str(view or "all")] = cell
    reach = {}
    for view in VIEWS:
        key = str(view or "all")
        # For Lighter, removed visible levels prove truncation. Without a total,
        # a view containing all returned prices is indeterminate, not complete.
        held = [min(d["served"], view) if view else d["served"] for d in sides]
        shorter = sum(k < (d["total"] if d["total"] is not None else d["served"])
                      for d, k in zip(sides, held))
        uncertain = sum(d["total"] is None and k == d["served"] for d, k in zip(sides, held))
        reach[key] = {"reach_bps": percentiles([d["reach_bps"][key] for d in sides]),
                      "truncated_share": shorter / len(sides),
                      "truncation_unknown_share": uncertain / len(sides)}
    return {"levels": levels, "bands": cells, "views": reach, "levels_needed": needed}


def outcome(d, band):
    """A missing crossing in a truncated book would require at least served + 1."""
    hit = d["bands"].get(str(band))
    if hit:
        return "REACHED", hit[0]
    if d["served"] == d["total"]:
        return "BOOK ENDED", None
    return "UNKNOWN", d["served"] + 1


def joint(row, band):
    a, b = (outcome(row[s], band) for s in SIDES)
    # One known end precludes a joint crossing even if the other side is unknown.
    if "BOOK ENDED" in (a[0], b[0]):
        return "BOOK ENDED", None
    assert a[1] is not None and b[1] is not None
    return ("UNKNOWN" if "UNKNOWN" in (a[0], b[0]) else "REACHED"), max(a[1], b[1])


def summarize(outcomes):
    observed = [n for status, n in outcomes if status == "REACHED"]
    bounds = [n for status, n in outcomes if status == "UNKNOWN"]
    stats = percentiles(observed) or {}
    return {"valid": len(outcomes), "observed": len(observed), "unknown": len(bounds),
            "book_ended": len(outcomes) - len(observed) - len(bounds),
            "unknown_lower_bound_levels": percentiles(bounds),
            **{k: stats.get(k) for k in ("median", "p95", "max")}}


def paired(rows):
    return {str(b): summarize([joint(row, b) for row in rows]) for b in BANDS}


def miss_bounds(rows):
    """A definite miss on either side resolves the pair even if its peer is unknown."""
    counts = Counter()
    for r in rows:
        states = set()
        for side in SIDES:
            depth = r[side]
            state = classify(depth, 450, 50)[0]
            # The full crossing can be unknown even when all 50 prices missed.
            # Count this as a definite slice miss only in the pair tally.
            if state == "UNKNOWN" and depth["served"] >= 50:
                state = "SHORT"
            states.add(state)
        for state in ("BOOK ENDED", "SHORT", "UNKNOWN", "REACHED"):
            if state in states:
                counts[state] += 1
                break
    n = len(rows)
    lower = counts["SHORT"] + counts["BOOK ENDED"]
    upper = lower + counts["UNKNOWN"]
    return {"valid": n, "short": counts["SHORT"], "book_ended": counts["BOOK ENDED"],
            "unknown": counts["UNKNOWN"], "both_reached": counts["REACHED"],
            "lower_pct": 100 * lower / n, "upper_pct": 100 * upper / n,
            "majority": "yes" if 2 * lower > n else "no" if 2 * upper <= n else "undecidable"}


def verify_l4(row, book):
    if "skip" in book or row["t"] != book["t"]:
        return False, {}
    lengths = {}
    matched = True
    for s in SIDES:
        a, b = row[s], book[s]
        length = min(a["served"], b["served"], 1000)
        lengths[s] = length
        matched &= (length > 0 and a["best"] == b["top"][0] and a["total"] == b["served"]
                    and a["prefix"] == digest(b["top"][:length]))
    return matched, lengths


def slots(rows, start, end):
    schedule = [None] * ((end - start) // (6 * HOUR))
    for row in rows:
        i = (row["t"] - start) // (6 * HOUR)
        if schedule[i] is None:
            schedule[i] = row
    return schedule


def l4_sample(wire, schedule):
    verified = []
    lengths = {s: [] for s in SIDES}
    fetched = rejected = 0
    stop = None
    for row in schedule:
        if row is None:
            continue
        try:
            book = wire.page("/v1/hyperliquid/orderbook/BTC/l4", {"timestamp": row["t"]})["data"]
        except CostStop:
            stop = ("L4 sampling stopped at the study's estimated cost threshold. This threshold "
                    "is not an account balance or a guaranteed spending cap.")
            break
        fetched += 1
        matched, compared = verify_l4(row, book)
        for side, n in compared.items():
            lengths[side].append(n)
        if matched:
            verified.append(book)
        else:
            rejected += 1
        if fetched == 2 and rejected:
            stop = "L4 sampling stopped because one or both of the first two books did not match L2."
            break
    pairs = paired(verified)
    return {"scheduled": len(schedule), "fetched": fetched, "jointly_verified": len(verified),
            "rejected": rejected, "not_fetched": len(schedule) - fetched, "stop_reason": stop,
            "prefix_lengths": {s: percentiles(lengths[s]) for s in SIDES},
            "both_over_500": sum(all(b[s]["past_500"] for s in SIDES) for b in verified),
            "reached_450": pairs["450"]["observed"], "ended_450": pairs["450"]["book_ended"],
            "unknown_450": rejected + pairs["450"]["unknown"], "paired": pairs,
            "sides": {s: {"reach_bps": percentiles([b[s]["reach_bps"]["all"] for b in verified]),
                          "levels_needed": {str(k): summarize([outcome(b[s], k) for b in verified]) for k in BANDS}}
                      for s in SIDES}}


def cost_receipt(wire, seconds):
    c = wire.client
    l4 = sum(wire.l4_costs)
    split = {"l2_pages": c.requests - len(wire.l4_costs), "l4_books": len(wire.l4_costs),
             "l2_credits": c.credits - l4, "l4_credits": l4, "estimated_credits": c.credits}
    run = {"requests": wire.calls, "cache_hits": c.cache_hits, "fresh_credits": c.fresh_credits,
           "payload_bytes": wire.download, "decoded_bytes": wire.decoded, "seconds": round(seconds, 3)}
    # Only carry forward measured cold metrics for this exact ordered page manifest.
    # Never use an earlier summary, which could contain unrelated observations.
    path = Path(c.cache_dir) / ("receipt-" + digest(wire.manifest) + ".json")
    measured = None
    if c.cache_hits == 0:
        measured = run
        path.write_text(json.dumps(measured))
    elif path.exists():
        evidence = json.loads(path.read_text())
        if (set(evidence) == set(run) and all(type(v) in (float, int) and math.isfinite(v) and v >= 0
                                              for v in evidence.values()) and evidence["cache_hits"] == 0
                and evidence["fresh_credits"] == c.credits and evidence["requests"] >= c.requests):
            measured = {k: evidence[k] for k in run}
    return {"empty_cache": {**split, "measured": measured}, "this_run": run,
            "rule": "At least one credit per page. Round up every 1,000 L2 books or 5,000 L4 orders. "
                    "Before each fresh L4 request, stop if fresh credits plus twice the largest L4 "
                    "page so far (initial estimate 25) reach 2,500. Not a guaranteed cap."}


def study(start, end, symbols, offline=False):
    validate_window(start, end)
    snapshot = frozen_selection(symbols)
    begin = time.monotonic()
    wire = CompactPages(oxa.Client(str(CACHE)), offline=offline)
    markets, checks, schedule = {}, {}, []
    try:
        for symbol in symbols:
            markets[symbol], checks[symbol] = {}, {}
            for venue in (HL, LT):
                rows, info = history(wire, venue, symbol, start, end)
                if info["missing_hours"]:
                    raise ValueError(f"{venue} {symbol}: at least one UTC hour has no valid checkpoint")
                checks[symbol][venue] = info
                sides = {s: aggregate(rows, s) for s in SIDES}
                markets[symbol][venue] = {**sides, "paired": paired(rows),
                    "first50_missed_450": miss_bounds(rows),
                    "lower_median_bps": {str(v or "all"): min(s["views"][str(v or "all")]["reach_bps"]["median"]
                                                               for s in sides.values()) for v in VIEWS}}
                if symbol == "BTC" and venue == HL:
                    schedule = slots(rows, start, end)
        sample = l4_sample(wire, schedule)
    finally:
        wire.http.close()
    flags = Counter(m["first50_missed_450"]["majority"] for p in markets.values() for m in p.values())
    # Only computed aggregates and fixed parameter fields cross this boundary.
    return {"parameters": {"start": iso(start), "end_exclusive": iso(end), "symbols": list(symbols),
             "bands_bps": list(BANDS), "views": [20, 50, "all"], "ranking_observed_at": snapshot["observed_at"],
             "depth": "Depth statistics describe the levels returned by these requests.",
             "paired": "Maximum of the two one-based level counts at each checkpoint. Median, nearest-rank "
                       "p95 and maximum use observed pairs only. Unknown lower bounds assume a crossing exists.",
             "l4_rule": "Hyperliquid BTC, first valid checkpoint per six-hour UTC interval; both sides must match."},
            "valid_checkpoints": sum(v["valid"] for pair in checks.values() for v in pair.values()),
            "headline": {"markets": sum(flags.values()), "majority_missed": flags["yes"],
                         "undecidable": flags["undecidable"]},
            "coverage": checks, "markets": markets, "l4_sample": sample,
            "cost": cost_receipt(wire, time.monotonic() - begin)}


def publish(summary):
    from charts import render
    render(summary, DATA)
    (DATA / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
