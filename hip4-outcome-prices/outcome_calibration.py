"""Compare historical HIP-4 probabilities with per-side settlement payouts.

    python outcome_calibration.py                    # Last 29 full UTC days, <= 2,500 credits
    python outcome_calibration.py --days 7
    python outcome_calibration.py --days 2
    python outcome_calibration.py --credits 500     # Smaller request budget

Set OXARCHIVE_API_KEY first. Raw responses stay in data/cache/.
"""
import argparse
from bisect import bisect_right
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from time import monotonic, sleep

import numpy as np
from requests.adapters import HTTPAdapter

import oxa

HIP4 = "/v1/hyperliquid/hip4"
HOUR = timedelta(hours=1)
HORIZONS = (24, 6, 1)
OUTPUT = Path("output")


class PacedRequests(HTTPAdapter):
    def __init__(self, client, budget):
        super().__init__()
        self.client, self.budget = client, budget
        self.last_send = 0.0
        self.stage = "settlement discovery"

    def send(self, request, **kwargs):
        if self.client.credits >= self.budget:
            raise SystemExit(f"--credits {self.budget} reached during {self.stage}; stopped before writing "
                             "a summary or charts.")
        sleep(max(0.0, 0.08 - (monotonic() - self.last_send)))
        self.last_send = monotonic()
        return super().send(request, **kwargs)


class Discovery:
    def __init__(self, client):
        self.client = client
        self.page_count = 0

    def rows(self, route, **params):
        cursors = set()
        while True:
            page = self.client.get(f"{HIP4}/{route}", {"limit": 1000, **params}, kind="flat")
            self.page_count += 1  # Logical pages, so a cache hit never changes the planned cohort.
            rows, meta = page["data"], page["meta"]
            if meta.get("count", len(rows)) != len(rows):
                raise ValueError(f"Page count mismatch on {route}.")
            yield from rows
            cursor = meta.get("next_cursor")
            if not cursor:
                if meta.get("has_more") is True:
                    raise ValueError(f"Missing next cursor on {route}.")
                return
            if cursor in cursors or not rows or meta.get("has_more") is False:
                raise ValueError(f"Inconsistent pagination on {route}.")
            params["cursor"] = cursor
            cursors.add(cursor)


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Expected a timezone-aware API timestamp.")
    return parsed.astimezone(timezone.utc)


def discovery(client, start, end):
    pages = Discovery(client)
    registry = {}
    for row in pages.rows("outcomes", is_settled="true"):
        ident = row["outcome_id"]
        if ident in registry or row["is_settled"] is not True:
            raise ValueError("Unexpected duplicate or nonsettled outcome on the filtered list.")
        registry[ident] = (row.get("class") or "unclassified", row.get("source_seen_at"))

    dated = defaultdict(dict)
    with_date = set()
    instruments = 0
    for row in pages.rows("instruments"):
        instruments += 1
        ident, side = row["outcome_id"], row["side"]
        if ident not in registry or row["is_settled"] is not True or not row.get("settlement_at"):
            continue
        with_date.add(ident)
        at = timestamp(row["settlement_at"])
        if not utc(start) <= at < utc(end):
            continue
        if side not in (0, 1) or row["coin"] != f"#{10 * ident + side}" or side in dated[ident]:
            raise ValueError(f"Unexpected or duplicate outcome instrument for outcome {ident}.")
        dated[ident][side] = (at, row.get("settlement_value"))

    eligible, days, skipped = {}, Counter(), Counter()
    for ident, pair in dated.items():
        dates = {at for at, _ in pair.values()}
        # Count known settlements once per outcome, even when only one side has metadata.
        days[min(dates).date().isoformat()] += 1
        if len(pair) != 2:
            skipped["one_dated_side"] += 1
        elif len(dates) != 1:
            skipped["different_side_timestamps"] += 1
        elif {v for _, v in pair.values()} != {0, 1}:
            skipped["not_complementary_binary_payouts"] += 1
        else:
            eligible[ident] = (pair[0][0], (int(pair[0][1]), int(pair[1][1])), registry[ident][0])

    recent_undated = sum(
        ident not in with_date and seen and utc(start) <= timestamp(seen) < utc(end)
        for ident, (_, seen) in registry.items() if seen
    )
    counts = {
        "settled_registry_outcomes_all_time": len(registry), "instrument_sides_all_time": instruments,
        "dated_settled_outcomes_in_window": len(dated),
        "settled_flag_with_no_payout_timestamp_and_last_seen_in_window": recent_undated,
        "excluded_dated_outcomes": dict(skipped), "eligible_binary_outcomes": len(eligible),
        "eligible_by_outcome_class": dict(Counter(r[2] for r in eligible.values())),
        "discovery_pages": pages.page_count,
    }
    return eligible, days, counts


