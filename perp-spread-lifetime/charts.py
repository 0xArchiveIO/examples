"""Draw both charts from the figures in summary.json."""
from datetime import datetime, timedelta
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter

GREEN, AMBER, INK, MUTED, GRID = '#166534', '#a54710', '#111827', '#4b5563', '#e5e7eb'
plt.rcParams.update({'font.size': 11, 'axes.spines.top': False, 'axes.spines.right': False,
                     'axes.spines.left': False, 'axes.edgecolor': GRID, 'axes.labelcolor': INK,
                     'xtick.color': MUTED, 'ytick.color': INK, 'grid.color': GRID,
                     'legend.frameon': False, 'savefig.dpi': 200})


def period(window):
    a, b = (datetime.fromisoformat(t) for t in window['window'])
    if b - a < timedelta(days=1):
        end = '24:00' if b.hour == b.minute == 0 else f'{b:%H:%M}'
        return f'{a:%b} {a.day}, {a:%H:%M} to {end}'
    last = b - timedelta(days=1)
    if a.date() == last.date():
        return f'{a:%b} {a.day}'
    if a.month == last.month and a.year == last.year:
        return f'{a:%b} {a.day} to {last.day}'
    return f'{a:%b} {a.day} to {last:%b} {last.day}'


def percent(v, fine=.01):
    if v is None:
        return 'n/a'
    if 0 < v < .00001:
        return '<0.001%'
    if 0 < v < .001:
        return f'{v:.3%}'
    return f'{v:.2%}' if 0 < v < fine else f'{v:.1%}'.replace('.0%', '%')


def header(fig, title, subtitle, left=.11, title_size=16):
    fig.text(left, .955, title, fontsize=title_size, fontweight='bold', color=INK, va='top')
    fig.text(left, .885, subtitle, fontsize=10, color=MUTED, va='top', linespacing=1.5)


def gaps_chart(window, path):
    coins = window['coins']
    y = list(range(len(coins)))
    fig, ax = plt.subplots(figsize=(4.75, 4.85 if len(coins) > 2 else 3.6))
    fig.subplots_adjust(left=.12, right=.95, top=.71, bottom=.13)
    year = datetime.fromisoformat(window['window'][0]).year
    header(fig, 'How often prices crossed', f'Hyperliquid and Lighter perps, $10k a side\n{period(window)}, {year} UTC', left=.05, title_size=14.5)
    modes = (('gross','Before fees', '#6b7280'), ('entry_net','After fee to open', GREEN),
             ('entry_exit_fee_reserve','And est. closing fee', AMBER))
    for j, (mode, label, color) in enumerate(modes):
        at = [i+(j-1)*.24 for i in y]
        ratios = [r['sizes']['10000']['shares'][mode][0] for r in coins.values()]
        ax.barh(at, [v or 0 for v in ratios], height=.18, color=color, label=label)
        for pos, v in zip(at, ratios):
            ax.annotate(percent(v, .1), (v or 0, pos), xytext=(3,0), textcoords='offset points',
                        ha='left', va='center', color=color, fontsize=9.5, clip_on=False,
                        bbox={'facecolor':'white','edgecolor':'none','pad':.15})
    ax.set_yticks(y, tuple(coins))
    ax.invert_yaxis()
    ax.set_xlim(0, 1.16)
    ax.set_xticks([0, .25, .5, .75, 1])
    ax.xaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    ax.set_xlabel('Share of priced seconds', labelpad=8)
    ax.set_axisbelow(True)
    ax.grid(axis='x', linestyle='-', linewidth=.8)
    ax.tick_params(axis='both', length=0)
    ax.legend(loc='lower left', bbox_to_anchor=(-.09, 1.04), borderaxespad=0, ncol=3,
              handlelength=1.0, handletextpad=.45, columnspacing=.9, fontsize=8.4)
    fig.savefig(path)
    plt.close(fig)


def both_ways(directions):
    """Pool the two directions: total runs, and survival bounds weighted by each one's runs."""
    used = [d for d in directions if d[0]]
    n = sum(d[0] for d in used)
    return n, [[sum(d[0] * d[4][h][k] for d in used) / n for k in (0, 1)] for h in range(5)] if n else []


def survival_chart(windows, horizons, path):
    coin = next(iter(next(iter(windows.values()))['coins']))  # the first one chosen
    series = [(key, w, both_ways(w['coins'][coin]['sizes']['10000']['runs']['entry_net'])) for key, w in windows.items()]
    fig, ax = plt.subplots(figsize=(4.75, 4.2))
    fig.subplots_adjust(left=.13, right=.95, top=.665, bottom=.15)
    year = datetime.fromisoformat(series[0][1]['window'][0]).year
    header(fig, f'How long {coin} gaps lasted', f'Gaps bigger than the fee to open, $10k a side\n'
           f'Prices read once a second · {year} UTC', left=.13, title_size=14.5)
    fig.text(.13, .70, 'Share still open', color=MUTED, fontsize=10.5)
    x = (0, 1, 2, 5, 10)
    marked = []
    any_bounds = False
    for key, w, stats in series:
        if not stats[0]:
            continue
        bounds = [[1, 1], *(stats[1][horizons.index(h)] for h in x[1:])]
        lo = [a for a,_ in bounds]
        name = f'Crash, {period(w)}' if key == 'crash' else period(w)
        color, shape = (AMBER, 's') if key == 'crash' else (GREEN, 'o')
        ax.plot(x, lo, marker=shape, markerfacecolor='white', markeredgewidth=1.55,
                markersize=5.5, linewidth=1.85, color=color, label=f'{name} · {stats[0]:,} gaps')
        shaded = [b if b-a >= .01 else a for a,b in bounds]
        if any(b > a for a,b in zip(lo,shaded)):
            any_bounds = True
            ax.fill_between(x, lo, shaded, color=color, alpha=.16)
        for i in (1,3):
            marked.append((key, x[i], lo[i], color))
    for key, at, v, color in marked:
        left = key != 'crash' and at == 5
        ax.annotate(percent(v), (at, v), xytext=(-6 if left else 5, 7), textcoords='offset points',
                    ha='right' if left else 'left', va='bottom', color=color, fontsize=10, annotation_clip=False)
    ax.set(xlabel='Seconds after first seen', xlim=(-.2, 10.3), ylim=(-.035,1.06))
    ax.set_xticks(x)
    ax.set_yticks([0,.2,.4,.6,.8,1])
    ax.yaxis.set_major_formatter(PercentFormatter(1, decimals=0))
    ax.grid(axis='y', linewidth=.8)
    ax.set_axisbelow(True)
    ax.tick_params(axis='both', length=0)
    if marked:
        ax.legend(loc='upper right', fontsize=9)
    else:
        priced = any(w['coins'][coin]['sizes']['10000']['priced'] for w in windows.values())
        ax.text(.5, .5, 'No gaps to show' if priced else 'No priced seconds', transform=ax.transAxes, ha='center', color=MUTED)
    if any_bounds:
        fig.text(.13,.027,'Lines: lower bounds · shaded: uncertainty ≥1 pp', fontsize=8.5, color=MUTED)
    fig.savefig(path)
    plt.close(fig)


def plot(study, output: Path):
    windows = study['windows']
    week_or_day = windows.get('week', windows.get('day'))
    gaps_chart(week_or_day, output / 'gaps_after_fees.png')
    survival_chart(windows, study['schema']['survival_seconds'], output / 'survival.png')
