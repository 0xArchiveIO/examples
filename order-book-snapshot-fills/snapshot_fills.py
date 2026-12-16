"""Replay Hyperliquid BTC depth and test hypothetical IOC limits.

Run build_notebook.py and execute snapshot_fills.ipynb, or call study().
All internal timestamps are UTC milliseconds. Prices and sizes are USD and BTC.
"""
from bisect import bisect_left, bisect_right, insort
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import groupby
import json
from math import fsum, isclose, isfinite
from pathlib import Path
import re
from statistics import median, quantiles
import tempfile
import time

import oxa

BOOK = "/v1/hyperliquid/orderbook/BTC"
PATHS = {"checkpoints": BOOK + "/l2/history", "diffs": BOOK + "/l2/diffs",
         "native": BOOK + "/history", "trades": "/v1/hyperliquid/trades/BTC",
         "tail": BOOK + "/l4"}
SIDES = {"B": "bid", "A": "ask"}
STEP = 250
GAP_MS = 2000


def require(condition, message):
    if not condition:
        raise ValueError(message)


def ms(stamp):
    parts = re.fullmatch(r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:[.,](\d+))?(Z|[+-]\d\d:\d\d)", stamp)
    if not parts:
        raise ValueError("Expected zoned ISO timestamp")
    clock, fraction, zone = parts.groups()
    fraction = fraction or ""
    require(not fraction[3:].strip("0"), "Expected millisecond precision")
    dt = datetime.fromisoformat(clock + zone.replace("Z", "+00:00"))
    return (dt - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1) + int(
        fraction[:3].ljust(3, "0"))


def iso(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).isoformat(timespec="milliseconds")


def number(x, zero=False):
    v = float(x)
    require(not isinstance(x, bool) and isfinite(v) and (v >= 0 if zero else v > 0),
            "Invalid price or size")
    return v


class History:
    """Use the shared cache; limit live sends and validate page boundaries."""
    def __init__(self, client, budget):
        self.client = client
        self.budget = budget
        self.pages = Counter()
        self.credits = Counter()
        self.attempts = 0
        self.last = 0

    def __enter__(self):
        client = self.client
        self.initial = {k: getattr(client, k) for k in
                        ("requests", "credits", "fetched", "cache_hits", "fresh_credits")}
        self.send = send = client.session.send
        self.had_override = "send" in vars(client.session)

        def paced(*args, **kwargs):
            wait = self.last + 0.075 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.last = time.monotonic()
            self.attempts += 1
            return send(*args, **kwargs)

        client.session.send = paced
        return self

    def __exit__(self, *exc):
        if self.had_override:
            self.client.session.send = self.send
        else:
            del self.client.session.send

    def get(self, name, query):
        c = self.client
        before = c.credits
        if self.budget is not None and before - self.initial["credits"] >= self.budget:
            raise ValueError("Credit target reached. Pages cached; shorten HOURS or raise BUDGET.")
        kind = {"diffs": "flat", "tail": "l4"}.get(name, "rows")
        page = c.get(PATHS[name], query, kind)
        self.pages[name] += 1
        self.credits[name] += c.credits - before
        require(page.get("success") is True, "Unsuccessful response")
        return page

    def rows(self, name, start, end):
        limit = {"checkpoints": 100, "trades": 5000}.get(name, 1000)
        # Checkpoint and native starts are exclusive. Diffs and trades use
        # compound cursors: positive block/trade IDs can include the start ms.
        # All four ends are inclusive. For diffs we also need the seed ms.
        query = dict(start=start if name == "diffs" else start - 1, end=end - 1, limit=limit)
        withheld = {}
        seen = set()
        previous = start - 1
        while True:
            page = self.get(name, query)
            rows, meta = page["data"], page["meta"]
            cursor, more = meta.get("next_cursor"), meta["has_more"]
            require(isinstance(rows, list) and len(rows) == meta["count"] and
                    more is bool(cursor) and (not more or rows and cursor not in seen),
                    f"Invalid or stuck {name} page")
            tail = ms(rows[-1]["timestamp"]) if more and name == "native" else None
            if name == "native":
                observations = {(ms(r["timestamp"]), r["source"]): r for r in rows}
                require(len(observations) == len(rows), "Duplicate native observation")
                require(all(observations.get(k) == r for k, r in withheld.items()),
                        "Missing or changed native tie")
                withheld = {k: r for k, r in observations.items() if k[0] == tail}
            for row in rows:
                t = ms(row["timestamp"])
                require(query["start"] <= t < end, f"Out of range {name} row")
                if name in ("native", "checkpoints"):
                    require(t > query["start"], f"Repeated {name} boundary")
                if name != "diffs":
                    require(row["symbol"] == "BTC" and t >= previous, f"Invalid {name} order or symbol")
                    previous = t
                if start <= t < end and t != tail:
                    yield t, row
            if not more:
                return
            seen.add(cursor)
            if tail is not None:
                # The time-only cursor can split a group of tied source timestamps.
                require(str(cursor) == str(tail) and tail - 1 > query["start"], "Native tie exceeds page capacity or has a bad cursor")
                query["start"] = tail - 1
            else:
                query["cursor"] = cursor

    def receipt(self):
        delta = {k: getattr(self.client, k) - v for k, v in self.initial.items()}
        return dict(pages_if_cache_empty=delta["requests"], credits_if_cache_empty=delta["credits"],
                    live_requests=self.attempts, fetched_pages=delta["fetched"],
                    cache_hits=delta["cache_hits"], credits_this_run=delta["fresh_credits"],
                    pages_by_route=dict(self.pages),
                    credits_by_route_if_cache_empty=dict(self.credits))