def candles(client, ident, side, start, at):
    coin = 10 * ident + side
    bins = client.pages(f"{HIP4}/candles/{coin}",
                        {"start": start, "end": int(at.timestamp() * 1000),
                         "interval": "1h", "limit": 10000}, kind="candles")
    values, seen, traded_before = {}, set(), False
    for row in bins:
        began = timestamp(row["timestamp"])
        if began.minute or began.second or began.microsecond:
            raise SystemExit(f"Coin {coin} candle starts at {began:%Y-%m-%d %H:%M:%S} UTC, off the UTC hourly "
                             "grid; stopping rather than misplacing its close.")
        trades = row.get("trade_count")
        if isinstance(trades, float) and trades.is_integer():
            trades = int(trades)
        if isinstance(trades, bool) or not isinstance(trades, int) or trades < 0:
            raise SystemExit(f"Coin {coin} candle at {began:%Y-%m-%d %H:%M} UTC has trade_count {trades!r:.20}; "
                             "expected a non-negative integer.")
        if not utc(start) <= began < at or trades == 0:
            continue
        traded_before = True  # a traded bucket starting before settlement
        closed = began + HOUR
        p = float(row["close"])
        if not 0 <= p <= 1 or closed in seen:
            raise ValueError(f"Invalid or duplicate probability candle for coin {coin}.")
        seen.add(closed)
        if closed <= at:  # only a candle fully closed by settlement gives a usable price
            values[closed] = p
    times = sorted(values)
    return times, [values[t] for t in times], bool(values), traded_before


def sample_at(times, prices, cutoff):
    # A close cannot be used before its full candle has ended.
    last = bisect_right(times, cutoff) - 1
    if last < 0:
        return None
    return prices[last], (cutoff - times[last]) / HOUR


def calibrate(rows):
    groups = [[] for _ in range(10)]
    for p, y, _ in rows:
        groups[min(9, int(10 * p))].append((p, y))
    bins = []
    for i, group in enumerate(groups):
        bins.append({"p_min": i / 10, "p_max": (i + 1) / 10, "count": len(group),
                     "mean_implied_probability": float(np.mean([p for p, _ in group])) if group else None,
                     "realized_frequency": float(np.mean([y for _, y in group])) if group else None})
    ages = [age for _, _, age in rows]
    return {
        "count": len(rows),
        "brier_score": float(np.mean([(p - y) ** 2 for p, y, _ in rows])) if rows else None,
        "median_hours_since_candle_end": float(np.median(ages)) if rows else None,
        "p90_hours_since_candle_end": float(np.quantile(ages, 0.90)) if rows else None,
        "buckets": bins,
    }


