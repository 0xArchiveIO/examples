"""Compare hourly funding settled on Hyperliquid and Lighter perps.

    python funding_arbitrage.py                       # top 15, 29 full UTC days
    python funding_arbitrage.py --top 5 --days 7
    python funding_arbitrage.py --coins BTC ETH --days 14
    python funding_arbitrage.py --lighter-fee-bps 2.8 # fee sensitivity example

Markets are ranked on 0xArchive candles; settled rates come from each venue's public API.
Set OXARCHIVE_API_KEY first. Raw responses go only to data/cache/.
"""
import argparse
import json
import time
from datetime import date
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd

import oxa
from settlements import Settlements

VENUES = ("hyperliquid", "lighter")
HOURS_PER_YEAR = 24 * 365
CLOSE_RATIO_MAX = 1.10
SIGN_DECIMALS = 12
OUTPUT = Path("output")


def client_with_pacing():
    client = oxa.Client()
    get = client.session.get

    def paced_get(*args, **kwargs):
        time.sleep(0.08)  # Applies to network requests and retries, not cache hits.
        return get(*args, **kwargs)

    client.session.get = paced_get
    return client


def history(client, venue, dataset, coin, start, end, interval, kind, limit):
    path = f"/v1/{venue}/{dataset}/{quote(coin, safe='')}"
    return list(client.pages(path, {
        "start": start, "end": end - 1, "interval": interval, "limit": limit,
    }, kind=kind))


def timestamp(ms):
    return pd.Timestamp(ms, unit="ms", tz="UTC")


def active_symbols(client, venue, end):
    """Current instrument list, saved per window end so a later window never reuses an old list."""
    name, contract = ("name", "instrument_type") if venue == "hyperliquid" else ("symbol", "market_type")
    cache, client.cache_dir = client.cache_dir, str(Path(client.cache_dir) / f"instruments-{timestamp(end):%Y-%m-%d}")
    Path(client.cache_dir).mkdir(exist_ok=True)
    rows = client.get(f"/v1/{venue}/instruments", kind="flat")["data"]
    client.cache_dir = cache
    return {row[name] for row in rows if row[contract] == "perp" and row["is_active"]}


def daily_candle(client, venue, coin, end):
    """(quote_volume, close) for the final UTC day of the window, or (None, reason)."""
    start = end - oxa.DAY_MS
    rows = history(client, venue, "candles", coin, start, end, "1d", "candles", 10)
    day = [row for row in rows if pd.Timestamp(row["timestamp"]) == timestamp(start)]
    if not day:
        return None, "missing_candle"
    if len(day) > 1:
        raise ValueError(f"Duplicate daily candle for {venue} {coin}")
    volume, close = [pd.to_numeric(day[0].get(field), errors="coerce") for field in ("quote_volume", "close")]
    if not np.isfinite(close) or close <= 0:
        return None, "invalid_close"
    if not np.isfinite(volume) or volume <= 0:
        return None, "invalid_volume"
    return (float(volume), float(close)), None


def select_markets(client, coins, top, end):
    hl, lighter = [active_symbols(client, venue, end) for venue in VENUES]
    common = hl & lighter  # Exact case-sensitive symbols; no multiplier/alias guessing.
    if coins and (unknown := set(coins) - common):
        raise SystemExit(f"Not exact active perp matches on both venues: {', '.join(sorted(unknown))}")
    universe = {
        "active_perps": {"hyperliquid": len(hl), "lighter": len(lighter)},
        "exact_matches": len(common),
        "exact_matched_symbols": sorted(common),
        "unmatched_hyperliquid": sorted(hl - common), "unmatched_lighter": sorted(lighter - hl),
        "excluded_missing_candle": [], "excluded_invalid_volume": [], "excluded_invalid_close": [],
        "excluded_close_mismatch": [],
        "close_screen": f"larger daily close / smaller daily close must be at most {CLOSE_RATIO_MAX:.2f}",
    }
    volumes, reasons = {}, {}
    for coin in dict.fromkeys(coins) if coins else sorted(common):
        checks = {venue: daily_candle(client, venue, coin, end) for venue in VENUES}
        failed = [(venue, why) for venue, (_, why) in checks.items() if why]
        if failed:
            for venue, why in failed:
                universe[f"excluded_{why}"].append(f"{coin} ({venue})")
            reasons[coin] = ", ".join(f"{why} on {venue}" for venue, why in failed)
            continue
        (hv, hc), (lv, lc) = checks["hyperliquid"][0], checks["lighter"][0]
        if max(hc, lc) / min(hc, lc) > CLOSE_RATIO_MAX:
            # Reject apparent multiplier or identity mismatches; similar closes do not prove identity.
            universe["excluded_close_mismatch"].append(coin)
            reasons[coin] = f"daily closes differ by more than {CLOSE_RATIO_MAX:.2f}x"
        else:
            volumes[coin] = {"hyperliquid": hv, "lighter": lv, "combined": hv + lv}
    if coins and reasons:
        raise SystemExit("Cannot analyze: " + "; ".join(f"{c}: {r}" for c, r in reasons.items()))
    universe["passed_screens"] = len(volumes)
    ranked = list(volumes) if coins else sorted(volumes, key=lambda s: (-volumes[s]["combined"], s))[:top]
    return {coin: volumes[coin] for coin in ranked}, universe


