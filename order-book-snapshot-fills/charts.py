"""Static charts for the snapshot-fill notebook."""
from pathlib import Path

from oxa import AMBER, GREEN, INK, RED, style
from snapshot_fills import ms


def label(usd):
    for unit, suffix in ((1_000_000, "m"), (1_000, "k")):
        if usd % unit == 0:
            return f"${usd // unit:,}{suffix}"
    return f"${usd:,}"


def rate(value):
    return "N/A" if value is None else f"{value:.1%}"


def window(params):
    start, end = [params[k][:19].replace("T", " ").removesuffix(":00") for k in ("start", "end")]
    if start[:10] == end[:10]:
        end = end[11:]
    return f"[{start}, {end}) UTC"


def frame(plt, title, subtitle, note, bottom=.27):
    fig = plt.figure(figsize=(5.4, 6.5), dpi=200)
    ax = fig.add_axes([.205, bottom, .75, .735 - bottom])
    ax.tick_params(labelsize=12, length=0, pad=7, colors="#444444")
    fig.text(.045, .925, title, fontsize=18, weight="bold", color=INK)
    fig.text(.045, .865, subtitle, fontsize=12.5, color=INK, parse_math=False)
    fig.text(.045, .037, note, fontsize=11.5, color="#444444", linespacing=1.3)
    return fig, ax


def save(plt, fig, path):
    with plt.rc_context({"savefig.bbox": None}):
        fig.savefig(path, dpi=200)
    plt.close(fig)


def draw(summary, trace, directory=Path("data")):
    plt = style()
    params = summary["parameters"]
    values = {(r["size_usd"], r["delta_s"]): r for r in summary["pooled"]}
    deltas = sorted(params["delta_s"])
    first = values[500_000, 0]["overstated_share"]
    final = values[500_000, deltas[-1]]["overstated_share"]
    bounds = "Known thin polls excluded" if summary["overall"]["snapshot_insufficient"] else "All orders"
    fig, ax = frame(plt, "Orders not filled in full",
                    f"$500k orders: {rate(first)} at 0 s vs {rate(final)} at {deltas[-1]} s.",
                    "Points: verified orders. Bars: every unknown\n"
                    "filled in full or every unknown fell short.\n"
                    f"0xArchive · Hyperliquid BTC · {bounds}\n{window(params)}", bottom=.315)
    for i, usd in enumerate(sorted(params["sizes_usd"])):
        color, marker = [(GREEN, "o"), (INK, "s"), (RED, "^")][i]
        # Offset markers slightly so close bounds remain distinct.
        offset = (i - (len(params["sizes_usd"]) - 1) / 2) * .205
        x = [j + offset for j in range(len(deltas))]
        rows = [values[usd, d] for d in deltas]
        y, low, high = ([100 * r[k] if r[k] is not None else float("nan") for r in rows]
                        for k in ("overstated_share", "lower", "upper"))
        ax.vlines(x, low, high, color=color, lw=2, alpha=.8)
        for edge in (low, high):
            ax.plot(x, edge, "_", color=color, alpha=.85, ms=9, mew=1.4)
        ax.plot(x, y, color=color, marker=marker, ms=5, lw=1.8, label=label(usd), zorder=1.8)
        ax.plot(x, y, ls="none", color=color, marker=marker, ms=5, mec="white", mew=.7,
                zorder=4)
    ax.set_xticks(range(len(deltas)), [f"{d} s" for d in deltas])
    ax.set_xlim(-.32, len(deltas) - .68)
    ax.set_ylabel("Orders not filled in full", labelpad=7)
    ax.yaxis.set_major_locator(plt.MaxNLocator(5))
    if all(r["lower"] is None for r in values.values()):
        ax.set_ylim(0, 100)
        ax.text(.5, .5, "No quotable snapshots", transform=ax.transAxes, ha="center")
    ax.yaxis.set_major_formatter("{x:,.0f}%")
    ax.set_xlabel(f"Poll interval (0 s: {params['latency_ms']:,} ms latency only)", labelpad=8)
    fig.legend(loc="center", bbox_to_anchor=(.5, .805), ncol=3,
               columnspacing=.85, handletextpad=.35, handlelength=1.25)
    save(plt, fig, directory / "overstatement_by_interval.png")

    e = summary["episode"]
    if e is None:
        return
    depth = trace
    poll = ms(e["poll"])
    arrival = ms(e["arrival"])
    stop = ms(e["chart_end"])
    # Crop only the view. Extend the last visible step to the cut, never past the trace.
    visible = {t: qty for t, qty in depth.items() if poll <= t <= stop}
    if stop < max(depth):
        visible[stop] = visible[max(visible)]
    x = [(t - poll) / 1000 for t in visible]
    peak = max(visible.values())
    fig, ax = frame(plt, f"{label(e['size_usd'])} {e['side']} at a ${e['limit_usd']:,.0f} limit",
                    f"{e['displayed_btc']:,.2f} BTC shown, {e['arrival_btc']:,.2f} BTC at arrival.",
                    f"Poll: {e['poll'][11:19]} UTC · {e['poll'][:10]}\n"
                    "Source: 0xArchive · Hyperliquid BTC", bottom=.41)
    fig.texts[0].set_parse_math(False)
    ax.step(x, list(visible.values()), where="post", color=INK, lw=2, label="Depth",
            clip_on=False, zorder=3)
    ax.axhline(e["displayed_btc"], color=GREEN, lw=1.7, ls="--", label="Shown")
    ax.scatter([0], [e["displayed_btc"]], color=GREEN, clip_on=False, zorder=4, s=50)
    at = (arrival - poll) / 1000
    ax.axvline(at, color=RED, lw=1.8, ls=":", label="Arrival")
    ax.scatter([at], [e["arrival_btc"]], color=RED, clip_on=False, zorder=5, s=55)
    ax.set_xlim(0, (stop - poll) / 1000)
    ax.set_ylim(0, 1.1 * peak)
    ax.set_ylabel("BTC at or better than the limit", labelpad=8)
    ax.yaxis.set_major_locator(plt.MaxNLocator(5))
    ax.yaxis.set_major_formatter("{x:,.0f}" if peak >= 10 else "{x:,.1f}")
    ax.tick_params(axis="x", labelbottom=False)
    fig.legend(loc="center", bbox_to_anchor=(.5, .805), ncol=3,
               columnspacing=1.25, handletextpad=.45, handlelength=1.6)

    strip = fig.add_axes([.205, .235, .75, .115], sharex=ax, facecolor="#FFF6E8")
    width = e["trade_bucket_ms"] / 1000
    counts = e["trades_per_bucket"]
    left = [i * width for i in range(len(counts))]
    widths = [min(width, (stop - poll) / 1000 - t) for t in left]
    strip.bar(left, counts, width=widths, align="edge", color=AMBER, edgecolor="white")
    peak_count = max(1, max(counts))
    strip.set_ylim(0, peak_count * 1.1)
    strip.set_yticks([0, peak_count])
    strip.set_title(f"Qualifying trades per {e['trade_bucket_ms']} ms", loc="left", fontsize=11.5)
    strip.xaxis.set_major_locator(plt.MaxNLocator(5, steps=[1, 2, 5, 10]))
    strip.tick_params(labelsize=12, length=0, pad=6, colors="#444444")
    strip.set_xlabel("Seconds since poll", labelpad=7)
    save(plt, fig, directory / "example_episode.png")
