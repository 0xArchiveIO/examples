"""Measure spread and resting notional in Lighter L2 checkpoint books.

    python book_depth.py                       # BTC, ETH, SOL: 29 days, hourly
    python book_depth.py --days 7 --every-minutes 15
    python book_depth.py --symbols BTC --days 2 --every-minutes 5
    python book_depth.py --days 3 --end 2026-12-01   # dated: needs a Build key once outside the last 30 days

Requires OXARCHIVE_API_KEY in the environment. Run from the repository root.
Raw cached responses and per-book metrics stay under data/.
"""
import argparse
import json
import math
import time
from pathlib import Path
from urllib.parse import quote

import pandas as pd

import oxa

MINUTE_MS = 60_000
BANDS = (10, 25, 50)
MAX_SAMPLE_WINDOWS = 2500


def parse_side(levels, direction):
    """Return [(price, size)] for levels with size > 0, or None if the side is malformed.

    Every level needs numeric px and sz, a finite positive price and a finite
    nonnegative size, in strict best-price-first order. Levels with zero size
    are not resting liquidity, so they never set the best quote, prove band
    coverage or count as a level.
    """
    if not isinstance(levels, list):
        return None
    parsed, previous = [], None
    for level in levels:
        try:
            price, size = float(level['px']), float(level['sz'])
        except (KeyError, TypeError, ValueError):
            return None
        if not (0 < price < math.inf and 0 <= size < math.inf):
            return None
        if previous is not None and direction * (price - previous) <= 0:
            return None
        previous = price
        if size > 0:
            parsed.append((price, size))
    return parsed


def book_metrics(row):
    bids, asks = parse_side(row.get('bids'), -1), parse_side(row.get('asks'), 1)
    result = {'malformed': bids is None or asks is None,
              'bid_levels': None if bids is None else len(bids),
              'ask_levels': None if asks is None else len(asks),
              'mid': None, 'spread_bps': None}
    for side in ('bid', 'ask'):
        for band in BANDS:
            result[f'{side}_{band}bps'] = None
    if not bids or not asks:
        return result
    bid, ask = bids[0][0], asks[0][0]
    if not 0 < bid <= ask < math.inf:
        return result
    mid = (bid + ask) / 2
    result.update(mid=mid, spread_bps=1e4 * (ask - bid) / mid)
    for side, levels, direction in (('bid', bids, -1), ('ask', asks, 1)):
        # The wire arrays are best-price first. Do not sum a side whose tail
        # fails to prove coverage to the requested edge.
        tail = math.nextafter(levels[-1][0], direction * math.inf)
        for band in BANDS:
            edge = mid + direction * (mid * band / 10_000)
            if direction * (tail - edge) < 0:
                continue
            edge = math.nextafter(edge, direction * math.inf)
            notional = 0.0
            for price, size in levels:
                if direction * (price - edge) > 0:
                    break
                notional += price * size
            result[f'{side}_{band}bps'] = notional
    return result


def sample_market(client, symbol, slots):
    path = f'/v1/lighter/orderbook/{quote(symbol, safe="")}/history'
    records = []
    missing = ambiguous = gap_books = 0
    for start in slots:
        sent = time.monotonic()
        credits_before = client.fresh_credits
        body = client.get(path, {'granularity': 'checkpoint', 'start': start,
                                'end': start + MINUTE_MS - 1, 'limit': 2}, kind='rows')
        if client.fresh_credits != credits_before:
            time.sleep(max(0, 0.075 - (time.monotonic() - sent)))
        rows, meta = body['data'], body.get('meta') or {}
        if not isinstance(rows, list) or not isinstance(meta, dict):
            raise SystemExit(f'{symbol}: unexpected checkpoint response shape. {client.receipt()}')
        # Use a window only when exactly one checkpoint came back and nothing continues.
        if len(rows) > 1 or meta.get('has_more') or meta.get('next_cursor'):
            ambiguous += 1
            continue
        if not rows:
            missing += 1
            continue
        row = rows[0]
        if not isinstance(row, dict):
            raise SystemExit(f'{symbol}: unexpected checkpoint row shape. {client.receipt()}')
        stamp = pd.Timestamp(row['timestamp'])
        if not utc(start) <= stamp < utc(start + MINUTE_MS):
            raise ValueError(f'{symbol}: checkpoint timestamp outside requested minute')
        if any(utc(gap['start_ms']) <= stamp < utc(gap['end_ms'])
               for gap in meta.get('capture_gaps', [])):
            gap_books += 1
            continue
        records.append({'sample_minute': utc(start), 'timestamp': stamp, **book_metrics(row)})
    return pd.DataFrame(records), {
        'requested_minutes': len(slots), 'missing_minutes': missing, 'ambiguous_minutes': ambiguous,
        'capture_gap_books_excluded': gap_books, 'retained_checkpoints': len(records),
    }