def checkpoint(row):
    levels = {}
    for side, name in SIDES.items():
        rows = row[name + "s"]
        values = {number(x["px"]): (number(x["sz"]), x["n"]) for x in rows}
        require(0 < len(values) == len(rows) <= row[name + "_levels"] and
                all(type(n) is int and n > 0 for _, n in values.values()), "Invalid checkpoint")
        levels[side] = values
    require(max(levels["B"]) < min(levels["A"]), "Locked or crossed checkpoint")
    return levels


def close(a, b):
    return isclose(a, b, abs_tol=1e-9, rel_tol=1e-9)


def matches(book, cp, row):
    """Check every served level plus the full side's count and total size."""
    for side, name in SIDES.items():
        levels = book[side]
        prices = sorted(levels, reverse=side == "B")[:len(cp[side])]
        if (len(levels) != row[name + "_levels"] or set(prices) != cp[side].keys() or
                not close(fsum(x[0] for x in levels.values()), row["total_" + name + "_size"])):
            return False
        for px, (size, count) in cp[side].items():
            if levels[px][1] != count or not close(levels[px][0], size):
                return False
    return True


def seed(history, t, row, cp):
    # Unchanged levels below the returned checkpoint can surface at the next one.
    if all(len(cp[s]) == row[k + "_levels"] for s, k in SIDES.items()):
        require(matches(cp, cp, row), "Inconsistent complete checkpoint totals")
        return cp
    page = history.get("tail", {"timestamp": t})
    snap = page["data"]
    require(ms(snap["timestamp"]) == t and snap["coin"] == "BTC" and
            len(snap["bids"]) + len(snap["asks"]) == page["meta"]["count"], "Wrong L4 seed")
    book = {}
    for side, name in SIDES.items():
        orders = defaultdict(list)
        for r in snap[name + "s"]:
            orders[number(r["price"])].append(number(r["size"]))
        book[side] = {px: (fsum(sizes), len(sizes)) for px, sizes in orders.items()}
    # L2 is authoritative within its own span, even after a failed replay.
    # Never import L4 levels there. Validate the combined book against both
    # full side totals before admitting the tail.
    for s, levels in cp.items():
        edge = min(levels) if s == "B" else max(levels)
        tail = {px: v for px, v in book[s].items() if (px < edge if s == "B" else px > edge)}
        book[s] = levels | tail
    require(matches(book, cp, row), "Unverified deep tail: inconsistent level count or total size")
    return book


