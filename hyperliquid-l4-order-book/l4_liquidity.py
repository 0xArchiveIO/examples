"""Measure wallet concentration in Hyperliquid L4 resting books.

    python l4_liquidity.py                     # BTC, every 6 hours for 29 days
    python l4_liquidity.py --days 7 --every-hours 12
    python l4_liquidity.py --symbol ETH --days 3
    python l4_liquidity.py --at '2026-12-05 06:00'   # one book; pick a UTC time inside your plan's history

Requires OXARCHIVE_API_KEY in the environment. Run from the repository root.
The script fetches point-in-time L4 snapshots from the REST API; it does not
rebuild books from diffs. Wallet addresses appear only in data/cache and in
--at terminal output, never in data/snapshots.csv or output/.
"""
import argparse
import json
import math
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd

import oxa

HOUR_MS = 3_600_000
BANDS = (10, 50)
TOP = (1, 5, 10)
MAX_CREDITS = 2500
# Local schedule check, not a billing cap: reserve an estimated 20 credits per
# snapshot (up to 100,000 orders at 5,000 orders per credit).
CREDITS_PER_SNAPSHOT = 20
ADDRESS = re.compile(r'0x[0-9a-fA-F]{40}')


def utc(ms):
    return pd.Timestamp(ms, unit='ms', tz='UTC')


def get_book(client, symbol, timestamp):
    path = f'/v1/hyperliquid/orderbook/{quote(symbol, safe="")}/l4'
    started = time.monotonic()
    before = client.fresh_credits
    body = client.get(path, {'timestamp': timestamp}, kind='l4')
    if client.fresh_credits != before:
        time.sleep(max(0, 0.075 - (time.monotonic() - started)))
    book = body['data']
    if not isinstance(book, dict) or book.get('coin') != symbol:
        raise SystemExit(f'Asked for {symbol} but the response names no coin or a different one.')
    bid_count, ask_count = len(book['bids']), len(book['asks'])
    if (bid_count, ask_count) != (book['bid_count'], book['ask_count']):
        raise ValueError('An untruncated L4 snapshot did not contain its declared order counts.')
    if body['meta']['count'] != bid_count + ask_count:
        raise ValueError('L4 metered count differs from the number of returned orders.')
    return book


def wallet_rank(sizes):
    return sorted(sizes, key=lambda wallet: (-sizes[wallet], wallet))


def wallet_of(order):
    """Return (lowercased address, None) or (None, reason) for an order's user_address."""
    address = order.get('user_address')
    if address is None:
        return None, 'missing_user_address'
    if not isinstance(address, str) or not address.strip():
        return None, 'empty_user_address'
    if not ADDRESS.fullmatch(address):
        return None, 'malformed_user_address'
    return address.lower(), None


def price_edges(mid, band):
    extent = mid * band / 10_000
    # Round outward by one float step so a level right on the edge counts.
    return math.nextafter(mid - extent, -math.inf), math.nextafter(mid + extent, math.inf)


def book_metrics(book):
    """Return (metrics, wallets, sizes, ranked, mid, skipped), or a string naming why the book is unusable.

    Orders without a well-formed user_address are left out of every wallet
    statistic and counted in `skipped` by reason, never pooled as one wallet.
    """
    bids, asks = book['bids'], book['asks']
    result = {'orders': len(bids) + len(asks)}
    if not bids or not asks:
        return 'one_sided'
    for order in (*bids, *asks):
        if not (0 < order['price'] < math.inf and 0 < order['size'] < math.inf):
            return 'invalid_price_or_size'
    # Best prices come from the values, not from the array order.
    best_bid, best_ask = max(o['price'] for o in bids), min(o['price'] for o in asks)
    if best_bid > best_ask:
        return 'crossed'
    mid = (best_bid + best_ask) / 2
    sizes = {band: Counter() for band in BANDS}
    bounds = {band: price_edges(mid, band) for band in BANDS}
    wallets, skipped = set(), Counter()
    for orders in (bids, asks):
        for order in orders:
            wallet, reason = wallet_of(order)
            if reason:
                skipped[reason] += 1
                continue
            wallets.add(wallet)
            price = order['price']
            for band, (lo, hi) in bounds.items():
                if lo <= price <= hi:
                    sizes[band][wallet] += order['size']
    result['wallets'] = len(wallets)
    ranked = {band: wallet_rank(sizes[band]) for band in BANDS}
    for band in BANDS:
        result[f'ranked_wallets_{band}bps'] = len(ranked[band])
        total = sum(sizes[band].values())
        for top in TOP:
            top_size = sum(sizes[band][wallet] for wallet in ranked[band][:top])
            result[f'top{top}_{band}bps_pct'] = 100 * top_size / total if total else None
        result[f'resting_size_{band}bps'] = total
    return result, wallets, sizes, ranked, mid, skipped


