"""Daily USD volume for every Hyperliquid perp, HIP-3 perp and Lighter market, ranked.

    export OXARCHIVE_API_KEY=0xa_...
    python daily_volume.py                              # the 29 whole UTC days before today
    python daily_volume.py --min 25e6 --max 50e6        # list markets that traded $25M to $50M
    python daily_volume.py --days 1 --venues lighter    # yesterday, Lighter only

Writes data/daily_volume.csv, data/volume_ranking.csv, output/volume_bands.png
and output/summary.json.
"""
import argparse
import json
import math
import os
import sys
from datetime import datetime, timezone
from urllib.parse import quote

import pandas as pd

import oxa

# HIP-3 markets are builder-deployed perps on Hyperliquid, listed on their own route.
ROUTES = {
    "hyperliquid": ("/v1/hyperliquid", "Hyperliquid perps"),
    "hip3": ("/v1/hyperliquid/hip3", "HIP-3 perps"),
    "lighter": ("/v1/lighter", "Lighter (perps, spot)"),
}
BANDS = [0, 1e6, 5e6, 25e6, 50e6, 250e6, 1e9, math.inf]
BAND_NAMES = ["under $1M", "$1M to $5M", "$5M to $25M", "$25M to $50M",
              "$50M to $250M", "$250M to $1B", "$1B and up"]


def markets(client, venue):
    """Every market name the venue lists, inactive ones included.

    A name can appear on more than one row. Candles are requested by name, so
    each name is read once.
    """
    rows = list(client.pages(f"{ROUTES[venue][0]}/instruments", kind="flat"))
    names = [r.get("coin") or r.get("symbol") or r.get("name") for r in rows]
    if not names or not all(names):
        sys.exit(f"{venue}: the instruments list is empty or has an unnamed market.")
    return sorted(set(names))


def daily(client, venue, market, start, end):
    """Daily candles for one market, checked against the window and the UTC day grid."""
    path = f"{ROUTES[venue][0]}/candles/{quote(market, safe=':')}"
    params = {"interval": "1d", "start": start, "end": end - 1, "limit": 1000}
    out = {}
    for c in client.pages(path, params, kind="candles"):
        ts = datetime.fromisoformat(c["timestamp"].replace("Z", "+00:00")).astimezone(timezone.utc)
        ms = int(ts.timestamp() * 1000)
        usd, base = float(c["quote_volume"]), float(c["volume"])
        if ms % oxa.DAY_MS or not start <= ms < end or ms in out:
            sys.exit(f"{venue} {market}: unexpected candle at {c['timestamp']}.")
        if not (math.isfinite(usd) and math.isfinite(base) and usd >= 0 and base >= 0):
            sys.exit(f"{venue} {market}: bad volume at {c['timestamp']}.")
        out[ms] = {"date": ts.date().isoformat(), "venue": venue, "market": market,
                   "volume_usd": usd, "volume_base": base, "trades": int(c["trade_count"])}
    return [out[k] for k in sorted(out)]


