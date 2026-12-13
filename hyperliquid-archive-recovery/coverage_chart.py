"""Draw a static day-by-market coverage grid at phone-legible sizes."""

from datetime import date, timedelta
from itertools import combinations
from textwrap import wrap

from matplotlib.patches import Rectangle

from oxa import INK, style

GREEN = "#21C55E"
AMBER = "#F6C76E"
GREY = "#E5E7EB"
SLATE = "#4B5563"
WIDTH = 390
DPI = 72


def day_label(day):
    return f"{day:%b} {day.day}"


def chart_note(cells, minutes):
    partial = [c for c in cells if 0 < c["minutes_covered"] < minutes]
    silent = {}
    other = {}
    for cell in partial:
        gaps = cell["missing_minute_intervals"]
        if cell["dataset"] == "contexts" and all(
            gap["distinct_trade_ids"] == 0 for gap in gaps
        ):
            silent.setdefault(cell["day"], set()).add(cell["minutes_missing"])
        else:
            other.setdefault(cell["day"], set()).add(cell["dataset"])

    def labels(groups):
        return ", ".join(day_label(date.fromisoformat(d)) for d in groups)

    text = []
    if silent:
        counts = set.union(*silent.values())
        amount = f"{counts.pop()} minutes" if len(counts) == 1 else "minutes"
        text.append(
            f"Amber, {labels(silent)}: {amount} without context rows; "
            f"the trade API returned no trades in them."
        )
    if other:
        text.append(f"Amber, {labels(other)}: minutes without rows.")
    if not partial:
        text.append("No partial days in the queried cells.")
    text.append("Green: at least one row in every minute of the UTC day, "
                "not every message.")
    return " ".join(text)


def plot(summary, path):
    plt = style()
    days = [date.fromisoformat(summary["start"]) + timedelta(days=i)
            for i in range(summary["utc_days"])]
    coins = list(dict.fromkeys(summary["coins"] + summary["book_coins"]))
    series = [(coin, dataset) for coin in coins
              for dataset, group in (("contexts", "coins"),
                                     ("book", "book_coins"))
              if coin in summary[group]]
    lookup = {
        (c["day"], c["coin"], c["dataset"]): c for c in summary["cells"]
    }
    note = chart_note(summary["cells"], summary["minutes_per_day"])
    if any((str(d), c, ds) not in lookup for d in days for c, ds in series):
        note += " n/q = not queried."
    summary["chart_note"] = note
    footer = wrap(note, 49)
    long_label = any(100 <= c["minutes_missing"] < summary["minutes_per_day"]
                     for c in summary["cells"])
    # Long windows use stacked grids; wide numbers get wider tiles.
    cols = 7 if long_label else 10
    panels = [days[i:i + cols] for i in range(0, len(days), cols)]
    panel_h = 54 + len(series) * 32
    top = 129
    height = top + panel_h * len(panels) + 22 + 16 * len(footer)
    fig = plt.figure(figsize=(WIDTH / DPI, height / DPI), dpi=DPI * 3)
    tracked = []

    def text(x, y, label, size=11, color=INK, **kwargs):
        assert "\u2014" not in label
        artist = fig.text(x / WIDTH, 1 - y / height, label, fontsize=size,
                          color=color, va="center", **kwargs)
        tracked.append(artist)
        return artist

    text(12, 25, "Minutes with data", size=20, weight="bold")
    text(12, 53, "per UTC day", size=20, weight="bold")
    first, last = days[0], days[-1]
    span = f"{day_label(first)} to {day_label(last)}, {last.year}"
    if first.year != last.year:
        span = (f"{day_label(first)}, {first.year} to "
                f"{day_label(last)}, {last.year}")
    text(12, 87, f"Hyperliquid core perps, {span}.", size=12, color=SLATE)
    text(12, 104, "Source: 0xArchive API.", size=12, color=SLATE)

    def rect(x, y, w, h, fill):
        fig.add_artist(Rectangle(
            (x / WIDTH, 1 - (y + h) / height), w / WIDTH, h / height,
            transform=fig.transFigure, linewidth=0, facecolor=fill,
        ))

    grid_left = 115
    row_labels = []
    for panel, batch in enumerate(panels):
        y0 = top + panel_h * panel
        w = min(56, (WIDTH - grid_left - 8) / len(batch))
        for j, day in enumerate(batch):
            x = grid_left + (j + 0.5) * w
            text(x, y0 + 7, f"{day:%b}", ha="center", color=SLATE)
            text(x, y0 + 21, str(day.day), ha="center", color=SLATE)
        for i, (coin, dataset) in enumerate(series):
            y = y0 + 33 + i * 32
            label = f"{coin} {dataset}"
            row_y = y + (9 if dataset == "book" else 15)
            row_labels.append(text(12, row_y, label, weight="bold"))
            if dataset == "book":
                depth = summary["book_depth_cap_per_side"]
                row_labels.append(text(12, y + 22, f"(up to {depth}/side)",
                                       color=SLATE))
            for j, day in enumerate(batch):
                x = grid_left + j * w
                cell = lookup.get((str(day), coin, dataset))
                count = cell["minutes_covered"] if cell is not None else 0
                missing = summary["minutes_per_day"] - count
                fill = GREY if not count else (AMBER if missing else GREEN)
                rect(x, y, w - 2, 30, fill)
                if not count:
                    text(x + (w - 2) / 2, y + 15,
                         "none" if cell is not None else "n/q", ha="center")
                elif missing:
                    text(x + (w - 2) / 2, y + 8, f"\u2212{missing}",
                         ha="center")
                    text(x + (w - 2) / 2, y + 22, "min", ha="center")
    y = top + panel_h * len(panels)
    for i, line in enumerate(footer):
        text(12, y + 16 * i, line, color=SLATE)

    # Check the actual Agg text bounds at PNG DPI, including phone font floor.
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    clear_until = (grid_left - 5) * fig.bbox.width / WIDTH
    for artist in row_labels:
        assert artist.get_window_extent(renderer).x1 <= clear_until
    bounds = [artist.get_window_extent(renderer) for artist in tracked]
    for artist, box in zip(tracked, bounds):
        font_px = artist.get_fontsize() * fig.dpi / 72
        assert font_px * WIDTH / fig.bbox.width >= 11
        assert 0 <= box.x0 < box.x1 <= fig.bbox.width, artist.get_text()
        assert 0 <= box.y0 < box.y1 <= fig.bbox.height, artist.get_text()
    for (a, box_a), (b, box_b) in combinations(zip(tracked, bounds), 2):
        assert not box_a.overlaps(box_b), (a.get_text(), b.get_text())
    with plt.rc_context({"savefig.bbox": None}):
        fig.savefig(path, dpi=fig.dpi)
    plt.close(fig)
