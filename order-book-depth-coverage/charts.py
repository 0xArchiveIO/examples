"""Static, phone-width checkpoint charts."""
from datetime import date, timedelta

from matplotlib.patches import Rectangle

import oxa
from depth_coverage import BANDS, HL, LT, SIDES

GRAY = "#4B4B4B"


def canvas(height):
    plt = oxa.style()
    fig = plt.figure(figsize=(6.5, height / 60), dpi=160)
    ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 390), ylim=(height, 0))
    ax.set_axis_off()

    def text(x, y, s, size=17, bold=False, color=oxa.INK, align="left", mask=False):
        box = {"facecolor": "#F6F6F6", "edgecolor": "none", "pad": 1} if mask else None
        ax.text(x, y, s, ha=align, va="center", bbox=box, fontsize=size, color=color,
                weight="bold" if bold else "normal")

    def rect(x, y, w, h, fill, hatch=None):
        if w > 0:
            ax.add_patch(Rectangle((x, y), w, h, facecolor=fill, linewidth=0,
                                   edgecolor="#AAAAAA", hatch=hatch))
    return fig, text, rect


def dates(summary):
    p = summary["parameters"]
    first = date.fromisoformat(p["start"][:10])
    last = date.fromisoformat(p["end_exclusive"][:10]) - timedelta(days=1)
    end = last.strftime("%b ") if first.month != last.month else ""
    return f"{first:%b} {first.day} to {end}{last.day}, {last.year} UTC"


def save(fig, text, path):
    text(9, fig.get_figheight() * 60 - 15, "0xArchive · Hyperliquid and Lighter order books", color=GRAY)
    fig.savefig(path, bbox_inches=fig.bbox_inches)
    oxa.style().close(fig)


def pairs(summary):
    return [(sym, venue, pair[venue]) for sym, pair in summary["markets"].items() for venue in (HL, LT)]


def number(n):
    return f"{n:,.0f}" if n == int(n) else f"{n:,.1f}"


def cap_note(summary):
    names = []
    for symbol, pair in summary["markets"].items():
        def capped(s):
            d = pair[HL][s]["levels"]
            return (d["served"]["min"] == d["served"]["max"] == 1000 and
                    d["served_lt_total"] == summary["coverage"][symbol][HL]["valid"])
        if all(capped(s) for s in SIDES):
            names.append(symbol)
    return names


def censored_lines(d, sample=None):
    bound = d["unknown_lower_bound_levels"]
    if bound and d["unknown"] == d["valid"]:
        lines = ["L2: unknown", f"past {bound['min'] - 1:,}"]
        if sample:
            x = sample["paired"]["450"]
            if x["observed"]:
                lines += ["L4 median", number(x["median"]), f"({x['observed']} books)"]
            else:
                lines += ["L4: no pairs"]
        return lines
    lines = []
    if d["unknown"]:
        lines += ["Unknown", f"{d['unknown']:,} past", f"{bound['min'] - 1:,}"]
    if d["book_ended"]:
        lines += ["Book ended", f"{d['book_ended']:,}"]
    return lines