def changes(rows, times):
    """Keep each block whole across pages. Flag reversals before sorting."""
    intervals = [[] for _ in times[:-1]]
    issues = [set() for _ in intervals]
    previous = None
    prior_i = 0
    seed_blocks = set()
    for t, r in rows:
        side, block = r["side"], r["block_number"]
        px, size, n = number(r["price"]), number(r["size"], zero=True), r["count"]
        require(type(block) is int and block > 0 and side in SIDES and type(n) is int
                and n >= 0 and (n == 0) == (size == 0), "Invalid diff")
        # Inspect the initial boundary too, but never reapply its changes.
        if t == times[0]:
            seed_blocks.add(block)
        i = max(0, bisect_left(times, t) - 1)  # (left checkpoint, right checkpoint]
        # The diff cursor orders a block by B before A, then ascending price.
        # Strict order also rules out repeated replacements at the same level.
        key = (t, block, side == "A", px)
        if previous is not None and (key <= previous or block < previous[1] or
                                     (block == previous[1] and t != previous[0])):
            for j in range(min(prior_i, i), max(prior_i, i) + 1):
                issues[j].add("order_or_duplicate")
        previous, prior_i = key, i
        if t != times[0]:
            intervals[i].append((t, block, side, px, size, n))
    if len(seed_blocks) > 1:
        issues[0].add("ambiguous_boundary")
    for i, interval in enumerate(intervals):
        if issues[i]:
            interval.sort()
        if len({r[1] for r in interval if r[0] == times[i + 1]}) > 1:
            issues[i].add("ambiguous_boundary")
            if i + 1 < len(issues):
                issues[i + 1].add("ambiguous_boundary")
    return intervals, issues


def apply(book, change):
    _, _, side, px, size, count = change
    if size == 0:
        book[side].pop(px, None)
    else:
        book[side][px] = (size, count)


def verify(history, checkpoints, start, end):
    times = [t for t, _ in checkpoints]
    require(len(set(times)) == len(times), "Duplicate checkpoint timestamp")
    rows = history.rows("diffs", times[0], times[-1] + 1)
    intervals, issues = changes(rows, times)
    cp = checkpoint(checkpoints[0][1])
    seeds = []
    stats = Counter()
    # A checkpoint without a change must not split a long silence in two.
    stamps = sorted({r[0] for events in intervals for r in events})
    edges = [times[0], *stamps, times[-1]]
    for left, right in zip(edges, edges[1:]):
        if right - left > GAP_MS:
            for j in range(bisect_right(times, left) - 1, bisect_left(times, right)):
                issues[j].add("gap")
    max_gap = max((b - a for a, b in zip(stamps, stamps[1:])), default=None)
    bad_ms = 0
    failures = []
    book = None
    for i, events in enumerate(intervals):
        a, row = checkpoints[i]
        b, next_row = checkpoints[i + 1]
        if book is None:
            book = seed(history, a, row, cp)
        else:
            book = {s: book[s] | cp[s] for s in SIDES}
        seeds.append(book)
        book = {s: book[s].copy() for s in SIDES}
        cp = checkpoint(next_row)
        prev, last_block = a, None
        before = None
        for change in events:
            t, block = change[:2]
            if t == b and before is None:
                before = matches(book, cp, next_row)
            if block != last_block:
                stats["diff_blocks"] += 1
                stats["same_ms_blocks"] += t == prev
                prev, last_block = t, block
            apply(book, change)
        match = matches(book, cp, next_row)
        stats["matched"] += match
        stats["matched_before_boundary"] += match if before is None else before
        stats["boundaries_with_diffs"] += before is not None
        if not match:
            issues[i].add("checkpoint_mismatch")
        if issues[i]:
            bad_ms += max(0, min(end, b) - max(start, a))
            differing = {s: sum(px not in book[s] or book[s][px][1] != n or
                                not close(book[s][px][0], qty)
                                for px, (qty, n) in levels.items()) for s, levels in cp.items()}
            failures.append(dict(start=iso(a), end=iso(b), duration_s=(b - a) / 1000,
                                 reasons=sorted(issues[i]),
                                 differing_returned_levels=differing))
            book = None
    n = len(intervals)
    stats.update(dict(compared=n, mismatched=n - stats["matched"],
                      diff_rows=sum(map(len, intervals)),
                      unverified_intervals=len(failures)))
    proof = dict(stats, max_diff_gap_ms=max_gap, unverified_share=bad_ms / (end - start), failures=failures,
                 seed=iso(times[0]), last_checkpoint=iso(times[-1]),
                 duration_s=(times[-1] - times[0]) / 1000,
                 seed_to_first_change_ms=edges[1] - edges[0],
                 last_change_to_checkpoint_ms=edges[-1] - edges[-2],
                 seed_levels={s: len(seeds[0][s]) for s in SIDES},
                 served_levels_per_side=sorted({len(r[k + "s"]) for _, r in checkpoints
                                                for k in SIDES.values()}))
    return times, seeds, intervals, issues, proof