def print_wallet_book(book, stamp):
    groups, skipped = defaultdict(list), Counter()
    for order in (*book['bids'], *book['asks']):
        wallet, reason = wallet_of(order)
        if reason:
            skipped[reason] += 1
        else:
            groups[wallet].append(order)
    print(f"{book['coin']} | requested {stamp:%Y-%m-%d %H:%M UTC} | returned {book['timestamp']}")
    print(f"{len(groups):,} wallets, {book['bid_count'] + book['ask_count']:,} resting orders")
    for reason, count in sorted(skipped.items()):
        print(f'{count:,} orders left out: {reason}')
    for wallet, rows in sorted(groups.items()):
        print(f"\n{wallet}   {len(rows):,} orders   {sum(r['size'] for r in rows):,.6g} {book['coin']}")
        print('side  price  size  oid  order_timestamp')
        for r in rows:
            print(f"{r['side']}  {r['price']:.12g}  {r['size']:.12g}  {r['oid']}  {r['timestamp']}")


def depth_by_price(book, mid, top5):
    # Two-basis-point buckets displayed in actual price units. Stack base
    # size from the snapshot's five largest near-mid wallets and the rest.
    edges = mid + mid * np.linspace(-50, 50, 51) / 10_000
    edges[0], edges[-1] = price_edges(mid, 50)
    top, others = [], []
    for orders in (book['bids'], book['asks']):
        for order in orders:
            price = order['price']
            if edges[0] <= price <= edges[-1]:
                wallet, reason = wallet_of(order)
                if reason:
                    continue
                group = top if wallet in top5 else others
                group.append((price, order['size']))

    def buckets(rows):
        prices, sizes = zip(*rows) if rows else ([], [])
        return np.histogram(prices, bins=edges, weights=sizes)[0].astype(float)

    return edges, buckets(top), buckets(others)


