"""Save Hyperliquid candles and settled funding where Freqtrade's backtester reads them."""
import argparse
import json
import os
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from itertools import groupby
from math import isfinite
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd
from pyarrow import Table, feather

from oxa import DAY, HOUR, Archive, timestamp, venue, venue_hours

OHLCV = ['date', 'open', 'high', 'low', 'close', 'volume']
STEPS = {'1m': HOUR // 60, '5m': HOUR // 12, '15m': HOUR // 4, '30m': HOUR // 2, '1h': HOUR, '4h': 4 * HOUR, '1d': DAY}
# Fills that did not trade against the order book, so no candle counts them.
OFF_BOOK = ('Net Child Vaults', 'Auto-Deleveraging', 'Settlement', 'Liquidated ')
OWNER = b'0xarchive.window'  # Marks files this script wrote, with the dates they cover.


def utc(ms):
    return f'{datetime.fromtimestamp(ms / 1000, timezone.utc):%Y-%m-%d %H:%M} UTC'


def frame(rows, columns):
    df = pd.DataFrame(rows, columns=columns, dtype='float64')
    df['date'] = pd.to_datetime(df['date'], unit='ms', utc=True).dt.as_unit('ms')
    return df


def markets(pairs):
    """Freqtrade pair name to Hyperliquid coin, keeping case: KPEPE/USDC:USDC is kPEPE."""
    known = {f"{m['name'].upper()}/USDC:USDC": m['name'] for m in venue(type='meta')['universe'] if not m.get('isDelisted')}
    for pair in pairs:
        if pair not in known:
            raise ValueError(f'{pair} is not a core perp on Hyperliquid. Use names like BTC/USDC:USDC or KPEPE/USDC:USDC.')
    return {pair: known[pair] for pair in dict.fromkeys(pairs)}


def candles(archive, coin, tf, start, end):
    step, bars, counts = STEPS[tf], {}, Counter()
    for r in archive.rows('candles', coin, start, end, interval=tf):
        t = timestamp(r['timestamp'])
        o, h, l, c, v = values = tuple(float(r[k]) for k in OHLCV[1:])
        if (t % step or not start <= t < end or t in bars or not all(map(isfinite, values))
                or not 0 < l <= min(o, c) <= max(o, c) <= h or v < 0):
            raise ValueError(f'{coin}: invalid {tf} candle at {utc(t)}.')
        bars[t] = (t, *values)
        counts[t - t % HOUR] += r['trade_count']
    if not bars:
        raise ValueError(f'{coin}: no {tf} candles in these dates.')
    # Freqtrade fills a missing candle with the last close, so make sure nothing traded there.
    gaps = [t for t in range(start, end, step) if t not in bars]
    native = venue_hours(coin, start, end) if gaps and step <= HOUR else {}
    unsure = [t for t in gaps if native.get(t - t % HOUR) != counts[t - t % HOUR]]
    for _, run in groupby(enumerate(unsure), lambda pair: pair[1] - pair[0] * step):
        times = [t for _, t in run]
        fills = defaultdict(list)
        for r in archive.rows('trades', coin, times[0] - 1, times[-1] + step):
            if timestamp(r['timestamp']) >= times[0]:
                fills[r['trade_id']].append(r)
        book = [f for f in fills.values() if not any(r['direction'].startswith(OFF_BOOK) for r in f)]
        if any(len(f) > 1 for f in book):
            raise ValueError(f'{coin}: trades exist after {utc(times[0])} but the {tf} candle is missing.')
        if book:
            print(f'{coin} {tf} from {utc(times[0])}: trades with only one side on record: {len(book)}. No candle, treated as empty.')
    return frame([bars[t] for t in sorted(bars)], OHLCV), len(gaps)


def funding(coin, start, end):
    """The rate Hyperliquid settled each hour, from its own public API."""
    rates = {}
    for left in range(start, end, 20 * DAY):  # 480 hours, below the 500-row limit
        for r in venue(type='fundingHistory', coin=coin, startTime=left, endTime=min(left + 20 * DAY, end) - 1):
            hour, rate = r['time'] - r['time'] % HOUR, float(r['fundingRate'])
            if hour in rates or not isfinite(rate):
                raise ValueError(f'{coin}: unexpected funding rate at {utc(hour)}.')
            rates[hour] = rate
    # Freqtrade charges nothing for a missing hour and doesn't say so. New coins have none before their listing.
    first = end
    while first > start and first - HOUR in rates:
        first -= HOUR
    if first == end:
        raise ValueError(f'{coin}: Hyperliquid has no funding rate for {utc(end - HOUR)}. Choose other dates.')
    if first > start:
        days = (end - first) // DAY
        raise ValueError(f'{coin}: Hyperliquid has a funding rate for every hour only from {utc(first)}. '
                         + (f'Use --days {days} or fewer.' if days else 'Choose other dates.'))
    return frame(sorted(rates.items()), ['date', 'funding_rate'])


def stage(dest, new, df, start, end):
    """Write `new`, keeping rows outside this window from an earlier download."""
    if dest.exists():
        table = feather.read_table(dest)
        window = (table.schema.metadata or {}).get(OWNER)
        if window is None:
            raise ValueError(f'{dest} was not written by this script. Move it away first.')
        lo, hi = json.loads(window)
        if hi < start or end < lo:
            raise ValueError(f'{dest.name} covers {utc(lo)} to {utc(hi)}. Choose dates that touch it, or move it away.')
        old = table.to_pandas()
        t = old['date'].astype('int64')
        df = pd.concat([old[t < start], df, old[t >= end]], ignore_index=True)
        start, end = min(lo, start), max(hi, end)
    table = Table.from_pandas(df, preserve_index=False)
    table = table.replace_schema_metadata({**table.schema.metadata, OWNER: json.dumps([start, end]).encode()})
    feather.write_feather(table, new, compression='lz4', compression_level=9)


def download(archive, userdir, pairs, timeframes, start, end):
    dest = userdir / 'data' / 'hyperliquid' / 'futures'
    files = {}
    for pair, coin in markets(pairs).items():
        name = pair.replace('/', '_').replace(':', '_')
        rates = funding(coin, start, end)  # First, because it finds a coin listed too late without using credits.
        for tf in dict.fromkeys([*timeframes, '1h']):  # Freqtrade prices funding from the 1h candles.
            files[f'{name}-{tf}-futures.feather'], idle = candles(archive, coin, tf, start, end)
            print(f'{pair} {tf}: {len(files[f"{name}-{tf}-futures.feather"]):,} candles, {idle:,} empty intervals')
        files[f'{name}-1h-funding_rate.feather'] = rates
        print(f'{pair} funding: {len(rates):,} hourly rates')
    dest.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.0xarchive-', dir=dest) as temp:
        for name, df in files.items():
            stage(dest / name, Path(temp) / name, df, start, end)
        for name in files:
            (Path(temp) / name).replace(dest / name)
    return dest


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('userdir', type=Path, help="Freqtrade's user_data folder")
    ap.add_argument('--pairs', nargs='+', default=['BTC/USDC:USDC', 'ETH/USDC:USDC'])
    ap.add_argument('--timeframes', nargs='+', choices=STEPS, default=['5m'])
    ap.add_argument('--days', type=int, default=29, help='Full UTC days; default %(default)s')
    ap.add_argument('--end', type=date.fromisoformat, help='Day to stop before, UTC; default today')
    args = ap.parse_args()
    try:
        today = datetime.now(timezone.utc).date()
        end = ((args.end or today) - date(1970, 1, 1)).days * DAY
        if args.days < 1 or (args.end or today) > today:
            raise ValueError('Choose at least one full UTC day in the past.')
        if not args.userdir.is_dir():
            raise ValueError(f'{args.userdir} does not exist. Create it with: freqtrade create-userdir --userdir {args.userdir}')
        archive = Archive(os.getenv('OXARCHIVE_API_KEY', '').strip())
        dest = download(archive, args.userdir, args.pairs, args.timeframes, end - args.days * DAY, end)
        print(f'Saved to {dest}. Estimated credits: {archive.credits} (one per page fetched).')
    except (KeyError, TypeError, AttributeError):
        ap.exit(1, 'Unexpected response; nothing was saved.\n')
    except (ValueError, OSError) as exc:
        ap.exit(1, f'{exc}\n')


if __name__ == '__main__':
    main()