def levels(summary, folder):
    rows = pairs(summary)
    sample = summary["l4_sample"]
    palette = [("≤20", "#FFF2D7", oxa.INK), (">20 to 50", "#F9CB80", oxa.INK),
               (">50 to 200", "#E6863B", oxa.INK), (">200", "#803511", "white")]
    heights = [108 if any(d["unknown"] or d["book_ended"] for d in pair["paired"].values()) else 59
               for _, _, pair in rows]
    footer = 188 + sum(heights)
    fig, text, rect = canvas(footer + 154)
    text(9, 18, "Price levels needed to reach", 21, True)
    text(9, 41, "each distance from mid", 21, True)
    stats = summary["headline"]
    text(9, 68, f"In {stats['majority_missed']} of {len(rows)} markets, the first 50 levels missed")
    text(9, 87, "450 bps on at least one side in more than half")
    suffix = f" {stats['undecidable']} markets unresolved." if stats["undecidable"] else ""
    text(9, 106, "the checkpoints." + suffix)
    for x, (label, color, _) in zip((9, 80, 188, 311), palette):
        rect(x, 122, 16, 16, color)
        text(x + 20, 130, label)
    for j, b in enumerate(BANDS):
        text(139 + 99 * j, 161, f"{b} bps", 17, True, align="center")
    y = 179
    for (sym, venue, pair), height in zip(rows, heights):
        mid = y + height / 2
        text(5, mid - 10, sym, bold=True)
        text(5, mid + 10, "HL" if venue == HL else venue, color=GRAY)
        for j, band in enumerate(BANDS):
            x = 139 + 99 * j
            stat = pair["paired"][str(band)]
            if stat["unknown"] or stat["book_ended"]:
                btc = sym == "BTC" and venue == HL and band == 450
                lines = censored_lines(stat, sample if btc else None)
                rect(x - 48, y + 2, 96, height - 4, "none", "//")
                for k, line in enumerate(lines):
                    h = mid + (k - (len(lines) - 1) / 2) * 18
                    text(x, h, line, bold=line[0].isdigit(), align="center", mask=True)
            else:
                n = stat["median"]
                _, color, ink = palette[sum(n > t for t in (20, 50, 200))]
                rect(x - 48, y + 2, 96, height - 4, color)
                text(x, mid - 11, number(n), 21, True, ink, "center")
                text(x, mid + 12, f"p95 {stat['p95']:,}", 17, False, ink, "center")
        y += height
    text(8, footer + 8, "Median and p95 of the larger bid or ask count")
    text(8, footer + 27, "at each checkpoint. Hatching marks missing")
    text(8, footer + 46, "crossings. HL = Hyperliquid.")
    caps = cap_note(summary)
    if caps:
        text(8, footer + 69, f"HL {', '.join(caps)}: 1,000 levels per side,", color=GRAY)
        text(8, footer + 88, "fewer than the reported totals.", color=GRAY)
    text(8, footer + 111, dates(summary), color=GRAY)
    save(fig, text, folder / "levels_needed.png")


def reach(summary, folder):
    fig, text, rect = canvas(813)
    ax = fig.axes[0]
    text(9, 19, "How far from mid do returned", 20, True)
    text(9, 41, "L2 levels reach?", 20, True)
    text(9, 67, "Lower of the two side medians, in bps")
    styles = [("20", "Up to 20", "o", "#454545"), ("50", "Up to 50", "s", "#A44900"),
              ("all", "All returned", "D", "#087039")]
    for x, (_, name, marker, color) in zip((15, 127, 242), styles):
        ax.plot(x, 92, marker, color=color, markersize=9)
        text(x + 11, 92, name, bold=True)

    def scale(bps):
        return 100 + bps * 0.448

    for i in range(0, 8, 2):
        rect(5, 142 + i * 70, 380, 70, "#F6F6F6")
    for b in (0, 100, 150, 300, 450, 500):
        x = scale(b)
        ax.plot([x, x], [142, 702], lw=1.1, color="#A9A9A9", linestyle="--" if b in BANDS else "-")
        text(x, 130 if b in (150, 500) else 114, str(b), bold=b in BANDS, align="center")
    for i, (sym, venue, pair) in enumerate(pairs(summary)):
        y = 157 + 70 * i
        text(6, y + 10, sym, bold=True)
        text(6, y + 30, venue, color=GRAY)
        for j, (key, _, marker, color) in enumerate(styles):
            median = pair["lower_median_bps"][key]
            h = y + j * 20
            if median > 500:
                ax.plot(scale(500) - 12, h, marker, color=color, markersize=8)
                ax.plot(scale(500), h, ">", color=color, markersize=10)
                text(334, h, ">500", color=color)
            else:
                x = scale(median)
                ax.plot(x, h, marker, color=color, markersize=8)
                left = median > 350
                text(x + (-10 if left else 10), h, f"{median:.1f}", color=color,
                     align="right" if left else "left", mask=True)
    sample = summary["l4_sample"]
    verified = sample["jointly_verified"]
    if verified:
        text(9, 723, "BTC L4: both sides past 500 bps in")
        text(9, 743, f"{sample['both_over_500']} of {verified} books verified on Hyperliquid.")
    else:
        text(9, 723, "BTC L4: no books verified on Hyperliquid.")
    text(9, 771, dates(summary), color=GRAY)
    save(fig, text, folder / "depth_reach.png")


def render(summary, folder):
    levels(summary, folder)
    reach(summary, folder)