def collect(client, symbol, slots):
    overall = Counter()
    seen_any, seen_near = Counter(), Counter()
    previous = {}
    records = []
    excluded, orders_skipped = Counter(), Counter()
    chart_book = chart_stats = None
    candidate_distance = float('inf')
    middle = slots[len(slots) // 2]
    for ts in slots:
        if client.credits > MAX_CREDITS - CREDITS_PER_SNAPSHOT:
            raise SystemExit(f'Insufficient credit headroom for another snapshot. {client.receipt()}')
        book = get_book(client, symbol, ts)
        if client.credits > MAX_CREDITS:
            raise SystemExit(f'Responses exceeded the credit budget. {client.receipt()}')
        stamp = utc(ts)
        result = book_metrics(book) if pd.Timestamp(book['timestamp']) == stamp else 'timestamp_mismatch'
        if isinstance(result, str):
            excluded[result] += 1
            records.append({'timestamp': stamp, 'usable': False})
            previous = {}
            continue
        metrics, wallets, sizes, ranked, mid, skipped = result
        orders_skipped.update(skipped)
        overall.update(sizes[50])
        seen_any.update(wallets)
        seen_near.update(sizes[50].keys())
        overlaps = {}
        for band in BANDS:
            # Retention needs ten ranked wallets in both snapshots of a pair.
            current = set(ranked[band][:10])
            if len(current) < 10:
                previous.pop(band, None)
                continue
            if band in previous:
                overlaps[f'top10_overlap_{band}bps'] = len(current & previous[band])
            previous[band] = current
        records.append({'timestamp': stamp, 'usable': True, **metrics, **overlaps})
        if abs(ts - middle) < candidate_distance and sizes[50]:
            candidate_distance = abs(ts - middle)
            top5 = ranked[50][:5]
            band_total = sum(sizes[50].values())
            top5_size = sum(sizes[50][w] for w in top5)
            chart_book = (stamp, mid, *depth_by_price(book, mid, set(top5)))
            chart_stats = {'timestamp': str(stamp), 'mid': mid, 'resting_size_50bps': band_total,
                           'top5_size_50bps': top5_size, 'top5_share_pct': 100 * top5_size / band_total}
        if len(records) % 20 == 0:
            print(f'{len(records)} of {len(slots)} snapshots processed', flush=True)

    # Rank is a pseudonym within one report, not a persistent wallet ID.
    top15 = wallet_rank(overall)[:15]
    ranked_wallets = [
        {'wallet': f'Wallet {i}', 'summed_resting_size': overall[wallet],
         'snapshots_present_in_book': seen_any[wallet], 'snapshots_within_50bps': seen_near[wallet]}
        for i, wallet in enumerate(top15, 1)
    ]
    all_size = sum(overall.values())
    top_size = sum(overall[w] for w in top15)
    pooled = {'all_wallets_summed_size_50bps': all_size, 'ranked_wallets_summed_size_50bps': top_size,
              'ranked_wallets': len(top15), 'distinct_wallets_within_50bps': len(overall),
              'ranked_wallets_share_pct': 100 * top_size / all_size if all_size else None}
    chart_stats = chart_stats if chart_book else None
    return pd.DataFrame(records), ranked_wallets, chart_book, {
        'excluded_by_reason': dict(excluded), 'orders_without_valid_wallet_by_reason': dict(orders_skipped),
        'pooled_within_50bps': pooled, 'depth_chart_snapshot': chart_stats}


def describe(values):
    clean = values.dropna()
    if clean.empty:
        return {'min': None, 'p10': None, 'p50': None, 'p90': None, 'max': None}
    return {'min': float(clean.min()), 'p10': float(clean.quantile(.1)),
            'p50': float(clean.median()), 'p90': float(clean.quantile(.9)), 'max': float(clean.max())}


def summarize(frame):
    bands = {}
    for band in BANDS:
        overlap = frame.get(f'top10_overlap_{band}bps', pd.Series(dtype=float))
        shares = {str(top): describe(frame[f'top{top}_{band}bps_pct']) for top in TOP}
        bands[str(band)] = {
            'resting_size': describe(frame[f'resting_size_{band}bps']),
            'top_wallet_share_pct': shares, 'adjacent_snapshot_pairs': int(overlap.count()),
            'ranked_wallets': describe(frame[f'ranked_wallets_{band}bps']),
            'top10_overlap_count': describe(overlap),
        }
    return {'usable_snapshots': int(frame['usable'].sum()),
            'unusable_snapshots': int((~frame['usable']).sum()),
            'orders_per_snapshot': describe(frame['orders']),
            'wallets_per_snapshot': describe(frame['wallets']), 'bands_bps': bands}


def make_charts(frame, wallets, example, symbol, start, end, output):
    plt = oxa.style()
    source = (f'{utc(start):%Y-%m-%d} through {utc(end - 1):%Y-%m-%d} UTC'
              '  |  Data: 0xArchive, Hyperliquid L4.')
    fig, ax = plt.subplots(figsize=(10, 4.5))
    for band, color, ls in ((10, oxa.GREEN, '-'), (50, oxa.AMBER, '--')):
        ax.plot(frame['timestamp'], frame[f'top10_{band}bps_pct'], label=f'Within {band} bps',
                color=color, ls=ls, linewidth=1.5)
    ax.set_title(f'Hyperliquid {symbol}: top 10 wallets’ share of near-mid orders by size')
    ax.set_ylabel('Share of resting size (%)')
    ax.set_ylim(bottom=0, top=100)
    ax.set_xlim(utc(start), utc(end))
    ax.legend(loc='upper left', bbox_to_anchor=(1.01, 1))
    oxa.thousands(ax)
    oxa.date_axis(ax)
    oxa.source_note(fig, source)
    fig.tight_layout()
    fig.savefig(output / 'top10_wallet_share.png')
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 6.6))
    ax.barh([row['wallet'] for row in wallets], [row['summed_resting_size'] for row in wallets],
            color=oxa.GREEN)
    ax.invert_yaxis()
    count = '15 largest wallets' if len(wallets) == 15 else f'Largest wallets (up to 15, {len(wallets)} found)'
    ax.set_title(f'Hyperliquid {symbol}: {count} by resting size within 50 bps')
    ax.set_xlabel(f'Snapshot sizes summed across the window ({symbol})')
    ax.grid(False, axis='y')
    ax.grid(True, axis='x')
    ax.set_axisbelow(True)
    oxa.thousands(ax, axis='x')
    oxa.source_note(fig, f'{source}\nEach bar sums sizes sampled across snapshots; it is not traded volume.')
    fig.tight_layout()
    fig.savefig(output / 'wallet_rank_near_mid.png')
    plt.close(fig)

    stamp, mid, edges, top, others = example
    fig, ax = plt.subplots(figsize=(10, 4.5))
    widths = np.diff(edges)
    ax.bar(edges[:-1], others, width=widths, align='edge', color=oxa.MUTED, label='Everyone else')
    ax.bar(edges[:-1], top, bottom=others, width=widths, align='edge', color=oxa.GREEN,
           label='Top 5 wallets')
    ax.axvline(mid, color=oxa.INK, linewidth=1, linestyle=':', label='Mid')
    ax.set_title(f'Hyperliquid {symbol}: resting size by price at {stamp:%b %d %H:%M} UTC')
    ax.set_xlabel('Resting order price (USD)')
    ax.set_ylabel(f'Order size per 2 bps bucket ({symbol})')
    ax.set_xlim(edges[0], edges[-1])
    ax.legend(loc='upper left', bbox_to_anchor=(1.01, 1))
    oxa.thousands(ax)
    oxa.thousands(ax, axis='x')
    oxa.source_note(fig, f'{stamp:%Y-%m-%d %H:%M} UTC  |  Data: 0xArchive, Hyperliquid L4.\n'
                         'Top 5 ranked by combined bid and ask size within 50 bps of this snapshot’s mid.')
    fig.tight_layout()
    fig.savefig(output / 'snapshot_depth_by_price.png')
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--symbol', default='BTC', help='Hyperliquid core perp symbol')
    parser.add_argument('--days', type=int, help='1 to 30 whole UTC days (default 29)')
    parser.add_argument('--every-hours', type=int, help='hours between snapshots (default 6)')
    parser.add_argument('--end', help='UTC end date, YYYY-MM-DD, exclusive (default: today at 00:00 UTC)')
    parser.add_argument('--at', help='Print one wallet-grouped book to the terminal, YYYY-MM-DD HH:MM in UTC')
    args = parser.parse_args()
    if args.at is not None and (args.days is not None or args.every_hours is not None or args.end is not None):
        parser.error('--at prints one book; do not combine it with --days, --every-hours or --end')
    args.days = 29 if args.days is None else args.days
    args.every_hours = 6 if args.every_hours is None else args.every_hours
    if args.at is not None:
        try:
            stamp = datetime.strptime(args.at, '%Y-%m-%d %H:%M').replace(tzinfo=timezone.utc)
        except ValueError:
            parser.error('--at must be YYYY-MM-DD HH:MM in UTC')
        if stamp > datetime.now(timezone.utc):
            parser.error('--at is in the future; pick a past UTC time')
        client = oxa.Client()
        book = get_book(client, args.symbol, int(stamp.timestamp() * 1000))
        if pd.Timestamp(book['timestamp']) != pd.Timestamp(stamp):
            print(f"Note: returned book time {book['timestamp']} differs from the requested time.")
        print_wallet_book(book, stamp)
        print(client.receipt())
        return
    if not 1 <= args.days <= 30 or args.every_hours < 1:
        parser.error('--days must be 1 to 30 and --every-hours must be positive')
    start, end = oxa.window(args.days, args.end)
    slots = range(start, end, args.every_hours * HOUR_MS)
    if len(slots) * CREDITS_PER_SNAPSHOT > MAX_CREDITS:
        parser.error('The schedule estimate exceeds 2,500 credits at 20 per snapshot. '
                     'Increase --every-hours or reduce --days.')

    client = oxa.Client()
    frame, wallets, example, extra = collect(client, args.symbol, slots)
    if example is None:
        raise SystemExit(f'No usable snapshots with near-mid liquidity. {client.receipt()}')
    frame.to_csv(Path('data') / 'snapshots.csv', index=False)
    summary = {'venue': 'hyperliquid', 'market': args.symbol, 'size_unit': args.symbol,
               'window': [oxa.iso(start), oxa.iso(end)], 'every_hours': args.every_hours,
               'scheduled_snapshots': len(slots), **summarize(frame),
               'excluded_by_reason': extra['excluded_by_reason'],
               'orders_without_valid_wallet_by_reason': extra['orders_without_valid_wallet_by_reason'],
               'wallet_rank_within_50bps': wallets, 'pooled_within_50bps': extra['pooled_within_50bps'],
               'depth_chart_snapshot': extra['depth_chart_snapshot'], 'usage': client.receipt()}
    output = Path('output')
    output.mkdir(exist_ok=True)
    make_charts(frame, wallets, example, args.symbol, start, end, output)
    (output / 'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False) + '\n')
    print(client.receipt())


if __name__ == '__main__':
    main()
