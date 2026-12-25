"""Compare settled funding for a constant $10,000 long in the ten most-traded core perps."""
import argparse
from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path

from oxarchive_loader import DATA, read_bars

NOTIONAL, FIXED_RATE, SLOTS = 10_000, Decimal('0.0001'), {0, 8, 16}


def summarize(data):
    ranking = json.loads((data / 'ranking.json').read_text(encoding='utf-8'))
    start, end = ranking['start'], ranking['end']
    markets = ranking['markets'][:10]
    if len(markets) != 10 or len({row['coin'] for row in markets}) != 10:
        raise ValueError('Expected ten distinct ranked coins; run download.py --top-ten')
    rows = []
    for row in markets:
        bars = read_bars(data, row['coin'])
        if bars.attrs['window'] != [start, end]:
            raise ValueError(f'{row["coin"]}: local file does not match the ranking window')
        rates = bars.funding_rate_native.map(Decimal)
        paid = NOTIONAL * sum(rates)
        rows.append(dict(row, quote_volume_usd=round(Decimal(row['quote_volume_usd'])),
                         settled_hours=len(bars), funding_paid_usd=float(round(paid, 2))))
    begin, stop = map(datetime.fromisoformat, (start, end))
    hours = int((stop - begin).total_seconds() // 3600)
    slots = sum((begin + timedelta(hours=h)).hour in SLOTS for h in range(hours))
    return dict(window=[start, end], hours=hours, notional_usd=NOTIONAL,
                ranking_rule='Sum 0xArchive daily candle quote_volume for the current Hyperliquid core universe; coin breaks ties',
                universe_size=len(ranking['markets']), fixed_rate=str(FIXED_RATE), fixed_hours_utc=sorted(SLOTS),
                fixed_settlements=slots, fixed_paid_usd=float(NOTIONAL * FIXED_RATE * slots), coins=rows)


def chart(summary, path):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    green, amber, ink, muted, grid = '#166534', '#a54710', '#111827', '#4b5563', '#e5e7eb'
    fig, ax = plt.subplots(figsize=(4.8, 5.1), dpi=200)
    fig.subplots_adjust(left=.145, right=.80, top=.74, bottom=.105)
    start, end = map(datetime.fromisoformat, summary['window'])
    last = end - timedelta(days=1)
    fig.text(.05, .955, 'What a $10,000 long paid in funding', color=ink, fontsize=15, weight='bold', va='top')
    fig.text(.05, .885, 'Ten most traded core perps on Hyperliquid\n'
             f'{start:%b} {start.day} to {last:%b} {last.day}, {last.year} UTC. Below zero: received', color=muted, fontsize=11, va='top', linespacing=1.5)
    paid = [r['funding_paid_usd'] for r in summary['coins']]
    names = [r['coin'] for r in summary['coins']]
    fixed = summary['fixed_paid_usd']
    low, high = min(0, *paid), max(fixed, *paid)
    span = high - low or 1
    ax.set_xlim(low - .04 * span, high + .03 * span)
    ax.axvline(0, linewidth=1, color='#9ca3af', zorder=1)
    ax.axvline(fixed, linestyle='--', linewidth=1.2, color=muted, zorder=1)
    ax.annotate(f'Vibe-Trading default: ${fixed:g}', (fixed, 1), xycoords=('data', 'axes fraction'),
                xytext=(0, 5), textcoords='offset points', ha='center', color=muted, fontsize=11.5)
    ax.barh(names, paid, color=[amber if v < 0 else green for v in paid], height=.64, zorder=2)
    for i, v in enumerate(paid):  # one column of values, right of the plot
        ax.annotate(f'{"−" if v < 0 else ""}${abs(v):.2f}', (1.23, i), xycoords=ax.get_yaxis_transform(),
                    ha='right', va='center', color=amber if v < 0 else ink, fontsize=11.5)
    ax.invert_yaxis()
    ax.set_xlabel('Funding paid (USD)', color=muted, labelpad=7)
    ax.tick_params(axis='both', length=0, colors=ink, labelsize=11.5)
    for side in ('top', 'right', 'left'):
        ax.spines[side].set_visible(False)
    ax.spines['bottom'].set_color(grid)
    ax.grid(axis='x', color=grid, linewidth=.8, zorder=0)
    fig.savefig(path)
    plt.close(fig)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--data', type=Path, default=DATA)
    ap.add_argument('--output', type=Path, default=Path('output'))
    args = ap.parse_args()
    try:
        result = summarize(args.data)
        args.output.mkdir(parents=True, exist_ok=True)
        chart(result, args.output / 'funding_by_coin.png')
        (args.output / 'summary.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    except (OSError, ValueError) as exc:
        ap.exit(1, f'{exc}\n')
