"""Load both venues' books on the same UTC seconds and price equal sizes against them."""
from dataclasses import dataclass
from math import isfinite

import oxa

MARKETS = ('BTC', 'ETH', 'SOL', 'HYPE')
SIZES = (1000, 10000, 100000)
DIRECTIONS = ('sell_hyperliquid', 'sell_lighter')
SECOND = 1000
MAX_AGE = 1000
DEPTH = {'BTC': 48, 'ETH': 48, 'SOL': 64, 'HYPE': 96}
HL, LT = 'hyperliquid', 'lighter'


@dataclass(frozen=True, slots=True)
class Book:
    mid: float
    bids: tuple
    asks: tuple


def book(bids, asks):
    """Check the price order and keep only the levels the largest size can reach."""
    bids, asks = iter(bids), iter(asks)
    bid, ask = next(bids, None), next(asks, None)
    if not bid or not ask:
        return None
    if not all(isfinite(x) and x > 0 for x in (*bid, *ask)):
        return None
    if bid[0] >= ask[0]:
        return 'crossed'
    mid = (bid[0] + ask[0]) / 2

    def side(first, levels, sign):
        out, size, previous = [first], first[1], first[0]
        if not (isfinite(previous) and isfinite(size) and previous > 0 and size > 0):
            raise ValueError('bad best level')
        if size * mid < 2 * SIZES[-1]:
            for price, qty in levels:
                if not (0 < price < float('inf') and 0 < qty < float('inf') and sign * (price - previous) > 0):
                    raise ValueError('unordered or invalid levels')
                out.append((price, qty))
                size += qty
                previous = price
                if size * mid >= 2 * SIZES[-1]:
                    break
        return tuple(out)

    try:
        return Book(mid, side(bid, bids, -1), side(ask, asks, 1))
    except ValueError:
        return None


def parse(row):
    def side(name):
        return ((float(r['px']), float(r['sz'])) for r in row[name])
    try:
        return book(side('bids'), side('asks'))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def walk(levels, size):
    """Quote notional for equal base size; None means insufficient served depth."""
    left, value = size, 0.0
    for price, available in levels:
        take = min(left, available)
        value += take * price
        left -= take
        if left <= size * 1e-12:
            return value
    return None


def snapshots(client, venue, coin, a, b):
    path = f'/v1/{venue}/orderbook/{coin}/history'
    params = {'source': 'node', 'depth': 20} if venue == HL else {'granularity': '1s', 'depth': DEPTH[coin]}
    # Native Hyperliquid starts exclusive. Lighter's 1s lattice rounds the start;
    # filter out the previous second if the server also includes it.
    params.update(start=a - 1, end=b - 1, limit=1000)
    data, previous = {}, None
    for rows in client.pages(path, params):
        for row in rows:
            t = oxa.ms(row['timestamp'])
            if venue == HL and row.get('source') != 'node':
                raise ValueError('Unexpected Hyperliquid book source')
            if row['symbol'] != coin or t < a - 1000 or t >= b or t % (500 if venue == HL else SECOND):
                raise ValueError(f'Unexpected {venue} symbol or grid timestamp: {oxa.iso(t)} in {oxa.iso(a)} to {oxa.iso(b)}')
            if previous is not None and t <= previous:
                raise ValueError(f'Duplicate or reversed {venue} grid timestamp')
            previous = t
            if t < a or t % SECOND:
                continue
            update = row.get('last_update_ms') if venue == LT else t
            stale = row.get('stale') or type(update) is not int or not 0 <= t - update <= MAX_AGE
            data[t] = 'stale' if stale else (parse(row) or 'invalid')
    return data


def load(client, coin, a, b, pool):
    """Fetch both venues in chunks of 1,000 seconds. Nothing is written to disk."""
    out = {HL: {}, LT: {}}
    jobs = []
    for left in range(a, b, 1000 * SECOND):
        for venue in out:
            jobs.append((venue, pool.submit(snapshots, client, venue, coin, left, min(left + 1000 * SECOND, b))))
    for venue, job in jobs:
        out[venue].update(job.result())
    return out


def fill_pair(hl, lt, sizes=SIZES):
    """Output signed mid difference and actual quote notionals for each side at each size."""
    if not isinstance(hl, Book) or not isinstance(lt, Book):
        return (hl if isinstance(hl, str) else 'ok', lt if isinstance(lt, str) else 'ok'), None, None
    mid = (hl.mid + lt.mid) / 2
    basis = 10000 * (hl.mid - lt.mid) / mid
    fills = []
    for size in sizes:
        q = size / mid
        fills.append(tuple(walk(levels, q) for levels in (hl.bids, hl.asks, lt.bids, lt.asks)))
    return ('ok', 'ok'), basis, fills


def pairs(data, a, b, shift=0, sizes=SIZES):
    """Positive shift makes Lighter look later: Lighter[T - shift] joins HL[T]."""
    return [fill_pair(data[HL].get(t, 'missing'), data[LT].get(t - shift, 'missing'), sizes)
            for t in range(a, b, SECOND)]
