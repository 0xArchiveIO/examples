"""Generate order_book_depth_coverage.ipynb with python build_notebook.py."""
from textwrap import dedent

import nbformat as nb


def md(text):
    return nb.v4.new_markdown_cell(dedent(text).strip())


def code(text):
    return nb.v4.new_code_cell(dedent(text).strip())


cells = [
    md("""
    # How many price levels reach both sides of a band?

    Each side of an L2 checkpoint has three views: **Up to 20**, **Up to 50**
    and **All returned**. If fewer prices are available, reach stops at the
    last returned price.
    These are slices of the same book, not independent feeds or executable fills.
    A basis point is 0.01% of the midpoint of the best bid and ask.

    Install `pip install -r requirements.txt`. Set `OXARCHIVE_API_KEY` in `.env`
    or your environment. Keep `.env` and `data/` local. Use `OFFLINE = True`
    to stop if a page is missing. Otherwise missing pages are downloaded.
    A complete local cache can be read without requests.
    """),
    code("""
    import os
    from dotenv import load_dotenv
    from IPython.display import Image, display
    import oxa
    from depth_coverage import DATA, SIDES, BANDS, study, publish
    from charts import number, pairs

    load_dotenv(".env")
    SYMBOLS = ["BTC", "ETH", "TAO", "CASHCAT"]
    OFFLINE = os.environ.get("OXARCHIVE_OFFLINE") == "1"
    # Published: 2026-12-10 to 2026-12-17 exclusive. Use end="2026-12-17" to repeat it.
    START, END = oxa.window(days=7)
    print("UTC window:", oxa.iso(START), "to", oxa.iso(END), "(exclusive)")
    """),
    md("""
    `selection.json` records exact symbol matches among active Hyperliquid core
    and Lighter perpetuals. We took BTC, ETH and ranks 20 and 40 by Hyperliquid
    24-hour notional on Dec 17, 2026 at 16:05 UTC, after the published window.
    Reruns keep those symbols. The earliest requested time, including the
    millisecond before the start, must be inside the Free window for Free keys.

    Exclude checkpoints inside reported capture gaps. Remove zero-size levels,
    then skip empty, locked or crossed books. Each market needs at least one
    valid checkpoint per UTC hour. Minutes below count distinct UTC minutes.
    """),
    code("""
    result = study(START, END, SYMBOLS, offline=OFFLINE)
    markets = pairs(result)
    print("Valid checkpoints:", number(result["valid_checkpoints"]))
    print("Symbol  Venue           Valid  Minutes  Longest gap (s)  Gaps flagged  Rows excluded in gaps")
    for symbol, venue, market in markets:
        d = result["coverage"][symbol][venue]
        print(f"{symbol:8}{venue:13}{d['valid']:8,}{d['minutes_present']:9,}"
              f"{d['max_gap_ms']/1000:17,.3f}{d['flagged_gaps']:14,}{d['excluded_in_gaps']:23,}")
    """),
    md("""
    ## Levels needed on both sides
    Count from one at the best resting price. At each checkpoint take the
    larger of the two first price indices at or beyond the band. The median,
    nearest-rank p95 and maximum use only checkpoints with both crossings.

    **Reached** means a visible price is at or beyond the band. **Short** means
    the slice misses and omits returned levels. If the slice includes every
    returned level and misses, **Book ended** requires a matching reported
    total. Otherwise the result is **Unknown**. Lighter reports no total.
    The lower bound for an unknown crossing assumes a crossing exists.
    """),
    code("""
    publish(result)
    display(Image(filename=str(DATA / "levels_needed.png"), width=630))

    def show_counts(label, values):
        print(label)
        print("  bps    Valid  Observed  Unknown  Book ended       Median       p95       Max")
        for band, x in values.items():
            label = "Unknown" if x['unknown'] else "Book ended"
            mid = number(x['median']) if x['observed'] else label
            tail = [number(x[k]) if x['observed'] else "n/a" for k in ("p95", "max")]
            print(f"{band:>5}{x['valid']:9,}{x['observed']:10,}{x['unknown']:9,}{x['book_ended']:12,}"
                  f"{mid:>13}{tail[0]:>10}{tail[1]:>10}")

    for symbol, venue, market in markets:
        show_counts(f"{symbol} on {venue}", market["paired"])
    """),
    md("""
    ## Up to 50: how often does a side miss 450 bps?
    Count each checkpoint once. If either side ends before the band or all
    50 visible prices miss it, the miss is definite. With fewer than 50 prices
    and no confirmed end, a missing crossing can remain unresolved. The lower
    bound counts definite misses; the upper bound adds unresolved checkpoints.
    """),
    code("""
    print("Symbol  Venue           Lower      Upper  More than half?")
    for symbol, venue, market in markets:
        x = market["first50_missed_450"]
        print(f"{symbol:8}{venue:13}{x['lower_pct']:8.3f}% {x['upper_pct']:9.3f}%  {x['majority']}")
    """),
    md("""
    ## How far from mid do returned L2 levels reach?
    Divide its absolute distance from mid by mid and multiply by 10,000.
    The chart and table show the lower of the two side medians, in bps.
    A distant resting order can extend reach without adding much size.
    """),
    code("""
    display(Image(filename=str(DATA / "depth_reach.png"), width=630))
    print("Symbol  Venue            Up to 20    Up to 50    All returned")
    for symbol, venue, market in markets:
        x = market["lower_median_bps"]
        print(f"{symbol:8}{venue:13}{x['20']:12,.2f}{x['50']:12,.2f}{x['all']:16,.2f}")
    """),
    md("""
    ## A separate Hyperliquid BTC sample
    We compared L4 with the first valid L2 checkpoint in each six-hour UTC
    interval at the same millisecond. We grouped resting orders by price and
    checked both best quotes, level totals and up to the first 1,000 prices
    per side, not sizes or order priority. Only books matching on both sides
    contribute to reach and levels needed; prefix_lengths in summary.json counts
    prices compared per side, including failed comparisons. No L4 result
    replaces a missing L2 observation.
    """),
    code("""
    sample = result["l4_sample"]
    print(f"BTC L4: {sample['jointly_verified']} of {sample['scheduled']} books verified; "
          f"{sample['both_over_500']} exceeded 500 bps on both sides.")
    print(f"Fetched: {sample['fetched']}. Not fetched: {sample['not_fetched']}. Rejected: {sample['rejected']}.")
    print(f"450 bps: {sample['reached_450']} reached, {sample['ended_450']} ended, {sample['unknown_450']} unknown.")
    if sample["stop_reason"]:
        print(sample["stop_reason"])
    if sample["jointly_verified"]:
        show_counts("BTC L4 levels needed on both sides", sample["paired"])
    """),
    md("""
    ## Median displayed notional in USD
    For each side use only checkpoints reaching the band. Sum price times size
    inside the band, including the edge. A price beyond the band proves reach
    but its size is not included. Missing values do not mean zero liquidity.
    """),
    code("""
    print("Symbol  Venue         Side        100 bps       150 bps       450 bps")
    for symbol, venue, market in markets:
        for side in SIDES:
            cells = [market[side]["bands"][str(b)]["all"] for b in BANDS]
            amounts = [f"{c['median_usd']:,.0f}" if c['reached'] else
                       ("Unknown" if c['unknown'] else "Book ended") for c in cells]
            print(f"{symbol:8}{venue:14}{side:4}" + "".join(v.rjust(14) for v in amounts))
    """),
    md("""
    ## Requests and estimated cost
    Each page costs at least one credit. Round up per 1,000 L2 books or
    5,000 L4 orders. Before a new L4 request the study allows for twice the
    largest L4 page seen so far, starting with an estimate of 25 credits per
    page. The 2,500-credit estimate is not a guaranteed spending limit.
    """),
    code("""
    cold, run = result["cost"]["empty_cache"], result["cost"]["this_run"]
    print(f"Empty cache: {cold['l2_pages']} L2 pages and {cold['l4_books']} BTC L4 books.")
    print("Estimated L2 credits with an empty cache:", cold["l2_credits"])
    print("Estimated L4 credits with an empty cache:", cold["l4_credits"])
    print("Total estimated credits with an empty cache:", cold["estimated_credits"])
    if cold["measured"]:
        m = cold["measured"]
        print(f"Empty cache: {m['payload_bytes'] / 1e6:,.1f} MB in {m['seconds']:,.1f} seconds.")
    print(f"This run: {run['requests']} requests, {run['cache_hits']} cached pages, "
          f"{run['fresh_credits']} new credits estimated, {run['seconds']:,.1f} seconds.")
    """),
]

nb.write(nb.v4.new_notebook(cells=cells, metadata={"kernelspec": {
    "name": "python3", "language": "python", "display_name": "Python 3"}}),
    "order_book_depth_coverage.ipynb")