def utc(ms):
    return pd.Timestamp(ms, unit='ms', tz='UTC')


def percentiles(values):
    clean = values.dropna()
    if clean.empty:
        return dict.fromkeys(('p10', 'p50', 'p90', 'p99'))
    return {f'p{p}': float(clean.quantile(p / 100)) for p in (10, 50, 90, 99)}


def summarize(frame):
    valid = frame[frame['mid'].notna()]
    bands = {}
    for band in BANDS:
        bid, ask = valid[f'bid_{band}bps'], valid[f'ask_{band}bps']
        bands[str(band)] = {
            'incomplete_bid': int(bid.isna().sum()), 'incomplete_ask': int(ask.isna().sum()),
            'incomplete_either_side': int((bid.isna() | ask.isna()).sum()),
            'bid_notional_usd': percentiles(bid), 'ask_notional_usd': percentiles(ask),
            'two_sided_notional_usd': percentiles(bid + ask),
        }
    return {
        'used_books': len(valid),
        'invalid_or_one_sided_books': len(frame) - len(valid),
        'malformed_books': int(frame['malformed'].sum()),
        'bid_levels': percentiles(valid['bid_levels']), 'ask_levels': percentiles(valid['ask_levels']),
        'mid_usd': percentiles(valid['mid']), 'spread_bps': percentiles(valid['spread_bps']),
        'bands_bps': bands,
    }


def hour_profile(frame):
    """Median depth within 25 bps and median spread for each sampled UTC hour of day."""
    valid = frame[frame['mid'].notna()]
    hours = valid['sample_minute'].dt.hour
    grouped = valid.groupby(hours)
    depth, spread = grouped['depth_25'].median(), grouped['spread_bps'].median()
    count = grouped['depth_25'].count()
    def number(series, hour):
        value = series.get(hour)
        return None if value is None or pd.isna(value) else float(value)

    rows = [{'hour_utc': hour, 'books_with_complete_25bps': int(count.get(hour, 0)),
             'depth_25bps_usd_p50': number(depth, hour), 'spread_bps_p50': number(spread, hour)}
            for hour in range(24)]
    known = [r for r in rows if r['depth_25bps_usd_p50'] is not None]
    lowest = min((r['depth_25bps_usd_p50'] for r in known), default=None)
    return rows, {'hours_utc': [r['hour_utc'] for r in known if r['depth_25bps_usd_p50'] == lowest],
                  'depth_25bps_usd_p50': lowest}


def chart_series(ax, x, y, symbol, index, marker=None):
    colors = (oxa.AMBER, oxa.INK, oxa.MUTED, oxa.GREEN, oxa.RED)
    lines = ('-', '--', '-.', ':', '--')
    ax.plot(x, y, label=symbol, color=colors[index % len(colors)],
            linestyle=lines[index % len(lines)], linewidth=1.35, marker=marker, markersize=3)