def trades(rows):
    legs = defaultdict(list)
    for t, r in rows:
        tid, side, crossed = r["trade_id"], r["side"], r["crossed"]
        require(type(tid) is int and side in SIDES and type(crossed) is bool,
                "Invalid trade identity, side or crossed flag")
        legs[tid].append((t, number(r["price"]), number(r["size"]), side, crossed))
    tape = []
    singles = 0
    for pair in legs.values():
        t, px, size, side, crossed = pair[0]
        if len(pair) == 1:
            singles += 1
        else:
            require(len(pair) == 2 and pair[0][:3] == pair[1][:3] and
                    side != pair[1][3] and crossed != pair[1][4], "Inconsistent trade legs")
        buyer = (side == "B") == crossed
        tape.append((t, "buy" if buyer else "sell", px, size))
    return sorted(tape), dict(distinct_trade_ids=len(tape), single_leg=singles,
                              paired=len(tape) - singles, legs=2 * len(tape) - singles,
                              all_observed_ids_paired=not singles, tape_completeness="unverified")


def prints(tape, p, x, side, limit):
    """Same aggressor, executable prices, open left and closed right."""
    lo = bisect_left(tape, (p + 1,))
    hi = bisect_left(tape, (x + 1,), lo)
    return [(t, qty) for t, direction, price, qty in tape[lo:hi] if direction == side
            and (price <= limit if side == "buy" else price >= limit)]


class Ladder:
    """Sorted prices for walking the current book in either direction."""
    def __init__(self, seed_book):
        self.book = {s: levels.copy() for s, levels in seed_book.items()}
        self.prices = {s: sorted(levels) for s, levels in self.book.items()}

    def update(self, change):
        _, _, s, px, qty, _ = change
        prices = self.prices[s]
        if qty and px not in self.book[s]:
            insort(prices, px)
        elif not qty and px in self.book[s]:
            prices.pop(bisect_left(prices, px))
        apply(self.book, change)

    def valid(self):
        # An empty side cannot be distinguished from incomplete data here.
        bids, asks = self.prices["B"], self.prices["A"]
        return bool(bids and asks and bids[-1] < asks[0])

    def best(self):
        bid, ask = self.prices["B"][-1], self.prices["A"][0]
        require(bid < ask, "Locked or crossed book")
        return bid, ask

    def walk(self, side, target=None, limit=None):
        """Return the last price and cumulative BTC, including the entire marginal level."""
        buy = side == "buy"
        s = "A" if buy else "B"
        prices = self.prices[s] if buy else reversed(self.prices[s])
        total, last = 0, None
        for price in prices:
            if limit is not None and (price > limit if buy else price < limit):
                break
            # BTC size increments are 0.00001. Drop float dust, not real depth changes.
            qty = self.book[s][price][0]
            lots = round(qty * 100_000)
            require(close(qty, lots / 100_000), "Unexpected BTC precision")
            total += lots
            last = price
            if target is not None and total / 100_000 >= target:
                return last, total / 100_000
        return (last if target is None else None), total / 100_000


