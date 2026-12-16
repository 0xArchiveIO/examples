"""Regenerate snapshot_fills.ipynb with python build_notebook.py."""
from textwrap import dedent

import nbformat as nb


def md(text):
    return nb.v4.new_markdown_cell(dedent(text).strip())


def code(text):
    return nb.v4.new_code_cell(dedent(text).strip())


cells = [
    md("""
    # How often would a BTC order fail to fill in full at its snapshot limit?

    We simulate immediate-or-cancel orders against Hyperliquid BTC depth.
    Each order is a separate what-if, not an observed fill. We ignore fees,
    lot rounding, our own market impact and ordering within a block.
    """),
    code("""
    from datetime import datetime, timedelta, timezone
    from dotenv import load_dotenv
    from IPython.display import Image, display
    from snapshot_fills import study, publish

    load_dotenv(".env")
    # Published: START = "2026-12-15T14:00:00Z", HOURS = 1
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    START = f"{yesterday}T14:00:00Z"
    HOURS = 1
    DELTAS = [1, 5, 30]  # seconds; we also test a fresh snapshot
    SIZES_USD = [100_000, 500_000, 2_000_000]
    LATENCY_MS = 250
    BUDGET = 2_500  # includes cached pages; a page can exceed the target
    # Access terms for the published run, not a check of your account.
    print("BTC L2 checkpoints from 2026-04-01 01:09 UTC.")
    print("Free: rolling 30 days, through yesterday after 30 account days.")
    print("50,000 credits per month: https://docs.0xarchive.io/free-tier")
    """),
    md("""
    ## Check the replay

    Start at the last L2 checkpoint at or before the window. Add deeper
    levels from L4 at the same time. Apply changes after each checkpoint
    through the next one. Replace sizes and remove zeros. Compare every
    returned price, size and order count, plus each side's level count and
    total BTC. After a match, replace the returned levels and keep the
    replayed tail. These checks cannot verify each deeper level.

    Flag mismatches, duplicate or out-of-order changes, ambiguous boundaries
    and gaps over 2 s. Rebuild from the next checkpoint and L4 after a
    flagged interval. Reference observations check only the best prices.
    """),
    code("""
    result = trace = output = None
    result, trace = study(START, HOURS, DELTAS, SIZES_USD, LATENCY_MS, BUDGET)
    output = publish(result, trace)
    print("Run:", result["run_id"], "Files:", output)
    v, n, u = (result[k] for k in ("verification", "native", "usage"))
    print(START, "through", result["parameters"]["end"], "(exclusive)")
    print(f"Checkpoints: {v['matched']}/{v['compared']} matched. "
          f"Unverified time: {v['unverified_share']:.2%}.")
    gap = v["max_diff_gap_ms"]
    print("Longest gap:", f"{gap:,} ms" if gap is not None else "N/A")
    print("Reference observations with matching best bid and ask prices:",
          f"{n['matched']:,}/{n['snapshots']:,} "
          f"({n['match_share']:.2%}).")
    print(f"Empty cache: about {u['credits_if_cache_empty']:,} credits. "
          f"This run: {u['live_requests']:,} requests.")
    """),
    md("""
    ## Test orders every 250 ms

    Divide the USD target by the snapshot midpoint to get BTC. Walk the
    asks for a buy or bids for a sell. The last level needed sets the limit.
    At arrival, sum BTC at the limit or better. Cap the fill at the requested
    BTC. Compare depth separately, including the entire last level at both
    times. Extra depth cannot increase the fill.

    Use the last block at or before each instant. A flagged interval includes
    its start but excludes its end. A flagged poll or arrival, an empty side
    or a locked or crossed book makes the outcome unknown.
    A disagreement with a reference best bid or ask at the poll or arrival also makes the outcome unknown.
    Exclude and count separately any valid snapshot too thin to set a limit.
    Among the remaining orders, count all unknowns as full fills for the
    lower bound and all as incomplete for the upper bound.
    """),
    code("""
    def pct(value):
        return "N/A" if value is None else f"{value:.2%}"

    display(Image(filename=str(output / "overstatement_by_interval.png"), width=540))
    print("Both sides. Incomplete fills and depth increases use verified orders.")
    print("Poll       USD  Incomplete      Bounds        More depth  Too thin")
    for r in result["pooled"]:
        print(f"{r['delta_s']:>3}s {r['size_usd']:>9,} "
              f"{pct(r['overstated_share']):>9}   {pct(r['lower']):>7} to "
              f"{pct(r['upper']):>7}   {pct(r['favorable_share']):>7} "
              f"{r['snapshot_insufficient']:>9,}")
    a = result["overall"]
    print(f"More depth: {a['favorable']:,} of {a['verified']:,} verified orders.")
    print("Largest pooled change at either bound (percentage points):",
          round(a["max_pooled_bound_shift_pp"], 2) if a["verified"] else "N/A")
    """),
    md("""
    ## One five-second poll

    Among $500,000 orders polled every 5 seconds, pick the largest shortfall
    valued at the limit. Require an unflagged path from the poll through both
    the next 5 seconds and arrival, no later than the end of the study. Break
    ties by earliest decision, then buy. The chart ends 500 ms after arrival
    or at the end of the path, whichever comes first. The lower panel counts
    qualifying taker trades per 250 ms from the poll, including each interval's
    end but not its start. The final interval can be shorter.
    """),
    code("""
    e = result["episode"]
    if e is None:
        print("No eligible example to plot.")
    else:
        print("Decision:", e["decision"], "Arrival:", e["arrival"])
        print(f"Requested {e['requested_btc']:.5f} BTC; filled {e['fill_ratio']:.2%}.")
        display(Image(filename=str(output / "example_episode.png"), width=540))
    """),
    md("""
    ## What could other trades explain?

    For buys, count buyer-initiated trades at or below the limit. For sells,
    count seller-initiated trades at or above it. Count each trade ID once
    after the poll through arrival. `crossed` marks the taker. For a lone
    maker record, infer the opposite side. Cap qualifying BTC at the missing
    BTC and value both at the limit. Overlapping scenarios can reuse trades.
    Trades could have consumed new liquidity. Pairing checks cannot detect
    entirely missing trades. See the run's `summary.json` for results by side
    and fill percentiles among orders that did not fill in full.
    """),
    code("""
    t = result["trades"]
    print(f"Paired IDs: {t['paired']:,}. Single legs: {t['single_leg']:,}.")
    if not t["all_observed_ids_paired"]:
        print("Incomplete pairs. The comparison includes single legs.")
    cap = result["overall"]["trade_cap_share"]
    if cap is None:
        print("No verified shortfall was available for the trade-volume comparison.")
    else:
        print(f"Observed qualifying trades covered at most {cap:.1%} of the "
              "aggregate shortfall valued at order limits. The data do not "
              "identify what caused the rest.")
    """),
]

notebook = nb.v4.new_notebook(cells=cells, metadata={
    "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"}
})
nb.write(notebook, "snapshot_fills.ipynb")