def make_charts(frames, start, end, every, output):
    plt = oxa.style()
    markets = ', '.join(frames)
    window = f'{utc(start):%Y-%m-%d} through {utc(end - 1):%Y-%m-%d} UTC'
    source = f'{window}  |  Data: 0xArchive, Lighter L2 checkpoints.'
    hours = pd.date_range(utc(start), utc(end), freq='h', inclusive='left')

    fig, ax = plt.subplots(figsize=(10, 4.5))
    for i, (symbol, frame) in enumerate(frames.items()):
        hourly = frame.set_index('sample_minute')['depth_25'].resample('h').median().reindex(hours)
        # Mark points when sampling is sparser than hourly, so isolated hours stay visible.
        chart_series(ax, hourly.index, hourly, symbol, i, marker='.' if every > 60 else None)
    ax.set_title('Lighter: hourly median resting notional within 25 bps')
    ax.set_ylabel('Bid + ask notional (USD)')
    ax.set_ylim(bottom=0)
    ax.set_xlim(utc(start), utc(end))
    oxa.date_axis(ax)
    oxa.thousands(ax)
    ax.legend(loc='upper left', bbox_to_anchor=(1.01, 1))
    oxa.source_note(fig, f'{source}\nOne sample window every {every} minutes; complete bands only.')
    fig.tight_layout()
    fig.savefig(output / 'hourly_depth_25bps.png')
    plt.close(fig)

    fig, axes = plt.subplots(2, 1, figsize=(10, 6.1), sharex=True)
    for i, (symbol, frame) in enumerate(frames.items()):
        valid = frame[frame['mid'].notna()]
        profile = valid.groupby(valid['sample_minute'].dt.hour)[['depth_25', 'spread_bps']].median()
        profile = profile.reindex(range(24))
        chart_series(axes[0], profile.index, profile['depth_25'], symbol, i)
        chart_series(axes[1], profile.index, profile['spread_bps'], symbol, i)
    axes[0].set_title('Lighter: depth and spread by hour of day')
    axes[0].set_ylabel('Median depth (USD)')
    axes[0].set_ylim(bottom=0)
    axes[0].legend(loc='upper left', bbox_to_anchor=(1.01, 1))
    axes[1].set_ylabel('Median spread (bps)')
    axes[1].set_xlabel('Hour of day (UTC)')
    axes[1].set_xticks(range(0, 24, 3))
    axes[1].set_xlim(0, 23)
    oxa.thousands(axes[0])
    oxa.source_note(fig, f'{source}\nDepth is bid + ask notional within 25 bps, complete bands only.')
    fig.tight_layout()
    fig.savefig(output / 'utc_hour_profile.png')
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 4.5))
    for i, (symbol, frame) in enumerate(frames.items()):
        spread = frame['spread_bps'].dropna().sort_values().tolist()
        if spread:
            share = [100 * n / len(spread) for n in range(1, len(spread) + 1)]
            chart_series(ax, [spread[0], *spread], [0, *share], symbol, i)
            ax.lines[-1].set_drawstyle('steps-post')
    ax.set_title('Lighter: share of sampled books at or below each spread')
    ax.set_xlabel('Quoted spread (bps, log scale above 0.01)')
    ax.set_xscale('symlog', linthresh=0.01, subs=(2, 5))
    ax.set_xlim(left=0)
    ax.set_ylabel(f'Share of valid {markets} books (%)')
    ax.set_ylim(0, 103)
    ax.legend(loc='lower right')
    oxa.source_note(fig, source)
    fig.tight_layout()
    fig.savefig(output / 'spread_distribution.png')
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--symbols', nargs='+', default=['BTC', 'ETH', 'SOL'])
    parser.add_argument('--days', type=int, default=29)
    parser.add_argument('--every-minutes', type=int, default=60)
    parser.add_argument('--end', help='UTC end date, YYYY-MM-DD, exclusive (default: today at 00:00 UTC)')
    args = parser.parse_args()
    if not 1 <= args.days <= 30 or args.every_minutes < 1:
        parser.error('--days must be 1 to 30 and --every-minutes must be positive')
    symbols = list(dict.fromkeys(args.symbols))
    start, end = oxa.window(args.days, args.end)
    slots = range(start, end, args.every_minutes * MINUTE_MS)
    if len(slots) * len(symbols) > MAX_SAMPLE_WINDOWS:
        parser.error('This script accepts at most 2,500 sample windows across all symbols. '
                     'Increase --every-minutes or reduce --days or symbols.')

    client = oxa.Client()
    frames, markets = {}, {}
    for symbol in symbols:
        frame, counts = sample_market(client, symbol, slots)
        if frame.empty or frame['mid'].notna().sum() == 0:
            raise SystemExit(f'No valid two-sided checkpoints returned for {symbol}. {client.receipt()}')
        frame['depth_25'] = frame['bid_25bps'] + frame['ask_25bps']
        frame.to_csv(Path('data') / f'{quote(symbol, safe="")}_books.csv', index=False)
        profile, lowest = hour_profile(frame)
        markets[symbol] = {**counts, **summarize(frame), 'lowest_depth_25bps_hour': lowest,
                           'utc_hour_profile': profile}
        frames[symbol] = frame
        print(f'{symbol}: {markets[symbol]["used_books"]:,} valid two-sided books from '
              f'{len(slots):,} sample windows', flush=True)

    output = Path('output')
    output.mkdir(exist_ok=True)
    summary = {'venue': 'lighter', 'window': [oxa.iso(start), oxa.iso(end)],
               'every_minutes': args.every_minutes,
               'requested_sample_windows': len(slots) * len(symbols),
               'used_books_all_markets': sum(m['used_books'] for m in markets.values()),
               'markets': markets, 'usage': client.receipt()}
    make_charts(frames, start, end, args.every_minutes, output)
    (output / 'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n')
    print(client.receipt())


if __name__ == '__main__':
    main()