def timeline(query, times, seeds, intervals, issues):
    """Yield a mutable ladder after all blocks at or before each query time."""
    for i, stamps in groupby(sorted(query), key=lambda t: bisect_right(times, t) - 1):
        require(0 <= i < len(seeds), "Unbracketed query time")
        ladder = Ladder(seeds[i])
        events = intervals[i]
        pos = 0
        for t in stamps:
            while pos < len(events) and events[pos][0] <= t:
                ladder.update(events[pos])
                pos += 1
            yield t, ladder, not issues[i] and ladder.valid()


@dataclass(frozen=True)
class Order:
    poll: int
    side: str
    usd: int
    btc: float
    limit: float
    displayed: float


def quote(book, p, side, usd):
    btc = 2 * usd / sum(book.best())
    limit, displayed = book.walk(side, target=btc)
    if limit is None:
        return None
    return Order(p, side, usd, btc, limit, displayed)


@dataclass(frozen=True)
class Fill:
    order: Order
    arrival: int
    depth: float
    ratio: float
    missing_usd: float
    attributed_usd: float


def execute(order, x, book, tape):
    _, available = book.walk(order.side, limit=order.limit)
    filled = min(order.btc, available)
    missing = order.btc - filled
    volume = 0
    if missing:
        volume = fsum(q for _, q in prints(tape, order.poll, x, order.side, order.limit))
    return Fill(order, x, available, filled / order.btc, missing * order.limit,
                min(volume, missing) * order.limit)


def summarize(fills, decisions, insufficient=0):
    verified = len(fills)
    eligible = decisions - insufficient
    unknown = eligible - verified
    ratios = [f.ratio for f in fills if f.ratio < 1]
    n = len(ratios)
    favorable = sum(f.depth > f.order.displayed for f in fills)
    shortfall = fsum(f.missing_usd for f in fills)
    attributed = fsum(f.attributed_usd for f in fills)
    p95 = quantiles(ratios, n=100, method="inclusive")[94] if n > 1 else next(iter(ratios), None)
    return dict(decisions=decisions, snapshot_insufficient=insufficient,
                verified=verified, unknown=unknown, overstated=n,
                overstated_share=n / verified if verified else None,
                lower=n / eligible if eligible else None,
                upper=(n + unknown) / eligible if eligible else None,
                median_fill_ratio=median(ratios) if n else None, p95_fill_ratio=p95,
                favorable=favorable, favorable_share=favorable / verified if verified else None,
                shortfall_usd=shortfall, trade_cap_usd=attributed,
                trade_cap_share=attributed / shortfall if shortfall else None)


def sample(replay, native, tape, start, end, deltas, sizes, latency):
    instants = range(start, end, STEP)
    arrivals = range(start + latency, end + latency, STEP)
    query = set(instants).union(arrivals, native)
    polls = {}
    results = defaultdict(list)
    matches_all = checked = verified_matches = 0
    sources = Counter()
    insufficient = Counter()
    invalid_samples = 0
    for t, book, valid in timeline(query, *replay):
        invalid_samples += not book.valid()
        references_agree = True
        for source, best in native.get(t, []):
            sources[source] += 1
            same = book.valid() and best == book.best()
            matches_all += same
            checked += valid
            verified_matches += valid and same
            references_agree = references_agree and same
        valid = valid and references_agree
        if t in instants and valid:
            polls[t] = {(usd, side): quote(book, t, side, usd)
                        for side in ("buy", "sell") for usd in sizes}
        if t in arrivals:
            tau = t - latency
            for delta in deltas:
                p = tau - tau % (1000 * delta) if delta else tau
                for (usd, side), order in polls.get(p, {}).items():
                    key = delta, usd, side
                    if order is None:
                        insufficient[key] += 1
                    elif valid:
                        results[key].append(execute(order, t, book, tape))
    count = sum(sources.values())
    cross = dict(snapshots=count, sources=dict(sources), matched=matches_all,
                 match_share=matches_all / count if count else None,
                 verified_snapshots=checked, verified_matched=verified_matches,
                 verified_match_share=verified_matches / checked if checked else None)
    table, pooled, all_fills = [], [], []
    for d in deltas:
        for usd in sizes:
            both = []
            thin = 0
            for side in ("buy", "sell"):
                fills = results[d, usd, side]
                both.extend(fills)
                thin += insufficient[d, usd, side]
                table.append(dict(delta_s=d, size_usd=usd, side=side,
                                  **summarize(fills, len(instants), insufficient[d, usd, side])))
            pooled.append(dict(delta_s=d, size_usd=usd,
                               **summarize(both, 2 * len(instants), thin)))
            all_fills.extend(both)
    total = summarize(all_fills, len(table) * len(instants), sum(insufficient.values()))
    total["invalid_sample_times"] = invalid_samples
    return table, pooled, total, cross, results