def spread_sign(diff):
    # One sign rule everywhere: a spread that rounds to zero at 12 decimals is a tie.
    return np.sign(diff.round(SIGN_DECIMALS))


def run_lengths(diff):
    # A missing or tied spread breaks an observed run. Never bridge gaps.
    sign = spread_sign(diff).fillna(0)
    run = sign.ne(sign.shift()).cumsum()
    return sign[sign.ne(0)].groupby(run).size().tolist()


def model_carry(diff, fee_bps):
    """Constant equal notional on two legs, normalized by one leg's notional.

    Both models start after the first nonzero spread and keep their last direction through ties.
    Amounts use the unrounded spread. Annualized values divide by every elapsed hour in the window.
    Markets with any unpaired hour are not modeled.
    """
    sign = spread_sign(diff)
    signal = sign.mask(sign.eq(0))
    lagged = signal.shift(1).ffill()
    eligible = diff.notna() & lagged.notna()
    lengths = run_lengths(diff)
    matched = diff.dropna()
    elapsed = len(diff)
    result = {
        "elapsed_hours": elapsed, "paired_hours": len(matched), "unpaired_hours": elapsed - len(matched),
        "eligible_hours": int(eligible.sum()), "scored_hours": int(eligible.sum()),
        "hyperliquid_rate_higher_hours": int(sign.gt(0).sum()), "lighter_rate_higher_hours": int(sign.lt(0).sum()),
        "tied_hours": int(sign.eq(0).sum()),
        "median_nonzero_sign_run_hours": float(np.median(lengths)) if lengths else None,
        "max_nonzero_sign_run_hours": max(lengths, default=None),
    }

    def annualized(bps):
        return bps / 100 * HOURS_PER_YEAR / elapsed

    def strategy(observed_diff, direction):
        changes = int(direction.ne(direction.shift()).sum()) - 1
        hurdle = 2 * fee_bps * (1 + changes)
        gross = float((observed_diff * direction).sum() * 10_000)
        return {
            "direction_changes": changes, "gross_carry_bps": gross, "fee_hurdle_bps": hurdle,
            "net_carry_bps": gross - hurdle, "gross_annualized_pct": annualized(gross),
            "net_annualized_pct": annualized(gross - hurdle),
        }

    measured = diff[eligible]
    if measured.empty or result["unpaired_hours"]:
        why = "unpaired hours in the window" if result["unpaired_hours"] else "no scored hours"
        return {**result, "scored_hours": 0, "models_skipped": why, "hold": None, "lagged_switch": None,
                "same_hour_upper_bound": None}, lengths
    hold = pd.Series(lagged[eligible].iloc[0], index=measured.index)
    bound = float(measured.abs().sum() * 10_000)  # same-hour hindsight, before fees
    return {
        **result, "hold": strategy(measured, hold), "lagged_switch": strategy(measured, lagged[eligible]),
        "same_hour_upper_bound": {"gross_carry_bps": bound, "gross_annualized_pct": annualized(bound)},
    }, lengths


