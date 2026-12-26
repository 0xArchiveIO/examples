"""Export whole UTC days of Hyperliquid 1m candles to a Passivbot source directory."""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from oxa import Archive, timestamp, venue_hours

MINUTE, HOUR, DAY = 60_000, 3_600_000, 86_400_000
# Fills that did not trade against the order book, so no candle counts them.
OFF_BOOK = ('Net Child Vaults', 'Auto-Deleveraging', 'Settlement', 'Liquidated ')
MARK = '0xArchive export_candles.py'  # An export only ever replaces a folder with this in gaps.json.
COINS = ('BTC', 'ETH', 'SOL', 'HYPE')
COIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_]*')
DTYPE = np.dtype([('ts', '<i8'), *[(k, '<f8') for k in ('o', 'h', 'l', 'c', 'bv')]])


def midnight(value):
    day = date.fromisoformat(value)
    if day.isoformat() != value:
        raise ValueError('Use dates in YYYY-MM-DD format.')
    return (day - date(1970, 1, 1)).days * DAY


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def observed(client, coin, start, end, counts):
    span = 9_999 * MINUTE  # Keep each candle request below its page limit.
    previous = start - MINUTE
    for left in range(start, end, span):
        right = min(left + span, end)
        for row in client.rows('candles', coin, left, right, interval='1m'):
            stamp = timestamp(row['timestamp'])
            if not left <= stamp < right or stamp % MINUTE or stamp <= previous:
                raise ValueError(f'{coin}: candles must be in range and strictly increasing on minute boundaries.')
            previous = stamp
            op, high, low, close, volume = (float(row[k]) for k in ('open', 'high', 'low', 'close', 'volume'))
            if (not all(map(math.isfinite, (op, high, low, close, volume)))
                    or not 0 < low <= min(op, close) <= max(op, close) <= high or volume < 0):
                raise ValueError(f'{coin} at {utc(stamp)}: invalid OHLCV.')
            counts[stamp - stamp % HOUR] += row['trade_count']
            yield stamp, op, high, low, close, volume


def check_idle(client, coin, minute, until):
    """One request per unbroken stretch without candles. Stops if an order book trade is missing its candle."""
    fills, off_book = defaultdict(list), set()
    # Include the opening millisecond even if the trades route excludes start.
    for row in client.rows('trades', coin, minute - 1, until):
        stamp = timestamp(row['timestamp'])
        if row.get('symbol', row.get('coin')) != coin or not minute - 1 <= stamp < until:
            raise ValueError(f'{coin} at {utc(minute)}: unexpected trade in the gap check.')
        if stamp >= minute:
            fills[row['trade_id']].append(stamp)
            if row['direction'].startswith(OFF_BOOK):
                off_book.add(row['trade_id'])
    fills = {i: stamps for i, stamps in fills.items() if i not in off_book}
    for stamps in fills.values():
        if len(stamps) > 1:
            raise ValueError(f'{coin} at {utc(stamps[0])}: candle missing, trades exist.')
    if fills:
        print(f'{coin} from {utc(minute):%Y-%m-%d %H:%M} UTC: trades with only one side on record: {len(fills)}. No candle, treated as empty.')


def write_coin(client, stage, coin, start, end, leave_gaps):
    counts = Counter()
    candles = list(observed(client, coin, start, end, counts))
    if not candles:
        raise ValueError(f'{coin}: no candles in these dates.')
    last = candles[-1][0]
    if end - last - MINUTE > DAY:  # Passivbot reads a long missing tail as a delisting; do not hide one.
        whole = (last + MINUTE) // DAY * DAY  # midnight after the last complete day
        raise ValueError(f'{coin}: no trades after {utc(last):%Y-%m-%d %H:%M} UTC, so it may be delisted. '
                         + (f'Use --end {utc(whole).date()} or leave it out.' if whole > start else 'Leave it out.'))
    source = iter(candles)
    # An hour is consistent when Hyperliquid's trade count equals the sum of ours.
    consistent = {hour for hour, n in venue_hours(coin, start, end).items() if n == counts[hour]}
    row, close, count, checked = next(source, None), None, 0, start
    gaps = []
    folder = stage / 'hyperliquid' / '1m' / coin
    folder.mkdir(parents=True)
    for day in range(start, end, DAY):
        rows = []
        for minute in range(day, day + DAY, MINUTE):
            if row is not None and row[0] == minute:
                rows.append(row)
                close, row = row[4], next(source, None)
                continue
            if minute >= checked:
                checked = row[0] if row is not None else end
                if any(hour not in consistent for hour in range(minute - minute % HOUR, checked, HOUR)):
                    check_idle(client, coin, minute, checked)
            if close is None:
                action = 'no previous close'
            elif leave_gaps:
                action = 'left gap'
            else:
                rows.append((minute, close, close, close, close, 0.0))
                action = 'written'
            gaps.append(dict(utc=utc(minute).isoformat(), timestamp_ms=minute, action=action))
        if rows:  # Passivbot rejects empty shards.
            np.savez_compressed(folder / f'{utc(day).date()}.npz', candles=np.array(rows, dtype=DTYPE))
        count += len(rows)
    return count, gaps