def render(calibration, paths, days, window, start, end, bounded):
    plt = oxa.style()
    from matplotlib.ticker import PercentFormatter

    def save(fig, name, note):
        oxa.source_note(fig, f"{window[0]} to {window[1]}. Source: 0xArchive REST API.\n{note}")
        fig.tight_layout()
        fig.savefig(OUTPUT / name)
        plt.close(fig)

    fig, axes = plt.subplots(1, 3, figsize=(10.6, 4.55), sharex=True, sharey=True)
    fig.suptitle("How HIP-4 probabilities compared with settlement", ha="left", x=0.07,
                 fontsize=15, fontweight="bold")
    max_count = max(1, max(b["count"] for d in calibration.values() for b in d["buckets"]))
    for ax, h in zip(axes, HORIZONS):
        result = calibration[f"{h}h"]
        brier = f"{result['brier_score']:.3f}" if result["count"] else "n/a"
        unit = "hour" if h == 1 else "hours"
        ax.set_title(f"Last close by {h} {unit} before\n{result['count']:,} sides · Brier {brier}", fontsize=11)
        bins = [b for b in result["buckets"] if b["count"]]
        ax.plot([0, 1], [0, 1], color=oxa.MUTED, linestyle="--", linewidth=1)
        if bins:
            ax.scatter([b["mean_implied_probability"] for b in bins],
                       [b["realized_frequency"] for b in bins],
                       s=[350 * b["count"] / max_count for b in bins], color=oxa.GREEN, alpha=0.75)
        else:
            ax.text(0.5, 0.65, "No eligible prices", ha="center", color=oxa.MUTED, fontsize=10)
        ax.set(xlim=(-0.06, 1.06), ylim=(-0.06, 1.06), xticks=[0, .5, 1], yticks=[0, .5, 1],
               aspect="equal", xlabel="Mean implied probability")
        ax.xaxis.set_major_formatter(PercentFormatter(xmax=1))
        ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
    axes[0].set_ylabel("Share that paid 1")
    scope = "Budget-bounded sample." if bounded else "All eligible outcomes queried."
    save(fig, "calibration.png", f"{scope} Price is the last fully closed traded hourly candle by each cutoff.\n"
                                 "Circle area is proportional to count across panels; dashed line is perfect calibration.")

    fig, ax = plt.subplots(figsize=(10, 4.6))
    chosen, represented = [], set()
    for target in (1, 0):
        group = sorted(paths[target], key=lambda r: (-len(r[1]), r[0]))
        for ident, data in group:
            if ident not in represented:
                chosen.append((target, data))
                represented.add(ident)
            if sum(y == target for y, _ in chosen) == 4:
                break
    for target, color in ((1, oxa.GREEN), (0, oxa.RED)):
        group = [data for y, data in chosen if y == target]
        for i, data in enumerate(group):
            x, y = zip(*data)
            ax.plot(x, y, color=color, alpha=0.68, linewidth=1.3, marker=".", markersize=3.5,
                    linestyle="-" if target == 1 else "--", label=f"Paid {target}" if i == 0 else None)
    if chosen:
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=2)
    ax.axvline(0, color=oxa.MUTED, linewidth=1, linestyle="--")
    ax.set_title(f"{len(chosen)} HIP-4 price paths into settlement")
    ax.set(xlim=(-24.15, 0.35), ylim=(-0.035, 1.035), xlabel="Hours relative to settlement",
           ylabel="Traded probability", xticks=[-24, -18, -12, -6, 0], yticks=[0, .25, .5, .75, 1])
    ax.yaxis.set_major_formatter(PercentFormatter(xmax=1))
    paid = Counter(y for y, _ in chosen)
    save(fig, "paths_to_settlement.png", f"{paid[1]} sides paying 1 and {paid[0]} paying 0, distinct outcomes, favoring the most observed closes in the last 24 hours.\n"
                                         "Points are observed hourly closes; connecting lines are not observations. No payout is appended.")

    fig, ax = plt.subplots(figsize=(10, 4.4))
    grid = [utc(start) + timedelta(days=i) for i in range((utc(end) - utc(start)).days)]
    ax.bar(grid, [days[t.date().isoformat()] for t in grid], width=0.86, align="edge", color=oxa.GREEN)
    ax.set_title("HIP-4 outcomes with a settlement timestamp, by day")
    ax.set_xlabel("Settlement date (UTC)")
    ax.set_ylabel("Outcomes")
    ax.set_xlim(utc(start), utc(end))
    oxa.date_axis(ax)
    oxa.thousands(ax)
    save(fig, "settlements_by_day.png", "Each outcome counted once, including outcomes outside the candle sample; undated settled flags omitted.")
    return len(chosen)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=29, choices=range(1, 31), metavar="1..30")
    parser.add_argument("--end", help="UTC end date YYYY-MM-DD (default: today at 00:00 UTC)")
    parser.add_argument("--credits", type=int, default=2500, metavar="1..2500")
    args = parser.parse_args()
    if not 1 <= args.credits <= 2500:
        parser.error("--credits must be in 1..2500")
    start, end = oxa.window(args.days, args.end)
    window = [oxa.iso(start), oxa.iso(end)]
    client = oxa.Client(cache_dir=f"data/cache/{end}")
    paced = PacedRequests(client, args.credits)
    client.session.mount("https://", paced)
    eligible, days, counts = discovery(client, start, end)
    paced.stage = "candle sampling"
    # With one request per side and <=720 buckets per side, a complete market costs two credits.
    capacity = max(0, (args.credits - counts["discovery_pages"]) // 2)
    if eligible and capacity < 1:
        raise SystemExit(f"Increase --credits: discovery took {counts['discovery_pages']:,} estimated credits and "
                         "one outcome needs two more; stopped before writing a summary or charts.")
    order = sorted(eligible, key=lambda ident: sha256(f"hip4-calibration:{ident}".encode()).digest())
    chosen = order[:capacity]
    bounded = len(chosen) < len(order)
    print(f"{len(eligible):,} eligible outcomes; fetching both sides of {len(chosen):,}", flush=True)

    observations = {h: [] for h in HORIZONS}
    matched = {h: [] for h in HORIZONS}
    paths = {0: [], 1: []}
    analyzed_classes = Counter()
    traded_outcomes = traded_sides = started_sides = 0
    for ident in chosen:
        at, payouts, category = eligible[ident]
        traded_here = False
        for side in (0, 1):
            times, prices, traded, started = candles(client, ident, side, start, at)
            traded_sides += traded
            started_sides += started
            traded_here |= traded
            y = payouts[side]
            samples = {h: sample_at(times, prices, at - h * HOUR) for h in HORIZONS}
            for h, obs in samples.items():
                if obs is None:
                    continue
                p, age = obs
                observations[h].append((p, y, age))
                if all(obs is not None for obs in samples.values()):
                    matched[h].append((p - y) ** 2)
            points = [((t - at) / HOUR, p) for t, p in zip(times, prices) if at - 24 * HOUR <= t <= at]
            if len(points) >= 4:
                paths[y].append((ident, points))
        traded_outcomes += traded_here
        if traded_here:
            analyzed_classes[category] += 1

    results = {f"{h}h": calibrate(rows) for h, rows in observations.items()}
    by_day = {(utc(start) + timedelta(days=i)).date().isoformat(): 0 for i in range(args.days)}
    by_day.update(days)
    OUTPUT.mkdir(exist_ok=True)
    examples = render(results, paths, by_day, window, start, end, bounded)
    summary = {
        "window": window, **counts, "request_budget_credits": args.credits,
        "estimated_credits_for_full_eligible_window": counts["discovery_pages"] + 2 * len(order),
        "sample_limited_by_credit_budget": bounded, "outcomes_queried": len(chosen),
        "outcomes_with_closed_traded_candle": traded_outcomes, "sides_with_closed_traded_candle": traded_sides,
        "sides_with_traded_bucket_starting_before_settlement": started_sides,
        "traded_rule": "a side counts as traded only if an hourly candle with trade_count > 0 starting in the window "
                       "had fully closed by settlement",
        "traded_sample_by_outcome_class": dict(analyzed_classes), "path_example_count": examples,
        "settlements_by_day_utc": by_day, "calibration_by_horizon": results,
        "matched_horizon_sides": len(matched[24]),
        "matched_horizon_brier": {f"{h}h": float(np.mean(err)) if err else None for h, err in matched.items()},
        "usage": client.receipt(),
    }
    (OUTPUT / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(f"{traded_outcomes:,} sampled outcomes had a traded hourly candle fully closed by settlement")
    print(client.receipt())


if __name__ == "__main__":
    main()