def charts(focus, rates, carry, runs, start, end, days):
    plt = oxa.style()
    from matplotlib.dates import AutoDateLocator, DateFormatter
    from matplotlib.ticker import MaxNLocator, StrMethodFormatter

    last_day = end - pd.Timedelta(days=1)
    source = f"{start:%b} {start.day} through {last_day:%b} {last_day.day}, {last_day.year} (UTC) · Rates: venue APIs. Market selection: 0xArchive."

    def save(fig, name, detail, top=0.98):
        fig.tight_layout(rect=(0, 0, 1, top))
        oxa.source_note(fig, source + " " + detail)
        fig.savefig(OUTPUT / name)
        plt.close(fig)

    annual = rates * HOURS_PER_YEAR * 100
    diff = annual.hyperliquid - annual.lighter
    fig, (ax, bottom) = plt.subplots(2, 1, figsize=(10, 6.2), sharex=True)
    ax.plot(annual.index, annual.hyperliquid, color=oxa.GREEN, linewidth=0.9, label="Hyperliquid")
    ax.plot(annual.index, annual.lighter, color=oxa.AMBER, linewidth=0.9, label="Lighter")
    ax.axhline(0, color=oxa.MUTED, linewidth=0.65)
    ax.set_title(f"{focus} funding on Hyperliquid and Lighter · {days} days", pad=34)
    ax.set_ylabel("Funding\n(% annualized)")
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.01), borderaxespad=0, ncol=2, fontsize=10)
    x = diff.index
    bottom.axhline(0, color=oxa.MUTED, linewidth=0.65)
    bottom.fill_between(x, diff, 0, where=diff > 0, interpolate=True, color=oxa.GREEN, alpha=0.8)
    bottom.fill_between(x, diff, 0, where=diff < 0, interpolate=True, color=oxa.AMBER, alpha=0.8)
    bottom.set_ylabel("HL minus Lighter\n(annualized pp)")
    for pane in (ax, bottom):
        oxa.thousands(pane)
    oxa.date_axis(bottom)
    if days < 8:
        bottom.xaxis.set_major_locator(AutoDateLocator(minticks=3, maxticks=6))
        bottom.xaxis.set_major_formatter(DateFormatter("%b %d" if days > 2 else "%b %d %H:%M"))
    bottom.set_xlim(start, end)
    save(fig, "venue_funding_spread.png", "Green: Hyperliquid rate higher. Amber: Lighter rate higher.")

    pairs = [coin for coin, stats in carry.items() if stats["hold"] is not None]
    pairs.sort(key=lambda coin: carry[coin]["hold"]["gross_annualized_pct"])
    fig, axes = plt.subplots(1, 2, figsize=(10, max(4.5, 2.4 + 0.27 * len(pairs))), sharey=True)
    fig.suptitle(f"Modeled funding spread carry · {days} days", x=0.07, y=0.99,
                 ha="left", weight="bold")
    y = np.arange(len(pairs))
    for ax, metric, title in zip(axes, ("gross", "net"), ("Before fees", "After assumed turnover fees")):
        for key, delta, color, label in [("hold", 0.18, oxa.GREEN, "Hold first direction"),
                                          ("lagged_switch", -0.18, oxa.AMBER, "Switch on prior hour")]:
            values = [carry[p][key][f"{metric}_annualized_pct"] for p in pairs]
            ax.barh(y + delta, values, color=color, height=0.32, label=label)
        ax.set_title(title, fontsize=12)
        ax.axvline(0, color=oxa.MUTED, linewidth=0.75)
        ax.grid(False, axis="y")
        ax.grid(True, axis="x", color=oxa.GRID)
        ax.set_axisbelow(True)
        ax.set_xlabel("Annualized, % of one leg")
        ax.set_yticks(y, pairs)
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.1f}" if max(abs(v) for v in values) < 5 else "{x:,.0f}"))
    handles, labels = axes[1].get_legend_handles_labels()
    fig.legend(handles, labels, ncol=2, loc="upper right", bbox_to_anchor=(0.98, 1.0), fontsize=9)
    save(fig, "carry_gross_vs_net.png",
         "Settled rates times a fixed notional, not account payments. Panels use different scales.\n"
         "Fees on entry, exit and direction changes only. Order book cost and price moves are not included.",
         top=0.94)

    if runs:
        bins = [1, 2, 3, 6, 12, 24, 48, 96, np.inf]
        labels = ["1", "2", "3 to 5", "6 to 11", "12 to 23", "24 to 47", "48 to 95", "96+"]
        counts, _ = np.histogram(runs, bins=bins)
        fig, ax = plt.subplots(figsize=(10, 4))
        bars = ax.bar(labels, counts, color=oxa.GREEN, width=0.75)
        ax.bar_label(bars, labels=[f"{n:,}" for n in counts], padding=3, color=oxa.INK, fontsize=9)
        ax.margins(y=0.13)
        ax.set_title(f"How long one venue's funding rate stayed higher · {len(carry)} markets, {days} days")
        ax.set_xlabel("Consecutive hours with the same nonzero spread sign")
        ax.set_ylabel("Runs across markets")
        ax.set_axisbelow(True)
        oxa.thousands(ax)
        save(fig, "spread_persistence.png", "Ties and missing paired observations break a run.")


def parse_args(ap=None):
    ap = ap if ap is not None else argparse.ArgumentParser(description=(__doc__ or "").partition("\n")[0])
    ap.add_argument("--coins", nargs="+", help="Space-separated exact active symbols on both venues")
    ap.add_argument("--top", type=int, default=15, help="Markets by combined final-day quote volume")
    ap.add_argument("--days", type=int, default=29)
    ap.add_argument("--end", help="Exclusive UTC end date, YYYY-MM-DD (default: today)")
    ap.add_argument("--hl-fee-bps", type=float, default=4.5,
                    help="Assumed Hyperliquid fee per fill in bps (a model input, not a live quote)")
    ap.add_argument("--lighter-fee-bps", type=float, default=0.0,
                    help="Assumed Lighter fee per fill in bps (a model input, not a live quote)")
    args = ap.parse_args()
    if (not args.coins and args.top < 1) or not 1 <= args.days <= 30:
        ap.error("--top must be positive and --days must be between 1 and 30")
    if args.end:
        try:
            valid = date.fromisoformat(args.end).isoformat() == args.end
        except ValueError:
            valid = False
        if not valid:
            ap.error("--end must be YYYY-MM-DD")
    fees = (args.hl_fee_bps, args.lighter_fee_bps)
    if not np.isfinite(fees).all() or min(fees) < 0:
        ap.error("Fees in basis points must be finite and nonnegative")
    return args