def export(client, coins, start, end, out, *, leave_gaps=False):
    if not coins or len(set(coins)) != len(coins) or any(not COIN.fullmatch(c) for c in coins):
        raise ValueError('Use distinct Hyperliquid core perpetual coins, e.g. BTC ETH.')
    if start >= end or start % DAY or end % DAY:
        raise ValueError('Choose an increasing range of whole UTC days.')
    out = out.absolute()
    if out.is_symlink() or (out.exists() and not out.is_dir()):
        raise ValueError('--out must be a folder.')
    found = {p.name for p in out.iterdir()} if out.exists() else set()
    if found and (found != {'hyperliquid', 'gaps.json'}
                  or f'"created_by": "{MARK}"' not in (out / 'gaps.json').read_text(encoding='utf-8')):
        raise ValueError(f'{out} holds other files, and an export replaces the whole folder. Choose a new --out.')
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.passivbot-', dir=out.parent) as temp:
        stage, backup = Path(temp) / 'new', Path(temp) / 'previous'
        results = {c: write_coin(client, stage, c, start, end, leave_gaps) for c in coins}
        report = dict(created_by=MARK, start=utc(start).isoformat(), end_exclusive=utc(end).isoformat(),
                      leave_gaps=leave_gaps, coins={c: gaps for c, (_, gaps) in results.items()})
        (stage / 'gaps.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        try:
            if out.exists():
                out.rename(backup)
            stage.rename(out)
        except BaseException:
            if backup.exists() and not out.exists():
                backup.rename(out)
            raise
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--coins', nargs='+', default=COINS)
    window = parser.add_mutually_exclusive_group()
    window.add_argument('--days', type=int, help='whole UTC days (default: 29)')
    window.add_argument('--start', help='first day, YYYY-MM-DD UTC')
    parser.add_argument('--end', help='excluded day, YYYY-MM-DD UTC (default: today)')
    parser.add_argument('--out', type=Path, default=Path('data'), help='dedicated output directory (default: data)')
    parser.add_argument('--leave-gaps', action='store_true', help='check idle minutes but leave them absent')
    args = parser.parse_args()
    try:
        today = midnight(datetime.now(timezone.utc).date().isoformat())
        end = midnight(args.end) if args.end else today
        start = midnight(args.start) if args.start else end - (29 if args.days is None else args.days) * DAY
        if not 0 <= start < end <= today:
            raise ValueError('Choose an increasing range ending no later than today 00:00 UTC.')
        client = Archive()
        results = export(client, args.coins, start, end, args.out, leave_gaps=args.leave_gaps)
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
        parser.exit(1, 'Unexpected 0xArchive response.\n')
    except (ValueError, OSError) as exc:
        parser.exit(1, f'{exc}\n')
    for coin, (count, gaps) in results.items():
        written = sum(g['action'] == 'written' for g in gaps)
        leading = sum(g['action'] == 'no previous close' for g in gaps)
        print(f'{coin}: {count:,} candles, {written:,} idle minutes written, {len(gaps)-written:,} left absent'
              + (f' ({leading:,} without a previous close)' if leading else ''))
    print(f'Estimated credits: {client.credits:,} (one per page fetched).')


if __name__ == '__main__':
    main()
