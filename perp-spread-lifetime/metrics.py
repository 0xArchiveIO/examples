"""Directional gap counts and mergeable duration histograms for UTC-day samples."""
from collections import Counter, deque
from itertools import accumulate

from books import DIRECTIONS, HL, LT, SIZES

HORIZONS = (1, 2, 5, 10, 30)
MODES = ('gross', 'entry_net', 'entry_exit_fee_reserve', 'entry_net_offset_filtered')


def fees_score(fills, size, fees, direction):
    """Taker fees are charged on actual fill notionals on each venue and side."""
    hb, ha, lb, la = fills
    h, l = (f / 10000 for f in fees)
    sell, buy, entry, exit_ = ((hb, la, hb*h + la*l, ha*h + lb*l) if direction == 0
                              else (lb, ha, ha*h + lb*l, hb*h + la*l))
    # Rounded to a millionth of a basis point, so an exact tie is not counted as a gap.
    return tuple(round(x * 10000 / size, 6) for x in (sell-buy, sell-buy-entry, sell-buy-entry-exit_))


def prior_mean(basis, span=300, minimum=240):
    """Use only the preceding span UTC slots, including slots that are unknown."""
    trailing, total, count = deque(), 0.0, 0
    for v in basis:
        yield total / count if count >= minimum else None
        trailing.append(v)
        if v is not None:
            total += v
            count += 1
        if len(trailing) > span:
            old = trailing.popleft()
            if old is not None:
                total -= old
                count -= 1


def runs(values):
    """Count observed fragments; unknown samples and the right edge censor ends.

    Upper lengths allow survival until the next observed nonpositive sample.
    An upper length of 0 is the histogram sentinel for an unbounded end.
    """
    n = len(values)
    next_closed = n
    closed_at = [n] * (n + 1)
    for i in range(n - 1, -1, -1):
        if values[i] is not None and values[i] <= 0:
            next_closed = i
        closed_at[i] = next_closed
    ends_unknown = 0
    lower, upper = Counter(), Counter()
    i = 0
    while i < n:
        if values[i] is None or values[i] <= 0:
            i += 1
            continue
        start = i
        while i < n and values[i] is not None and values[i] > 0:
            i += 1
        lower[i - start] += 1
        upper[closed_at[i] - start if closed_at[i] < n else 0] += 1
        ends_unknown += i == n or values[i] is None
    return dict(lower=lower, upper=upper, unknown_ends=ends_unknown)


def tally(rows, size, index, fees, trailing=None):
    """Score one size with a common priced cohort across the two directions."""
    if trailing is None:
        trailing = list(prior_mean(r[1] for r in rows))
    by_reason = Counter()
    directions = [[[] for _ in MODES] for _ in DIRECTIONS]
    priced = filtered_priced = 0
    for (statuses, _, all_fills), avg in zip(rows, trailing, strict=True):
        if all_fills is None:
            key = '+'.join(f'{venue}_{status}' for venue, status in zip((HL, LT), statuses) if status != 'ok')
            by_reason[key] += 1
        else:
            fills = all_fills[index]
            if None in fills:
                by_reason['insufficient_depth'] += 1
            else:
                priced += 1
                filtered_priced += avg is not None
                for d, series in enumerate(directions):
                    scores = fees_score(fills, size, fees, d)
                    # A positive residual alone is not a crossed executable quote.
                    filtered = None if avg is None else min(scores[1], round(scores[1] - (-1)**d * avg, 6))
                    for values, v in zip(series, (*scores, filtered), strict=True):
                        values.append(v)
                continue
        for series in directions:
            for values in series:
                values.append(None)
    return dict(priced=priced, filtered_priced=filtered_priced, unknown_by_reason=by_reason,
                runs={k: [runs(series[i]) for series in directions] for i, k in enumerate(MODES)})


def summarize(rows, fees):
    trailing = list(prior_mean(r[1] for r in rows))
    book_status = {v: Counter(r[0][i] for r in rows) for i, v in enumerate((HL, LT))}
    return dict(samples=len(rows), book_status=book_status,
                sizes={str(s): tally(rows, s, i, fees, trailing) for i,s in enumerate(SIZES)})


def merge_runs(group):
    out = dict(lower=Counter(), upper=Counter(), unknown_ends=0)
    for row in group:
        # Daily receipts are JSON, so decoded duration keys can be strings.
        for bound in ('lower','upper'):
            out[bound].update({int(k): v for k, v in row[bound].items()})
        out['unknown_ends'] += row['unknown_ends']
    return out


def merge_sizes(rows):
    out = dict(priced=sum(r['priced'] for r in rows), filtered_priced=sum(r['filtered_priced'] for r in rows),
               unknown_by_reason=Counter(), runs={})
    for row in rows:
        out['unknown_by_reason'].update(row['unknown_by_reason'])
    for mode in MODES:
        out['runs'][mode] = [merge_runs(r['runs'][mode][i] for r in rows) for i in range(2)]
    return out


def share(n, d):
    return round(n / d, 8) if d else None


def positive(t):
    return sum(int(length)*n for length,n in t['lower'].items())


def run_stats(t):
    """Use the pooled run inventory, not an average of daily percentiles."""
    lo, hi = ({int(k): v for k,v in t[b].items()} for b in ('lower', 'upper'))
    n = sum(lo.values())
    if not n:
        return [0, [None, None], [None, None], None, [[None,None] for _ in HORIZONS]]

    def med(hist):
        keys = sorted(hist, key=lambda k: k or float('inf'))
        cdf = tuple(accumulate(hist[k] for k in keys))
        middle = [next(k for k, c in zip(keys,cdf) if c > rank) for rank in ((n-1)//2, n//2)]
        return sum(middle) / 2 if all(middle) else None

    return [n, [med(lo), med(hi)], [max(lo), None if 0 in hi else max(hi)], share(t['unknown_ends'], n),
            [[share(sum(v for k,v in lo.items() if k > h), n),
              share(sum(v for k,v in hi.items() if k == 0 or k > h), n)] for h in HORIZONS]]


def rate(row, mode):
    n = [positive(x) for x in row['runs'][mode]]
    denom = row['filtered_priced'] if mode == MODES[-1] else row['priced']
    return [share(sum(n), denom), *n]


def compact(row):
    return dict(priced=row['priced'], unknown=sum(row['unknown_by_reason'].values()),
                unknown_by_reason=row['unknown_by_reason'], offset_priced=row['filtered_priced'],
                shares={m: rate(row, m) for m in MODES},
                runs={m: [run_stats(t) for t in row['runs'][m]] for m in MODES})
