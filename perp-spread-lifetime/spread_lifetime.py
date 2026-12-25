"""How often, and for how long, Hyperliquid and Lighter perp prices cross at real order sizes."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from math import isfinite
from pathlib import Path

import books
import metrics
import oxa

HERE = Path(__file__).resolve().parent
CRASH = (oxa.ms('2026-12-04T22:00:00Z'), oxa.ms('2026-12-05T00:00:00Z'))
FIRST = oxa.ms('2026-12-17T00:00:00Z')
PUBLISHED = tuple((a, a + oxa.DAY_MS) for a in range(FIRST, FIRST + 7*oxa.DAY_MS, oxa.DAY_MS))
SHIFTS = (-1000, 0, 1000)
FEE_SOURCES = {
    'read_utc': '2026-12-25',
    'hyperliquid': 'https://hyperliquid.gitbook.io/Hyperliquid-docs/trading/fees',
    'lighter': 'https://docs.lighter.xyz/trading/trading-fees',
}


def dump(path, value):
    path.write_text(json.dumps(value, separators=(',', ':'), allow_nan=False) + '\n')


def window_dates(window):
    return [oxa.iso(a) for a in window]


def btc_range(data):
    low, high, n = float('inf'), 0.0, 0
    for t, h in data[books.HL].items():
        l = data[books.LT].get(t)
        if isinstance(h, books.Book) and isinstance(l, books.Book):
            mid = (h.mid + l.mid) / 2
            low, high, n = min(low, mid), max(high, mid), n+1
    return dict(low=low if n else None, high=high if n else None,
                low_to_high_pct=round((high / low - 1) * 100, 6) if n else None, matched_mids=n)


def shift_stats(data, a, b, fees):
    result = {}
    for shift in SHIFTS:
        # Keep the same interior grid for all shifts; no cross-day join.
        rows = books.pairs(data, a+1000, b-1000, shift, sizes=(10000,))
        result[str(shift // 1000)] = metrics.tally(rows, 10000, 0, fees)
    return result


def score_day(client, window, coins, fees):
    a, b = window
    result = dict(window=window_dates(window), coins=coins, fee_bps=fees, markets={})
    before = client.credits
    with ThreadPoolExecutor(max_workers=3) as pool:
        for coin in coins:
            print(f'{result["window"][0]} {coin}: reading', flush=True)
            data = books.load(client, coin, a, b, pool)
            summary = metrics.summarize(books.pairs(data, a, b), fees)
            summary['shift'] = shift_stats(data, a, b, fees)
            if coin == 'BTC':
                summary['btc_range'] = btc_range(data)
            del data
            result['markets'][coin] = summary
            print(f'{coin}: {summary["sizes"]["10000"]["priced"]}/{summary["samples"]} priced, '
                  f'{client.credits - before} credits so far for this window', flush=True)
    result['credits'] = client.credits - before
    return result


def shift_record(t):
    return {'priced': t['priced'], 'offset_priced': t['filtered_priced'],
            'shares': {m: metrics.rate(t, m) for m in metrics.MODES},
            'entry_net_median_samples': [metrics.run_stats(r)[1] for r in t['runs']['entry_net']]}


def pack(days, crash=None):
    windows = {'week' if len(days) == 7 else 'day': days}
    if crash:
        windows['crash'] = [crash]
    coins = days[0]['coins']
    all_days = days + ([crash] if crash else [])
    out = dict(schema={'direction_order': books.DIRECTIONS,
                       'share_fields': ('positive_share', 'sell_hyperliquid_seconds', 'sell_lighter_seconds'),
                       'run_fields': ('runs', 'median_samples_bounds', 'longest_samples_bounds',
                                      'unknown_end_share', 'survival_bounds'),
                       'survival_seconds': metrics.HORIZONS,
                       'bounds': 'lower then upper; null upper duration is unbounded when there are runs',
                       'shift': 'Lighter timestamp + shift_seconds, same interior grid per day'},
               fee_bps_per_fill=dict(zip((books.HL, books.LT), days[0]['fee_bps'])), fee_sources=FEE_SOURCES,
               timing_note='Archived clocks are not synchronized for subsecond survival.', windows={}, days=[])
    for label, batch in windows.items():
        w = dict(window=[batch[0]['window'][0], batch[-1]['window'][1]], coins={})
        out['windows'][label] = w
        for coin in coins:
            parts = [d['markets'][coin] for d in batch]
            statuses = {v: Counter() for v in (books.HL, books.LT)}
            for part in parts:
                for venue in statuses:
                    statuses[venue].update(part['book_status'][venue])
            w['coins'][coin] = dict(book_status=statuses,
                                    sizes={str(sz): metrics.compact(metrics.merge_sizes([r['sizes'][str(sz)] for r in parts]))
                                           for sz in books.SIZES},
                                    shift_10k={s: shift_record(metrics.merge_sizes([r['shift'][s] for r in parts]))
                                               for s in ('-1','0','1')})
    for day in all_days:
        record = dict(window=day['window'], entry_net_10k={})
        for coin, part in day['markets'].items():
            row = part['sizes']['10000']
            record['entry_net_10k'][coin] = [row['priced'], *metrics.rate(row, 'entry_net')]
            if coin == 'BTC':
                record['btc_range'] = part['btc_range']
        out['days'].append(record)
    out['credits'] = sum(d['credits'] for d in all_days)
    return out


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--published', action='store_true',
                   help='The windows in the README: December 17 to 23 and two hours of December 4, 2026, '
                        'all four coins. Ignores --day and --coins.')
    p.add_argument('--day', help='UTC date YYYY-MM-DD; defaults to yesterday')
    p.add_argument('--coins', nargs='+', help='Choose from BTC, ETH, SOL and HYPE; defaults to BTC')
    p.add_argument('--hl-fee-bps', type=float, default=4.5)
    p.add_argument('--lighter-fee-bps', type=float, default=0)
    args = p.parse_args()
    coins = books.MARKETS if args.published else tuple(dict.fromkeys(args.coins or ('BTC',)))
    if not set(coins) <= set(books.MARKETS):
        p.error('Choose coins from BTC, ETH, SOL and HYPE')
    fees = (args.hl_fee_bps, args.lighter_fee_bps)
    if any(not isfinite(f) or not 0 <= f < 10000 for f in fees):
        p.error('Fees must be finite taker basis points in [0, 10000)')
    windows = (*PUBLISHED, CRASH) if args.published else (oxa.window(args.day),)
    client, days = oxa.Client(), []
    (HERE / 'data').mkdir(exist_ok=True)
    for window in windows:
        days.append(score_day(client, window, coins, fees))
        dump(HERE / 'data' / f'{days[-1]["window"][0][:10]}.json', days[-1])
    study = pack(days[:-1], days[-1]) if args.published else pack(days)
    output = HERE / 'output'
    output.mkdir(exist_ok=True)
    from charts import plot
    plot(study, output)
    dump(output / 'summary.json', study)


if __name__ == '__main__':
    cli()