def main():
    args = parse_args()
    started = time.monotonic()
    start, end = oxa.window(args.days, args.end)
    index = pd.date_range(timestamp(start), timestamp(end), freq="h", inclusive="left")
    client = client_with_pacing()
    for name in ("summary.json", "venue_funding_spread.png", "carry_gross_vs_net.png", "spread_persistence.png"):
        (OUTPUT / name).unlink(missing_ok=True)  # A run that stops early must not leave older results.
    markets, universe = select_markets(client, args.coins, args.top, end)
    if not markets:
        raise SystemExit("No exact pairs with positive day volume and comparable closes.")
    venues = Settlements(client.cache_dir)
    print(f"Reading settled funding for {len(markets)} pairs.", flush=True)
    rates, carry, runs = {}, {}, []
    for coin, volume in markets.items():
        settled = venues.rates(coin, start, end)
        frame = pd.DataFrame({v: pd.Series({timestamp(h): r for h, r in settled[v].items()}, dtype=float).reindex(index)
                              for v in VENUES})
        stats, lengths = model_carry(frame.hyperliquid - frame.lighter, args.hl_fee_bps + args.lighter_fee_bps)
        rates[coin] = frame
        carry[coin] = {"ranking_day_quote_volume": volume, **stats}
        runs.extend(lengths)
    modeled = [coin for coin, stats in carry.items() if stats["hold"] is not None]
    skipped = {coin: stats["models_skipped"] for coin, stats in carry.items() if stats["hold"] is None}
    for coin, why in skipped.items():
        print(f"Not modeled: {coin} ({why})")
    if not modeled:
        raise SystemExit("No market had complete paired hours and a scored hour: "
                         + "; ".join(f"{c}: {why}" for c, why in skipped.items()))
    focus = "BTC" if "BTC" in modeled else modeled[0]
    OUTPUT.mkdir(exist_ok=True)
    charts(focus, rates[focus], carry, runs, timestamp(start), timestamp(end), args.days)

    def count(model, field, test):
        return sum(test(carry[c][model][field]) for c in modeled)

    summary = {
        "window": [oxa.iso(start), oxa.iso(end)], "expected_hours": len(index), "focus_market": focus,
        "ranking_window": [oxa.iso(end - oxa.DAY_MS), oxa.iso(end)], "universe": universe,
        "rate_sources": ["Hyperliquid info fundingHistory", "Lighter /api/v1/fundings"],
        "spread": "Signed hourly spread: Hyperliquid rate minus Lighter rate.",
        "rate_basis": "rates each venue settled, as signed hourly fractions; not account payments",
        "sign_rule": f"spread rounded to {SIGN_DECIMALS} decimals for its sign; zero is a tie; "
                     "models keep their last direction through ties",
        "quote_volume_note": "each venue's reported daily quote_volume, summed as reported",
        "fee_bps_per_fill": dict(zip(VENUES, (args.hl_fee_bps, args.lighter_fee_bps))),
        "fee_hurdle_formula": "2 × combined assumed fee bps × (1 + direction changes); "
                              "no rebalancing trades are modeled",
        "markets_modeled": len(modeled),
        "markets_not_modeled": skipped,
        "model_counts": {
            "hold_net_positive": count("hold", "net_carry_bps", lambda v: v > 0),
            "hold_net_positive_markets": [c for c in modeled if carry[c]["hold"]["net_carry_bps"] > 0],
            "lagged_switch_gross_positive": count("lagged_switch", "gross_carry_bps", lambda v: v > 0),
            "lagged_switch_net_negative": count("lagged_switch", "net_carry_bps", lambda v: v < 0),
        },
        "nonzero_sign_runs": len(runs), "median_run_hours": float(np.median(runs)) if runs else None,
        "venue_requests_this_run": venues.fetched,
        "markets": carry, "pages_from_empty_cache": client.requests,
        "estimated_credits": client.credits, "estimated_credits_fetched_this_run": client.fresh_credits,
        "runtime_seconds": round(time.monotonic() - started, 3), "usage": client.receipt(),
    }
    (OUTPUT / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(summary["usage"], f"in {summary['runtime_seconds']:.2f}s")


if __name__ == "__main__":
    main()
