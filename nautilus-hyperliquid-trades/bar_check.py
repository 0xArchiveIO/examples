"""Independent minute buckets and explicit discrepancy accounting."""
from collections import Counter, defaultdict
from decimal import Decimal

from archive import MINUTE, OHLC

FIELDS = (*OHLC, 'volume', 'trade_count')


def buckets(trades, offset=0, earlier=False):
    groups = defaultdict(list)
    for trade in trades:
        # Integer millisecond arithmetic: subtract one only to compute a bucket key
        # for (open, close]. The stored timestamp and trade are never changed.
        origin = ((trade.ms - offset - int(earlier)) // MINUTE) * MINUTE + offset
        groups[origin].append(trade)
    return groups


def independent(groups):
    return {stamp: (rows[0].price, max(x.price for x in rows), min(x.price for x in rows),
                    rows[-1].price, sum((x.size for x in rows), Decimal(0)), len(rows))
            for stamp, rows in groups.items()}


def open_close_changes(tape_bars, api_bars):
    if tape_bars.keys() != api_bars.keys():
        raise ValueError('Reordering the same trades changed the UTC bar grid.')
    return sum((bar[0], bar[3]) != (api_bars[stamp][0], api_bars[stamp][3])
               for stamp, bar in tape_bars.items())


def volume_within_tolerance(a, b, differing):
    return (differing == ['volume'] and abs(a[4] - b[4]) <=
            (a[5] + 2) * Decimal(2) ** -52 * max(a[4], b[4]))


def compare(candidate, reference, *, grid=None, archive_volume=False, conventions=None):
    """Count every difference. `conventions` is (earlier, later): the same trades bucketed (open, close]
    and [open, close). A difference is put down to boundary trades only if the candidate equals the
    first, the reference equals the second and the two differ."""
    keys = candidate.keys() | reference.keys()
    if grid is not None:
        grid = set(grid)
        if not keys <= grid:
            raise ValueError('Comparison would ignore a bar outside its grid.')
    counts = dict(compared=0, only_candidate=0, only_reference=0,
                  exact_matches=0, volume_only_within_tolerance=0, substantive_mismatches=0)
    if grid is not None:  # Without a grid, a minute empty on both sides cannot be seen.
        counts['both_empty'] = len(grid - keys)
    fields, causes = Counter(), Counter()
    max_delta = Decimal(0)

    def same(a, b):
        if a is None or b is None:
            return a is b
        differing = [f for f, x, y in zip(FIELDS, a, b) if x != y]
        return not differing or (archive_volume and volume_within_tolerance(a, b, differing))

    def cause(stamp, fallback):
        if conventions is not None:
            earlier, later = (bars.get(stamp) for bars in conventions)
            if (earlier != later and candidate.get(stamp) == earlier
                    and same(later, reference.get(stamp))):
                return 'boundary_assignment'
        return fallback

    for stamp in sorted(keys):
        a, b = candidate.get(stamp), reference.get(stamp)
        if a is None or b is None:
            counts['only_candidate' if b is None else 'only_reference'] += 1
            causes[cause(stamp, 'missing_bar')] += 1
            continue
        counts['compared'] += 1
        differing = [field for field, x, y in zip(FIELDS, a, b) if x != y]
        if not differing:
            counts['exact_matches'] += 1
        elif archive_volume and volume_within_tolerance(a, b, differing):
            counts['volume_only_within_tolerance'] += 1
            max_delta = max(max_delta, abs(a[4] - b[4]))
        else:
            counts['substantive_mismatches'] += 1
            fields.update(differing)
            causes[cause(stamp, 'not_attributed')] += 1
    differences = counts['only_candidate'] + counts['only_reference'] + counts['substantive_mismatches']
    return dict(**counts, differences=differences, mismatch_fields=dict(fields), mismatch_causes=dict(causes),
                max_within_tolerance_base_volume_delta=format(max_delta, 'f'))


def draw_boundary_chart(summary, path):
    import oxa
    plt = oxa.style()
    plt.rcParams.update({'font.family': 'DejaVu Sans', 'savefig.bbox': None})
    from matplotlib.ticker import MaxNLocator

    fig, axes = plt.subplots(2, 1, figsize=(5, 5.6), dpi=156)
    fig.subplots_adjust(left=.49, right=.89, top=.68, bottom=.22, hspace=1.12)
    fig.text(.07, .956, 'Trades stamped exactly\non a bar boundary', va='top',
             fontsize=17, weight='bold', color=oxa.INK)
    fig.text(.07, .814, f"{summary['symbol']} perpetual · {summary['day']} UTC", fontsize=13, color='#414641')
    fig.text(.07, .767, 'Which bar received them?', fontsize=13, color='#414641')
    panels = summary['backtests']
    limit = max(1, *(r['boundary_trades'][k] for r in panels for k in ('earlier', 'later')))
    for ax, r in zip(axes, panels):
        ax.set_title(f"Bars open {r['origin_offset_seconds']} s past the minute" if r['origin_offset_seconds']
                     else 'Bars open on the minute', fontsize=13, pad=8, x=-1.05)
        ax.set_xlim(0, limit * 1.20)
        ax.set_ylim(-.55, 1.55)
        ax.set_yticks([1, 0], ['Bar closing at that time', 'Bar opening at that time'], fontsize=12, color=oxa.INK)
        ax.tick_params(axis='y', length=0, pad=9)
        ax.tick_params(axis='x', labelsize=11)
        ax.xaxis.set_major_locator(MaxNLocator(4, integer=True))
        ax.grid(False, axis='y')
        ax.grid(True, axis='x', color='#deded4')
        ax.set_axisbelow(True)
        for y, key, color in [(1, 'earlier', '#a55513'), (0, 'later', '#08713f')]:
            value = r['boundary_trades'][key]
            if value:
                ax.barh(y, value, color=color, height=.50)
            ax.text(value + limit*.028, y, f'{value:,}', va='center', fontsize=12, color=oxa.INK)
    axes[-1].set_xlabel('Trades', fontsize=12)
    fig.text(.07, .088, 'Source: 0xArchive trades', fontsize=11, color='#414641')
    fig.text(.07, .050, f"NautilusTrader {summary['nautilus_version']} · INTERNAL 1-minute LAST bars",
             fontsize=11, color='#414641')
    fig.savefig(path, dpi=156, bbox_inches=None)
    plt.close(fig)