def episode(results, replay, tape, end, latency):
    times, _, intervals, issues = replay
    # Require an observed path for the entire plot, not just its endpoints.
    eligible = []
    for side in ("buy", "sell"):
        for f in results[5, 500_000, side]:
            p = f.order.poll
            last = max(p + 5000, f.arrival)
            if f.missing_usd and last <= end and not any(
                    issues[bisect_right(times, p) - 1:bisect_right(times, last)]):
                eligible.append(f)
    eligible.sort(key=lambda f: (-f.missing_usd, f.arrival, f.order.side))
    for f in eligible:
        order = f.order
        p, x = order.poll, f.arrival
        last = max(p + 5000, x)
        query = {p, last, x}
        query.update(t for t in times if p < t <= last)
        for events in intervals[bisect_right(times, p) - 1:bisect_right(times, last)]:
            query.update(r[0] for r in events if p < r[0] <= last)
        depths = {}
        for t, book, valid in timeline(query, *replay):
            if not valid:
                break
            depths[t] = book.walk(order.side, limit=order.limit)[1]
        else:  # The entire path passed, including changes after arrival.
            break
    else:
        return None, None
    require(depths[p] == order.displayed and depths[x] == f.depth, "Episode disagrees with fill")
    hits = prints(tape, p, last, order.side, order.limit)
    stop = min(x + 500, last)
    visible = [t for t, _ in hits if t <= stop]
    buckets = [0] * ((stop - p + STEP - 1) // STEP)
    for t in visible:
        buckets[(t - p - 1) // STEP] += 1  # (left, right]
    info = dict(rule="Largest shortfall at the limit among $500k orders polled every 5 s. "
                     "Require an unflagged path from poll through both 5 s and arrival by "
                     "study end. Ties: earliest decision, then buy.",
                candidates=len(eligible), poll=iso(p), decision=iso(x - latency), arrival=iso(x),
                side=order.side, size_usd=order.usd, delta_s=5, limit_usd=order.limit,
                requested_btc=order.btc, displayed_btc=order.displayed, arrival_btc=f.depth,
                shortfall_usd=f.missing_usd, fill_ratio=f.ratio, trade_cap_usd=f.attributed_usd,
                qualifying_trades_to_arrival=sum(t <= x for t, _ in hits),
                path_end=iso(last), chart_end=iso(stop), qualifying_trades_in_path=len(hits),
                qualifying_trades_in_chart=len(visible), qualifying_times_in_chart=len(set(visible)),
                trade_bucket_ms=STEP, trades_per_bucket=buckets)
    return info, depths


def study(start, hours, deltas, sizes, latency, budget=2500, client=None):
    start = ms(start)
    require(type(hours) is int and hours > 0 and type(latency) is int and latency >= 0,
            "Use positive whole hours and nonnegative integer latency in ms")
    require(len(sizes) <= 3, "Use up to three sizes for the chart")
    require(5 in deltas and 500_000 in sizes and 0 not in deltas and
            all(type(d) is int and d > 0 and start % (1000 * d) == 0 for d in deltas) and
            all(type(u) is int and u > 0 for u in sizes) and
            len(deltas) == len(set(deltas)) and len(sizes) == len(set(sizes)),
            "Use unique sizes and aligned cadences, including 5 s and $500k for the episode")
    end = start + hours * 3600_000
    last = max(end, end - STEP + latency)
    stop = last + 120_000
    require(stop <= oxa.window(1)[1], "Allow two minutes after the last arrival before today UTC")
    with History(client or oxa.Client(), budget) as h:
        return _study(h, start, end, hours, last, stop, deltas, sizes, latency)


def _study(h, start, end, hours, last, stop, deltas, sizes, latency):
    cps = list(h.rows("checkpoints", start - 120_000, stop))
    times = [t for t, _ in cps]
    first, after = bisect_right(times, start) - 1, bisect_right(times, last)
    require(first >= 0 and after < len(times), "Missing bracketing checkpoints")
    native = defaultdict(list)
    for t, row in h.rows("native", start, end):
        best = (number(row["bids"][0]["px"]), number(row["asks"][0]["px"]))
        native[t].append((row["source"], best))
    tape, trade_stats = trades(h.rows("trades", start + 1, last + 1))
    trade_stats.update(trade_window_start_exclusive=iso(start), trade_window_end_inclusive=iso(last))
    require(native and tape, "Missing native snapshots or trades")
    *replay, proof = verify(h, cps[first:after + 1], start, end)
    cadences = [0, *deltas]
    table, pooled, total, cross, results = sample(replay, native, tape, start, end,
                                                cadences, sizes, latency)
    event, trace = episode(results, replay, tape, end, latency)
    params = dict(symbol="BTC", start=iso(start), end=iso(end), hours=hours,
                  delta_s=cadences, sizes_usd=sizes, latency_ms=latency, step_ms=STEP,
                  gap_threshold_ms=GAP_MS, credit_target=h.budget, checkpoint_margin_minutes=2)
    shifts = [abs(r[b] - r["overstated_share"]) * 100 for r in pooled
              if r["verified"] for b in ("lower", "upper")]
    total["max_pooled_bound_shift_pp"] = max(shifts, default=None)
    return dict(parameters=params, verification=proof, trades=trade_stats, native=cross,
                by_side=table, pooled=pooled, overall=total, episode=event, usage=h.receipt()), trace


def publish(summary, trace, directory="data"):
    """Publish one complete run; current.json always names the last success."""
    from charts import draw
    dest = Path(directory)
    runs = dest / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    current = dest / "current.json"
    previous = dest / "summary.json"  # Earlier notebooks used a flat directory.
    if current.exists():
        previous = runs / json.loads(current.read_text())["run_id"] / "summary.json"
    usage = summary["usage"]
    for key in ("empty_cache", "rerun", "run_id"):
        summary.pop(key, None)
    if usage["cache_hits"] == 0:
        summary["empty_cache"] = usage
    elif previous.exists():
        old = json.loads(previous.read_text(encoding="utf-8"))
        cold = old.get("empty_cache")
        # Preserve the original fetch receipt, not a simulated cold run.
        if (cold and all(summary["parameters"].get(k) == v for k, v in old["parameters"].items()) and
                all(cold[k] == usage[k] for k in ("pages_by_route", "credits_by_route_if_cache_empty"))
                and all(old["overall"][k] == summary["overall"][k] for k in
                        ("decisions", "verified", "overstated", "shortfall_usd", "trade_cap_usd"))):
            summary["empty_cache"] = cold
    if not usage["live_requests"]:
        summary["rerun"] = usage
    with tempfile.TemporaryDirectory(dir=dest, prefix="run-") as tmp:
        stage = Path(tmp)
        output = stage / "output"
        output.mkdir()
        draw(summary, trace, output)
        summary["run_id"] = stage.name
        (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n",
                                              encoding="utf-8")
        target = runs / stage.name
        output.rename(target)
        manifest = stage / "current.json"
        manifest.write_text(json.dumps({"run_id": stage.name}) + "\n", encoding="utf-8")
        manifest.replace(current)
    return target