def chart(rank, venues, window, path):
    plt = oxa.style()
    plt.rcParams["text.parse_math"] = False  # "$" is a dollar sign here, not math
    colors = {"hyperliquid": oxa.INK, "hip3": oxa.GREEN, "lighter": oxa.AMBER}
    counts = {v: rank[rank.venue == v].band.value_counts() for v in venues}
    fig, ax = plt.subplots(figsize=(6, 7))
    height = 0.8 / len(venues)
    top = max(int(c.max()) for c in counts.values() if len(c))
    for i, v in enumerate(reversed(venues)):  # first venue on top in each group
        ys = [b + (i - (len(venues) - 1) / 2) * height for b in range(len(BAND_NAMES))]
        xs = [int(counts[v].get(n, 0)) for n in BAND_NAMES]
        ax.barh(ys, xs, height=height * 0.9, color=colors[v], label=ROUTES[v][1])
        for x, y in zip(xs, ys):
            ax.text(x + top * 0.012, y, str(x), va="center", fontsize=11, color=oxa.INK)
    ax.set_yticks(range(len(BAND_NAMES)), BAND_NAMES, color=oxa.INK, fontsize=12)
    ax.set_xlim(0, top * 1.1)
    ax.set_xticks([])
    ax.grid(False)
    ax.spines["bottom"].set_visible(False)
    fig.suptitle("Number of markets by total USD volume", x=0.0, y=0.985, ha="left",
                 fontsize=15, fontweight="bold")
    fig.text(0.0, 0.925, window, fontsize=12, color=oxa.MUTED)
    handles, labels = ax.get_legend_handles_labels()
    fig.legend(handles[::-1], labels[::-1], loc="upper left", bbox_to_anchor=(-0.015, 0.92),
               ncols=len(venues), fontsize=11, columnspacing=1.2, handlelength=1.2)
    fig.subplots_adjust(top=0.86, left=0.27, right=0.98, bottom=0.03)
    oxa.source_note(fig, "Source: 0xArchive daily candles")
    fig.savefig(path)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--days", type=int, default=29, help="whole UTC days, 1 to 30 (default 29)")
    p.add_argument("--end", help="exclusive UTC end date, YYYY-MM-DD (default today)")
    p.add_argument("--venues", default="hyperliquid,hip3,lighter")
    p.add_argument("--min", type=float, default=25e6, help="print markets at or above this USD volume over the window")
    p.add_argument("--max", type=float, default=50e6, help="print markets below this USD volume over the window")
    a = p.parse_args()
    venues = list(dict.fromkeys(a.venues.split(",")))
    if not set(venues) <= set(ROUTES):
        p.error(f"--venues takes {', '.join(ROUTES)}")
    if not 0 <= a.min < a.max < math.inf:
        p.error("--min must be 0 or more and below --max, and both must be finite")
    start, end = oxa.window(a.days, a.end)
    # The market list changes, so it is cached per UTC day; candles are cached per window.
    today = datetime.now(timezone.utc).date().isoformat()
    listing, client = oxa.Client(f"data/cache/{today}"), oxa.Client()

    rows, listed = [], {}
    for v in venues:
        names = markets(listing, v)
        listed[v] = len(names)
        for i, m in enumerate(names, 1):
            rows += daily(client, v, m, start, end)
            if i % 50 == 0 or i == len(names):
                print(f"{v}: {i} of {len(names)} markets", file=sys.stderr)
    if not rows:
        sys.exit("No candles in this window.")
    df = pd.DataFrame(rows)
    rank = (df.groupby(["venue", "market"], as_index=False)
              .agg(volume_usd=("volume_usd", "sum"), trades=("trades", "sum"),
                   days_with_candle=("date", "nunique")))
    rank = rank[rank.volume_usd > 0].sort_values(
        ["volume_usd", "venue", "market"], ascending=[False, True, True]).reset_index(drop=True)
    if rank.empty:
        sys.exit("No market traded in this window.")
    rank["band"] = pd.cut(rank.volume_usd, BANDS, labels=BAND_NAMES, right=False).astype(str)
    picked = rank[(rank.volume_usd >= a.min) & (rank.volume_usd < a.max)]

    os.makedirs("output", exist_ok=True)
    df.to_csv("data/daily_volume.csv", index=False)
    rank.to_csv("data/volume_ranking.csv", index=False)
    label = f"{oxa.iso(start)[:10]} through {oxa.iso(end - 1)[:10]} (UTC)"
    chart(rank, venues, label, "output/volume_bands.png")
    summary = {
        "window": {"start": oxa.iso(start), "end_exclusive": oxa.iso(end), "days": a.days},
        "venues": {v: {
            "listed": listed[v],
            "traded": int((rank.venue == v).sum()),
            "traded_every_day": int(((rank.venue == v) & (rank.days_with_candle == a.days)).sum()),
            "volume_usd": round(float(rank[rank.venue == v].volume_usd.sum())),
            "top10_share": round(float(rank[rank.venue == v].volume_usd.head(10).sum()
                                       / rank[rank.venue == v].volume_usd.sum()), 4)
                           if (rank.venue == v).any() else None,
            "bands": {n: int(((rank.venue == v) & (rank.band == n)).sum()) for n in BAND_NAMES},
        } for v in venues},
        "filter": {"min_usd": a.min, "max_usd": a.max, "markets": len(picked),
                   "by_venue": {v: int((picked.venue == v).sum()) for v in venues}},
        "cost_from_empty_cache": {"requests": client.requests + listing.requests,
                                  "credits": client.credits + listing.credits},
    }
    with open("output/summary.json", "w") as fh:
        json.dump(summary, fh, indent=2)
        fh.write("\n")

    print(f"\n{label}: {len(picked)} markets traded at least ${a.min:,.0f} and less than ${a.max:,.0f}\n")
    if len(picked):
        show = picked[["venue", "market", "volume_usd", "trades", "days_with_candle"]]
        print(show.to_string(index=False, formatters={
            "volume_usd": "${:,.0f}".format, "trades": "{:,}".format}))
    print(f"\n{len(df):,} rows in data/daily_volume.csv, {len(rank):,} markets in data/volume_ranking.csv")
    print(f"Cost: {client.requests + listing.requests:,} requests, about "
          f"{client.credits + listing.credits:,} credits from an empty cache")


if __name__ == "__main__":
    main()
