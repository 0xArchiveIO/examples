"""Download Hyperliquid perp candles, sampled marks and settled hourly rates."""
import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from itertools import groupby
import json
from math import isfinite
from pathlib import Path
import re
import sys

from oxa import Archive, venue
from oxarchive_loader import DATA

HOUR = 3_600_000
DAY = 24 * HOUR


def ms(ts):
    dt = datetime.fromisoformat(ts)
    if dt.utcoffset() is None:
        raise ValueError('Expected a timestamp with UTC offset')
    return (dt - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


def iso(t):
    return datetime.fromtimestamp(t / 1000, timezone.utc).isoformat()


def grid(rows, start, end, step, label):
    missing = set(range(start, end, step)) - rows.keys()
    if missing:
        raise ValueError(f'{label}: missing {len(missing)} interval(s), first at {iso(min(missing))}')


def candle_rows(rows, start, end, step):
    candles = {}
    for r in rows:
        t = ms(r['timestamp'])
        if t in candles or t % step or not start <= t < end:
            raise ValueError('Duplicate, misaligned or out-of-window candle')
        prices = {k: float(r[k]) for k in ('open', 'high', 'low', 'close')}
        if not all(isfinite(p) for p in prices.values()):
            raise ValueError('Non-finite candle price')
        o, h, l, c = prices.values()
        v, q = float(r['volume']), Decimal(str(r['quote_volume']))
        if not (0 < l <= min(o, c) <= max(o, c) <= h < float('inf') and isfinite(v) and v >= 0
                and q.is_finite() and q >= 0):
            raise ValueError('Invalid candle prices or volume')
        candles[t] = dict(prices, volume=v, quote_volume=q, execution_open=o)
    return candles


def sampled_marks(coin, rows, start, end):
    samples = {}
    for r in rows:
        t, mark, oracle = ms(r['timestamp']), float(r['mark_price']), float(r['oracle_price'])
        if r['coin'] != coin or r['symbol'] != coin or t in samples or not start <= t < end:
            raise ValueError('Wrong coin, duplicate or out-of-window mark sample')
        if not (0 < mark < float('inf') and 0 < oracle < float('inf')):
            raise ValueError('Invalid mark or oracle price')
        samples[t] = mark, oracle
    result = {}
    for hour, group in groupby(sorted(samples), key=lambda t: t // HOUR * HOUR):
        times = list(group)
        if times[0] - hour > 10 * 60_000:
            raise ValueError(f'{coin}: no mark price in the first 10 minutes of {iso(hour)}')
        prices = [samples[t][0] for t in times]
        result[hour] = dict(mark_open=prices[0], mark_high=max(prices), mark_low=min(prices),
                            mark_close=prices[-1], oracle_first=samples[times[0]][1],
                            mark_sample_count=len(times), mark_first_offset_ms=times[0]-hour,
                            mark_last_offset_ms=times[-1]-hour)
    grid(result, start, end, HOUR, f'{coin} mark samples')
    return result


def settlements(coin, start, end):
    out = {}
    # 480 settlements per request, below Hyperliquid's 500-row ceiling.
    for begin in range(start, end, 20 * DAY):
        stop = min(begin + 20 * DAY, end)
        for r in venue(type='fundingHistory', coin=coin, startTime=begin, endTime=stop-1):
            t, rate = r['time'], Decimal(r['fundingRate'])
            hour = t // HOUR * HOUR
            if r['coin'] != coin or type(t) is not int or not begin <= t < stop or hour in out or not rate.is_finite():
                raise ValueError(f'{coin}: invalid or duplicate native settlement')
            out[hour] = t, rate
    grid(out, start, end, HOUR, f'{coin} native settlements')
    return out


def maintenance(asset, tables):
    table, max_leverage = asset['marginTableId'], asset['maxLeverage']
    tiers = ([dict(lowerBound='0', maxLeverage=table)] if table < 50 else tables[table]['marginTiers'])
    lower = [Decimal(t['lowerBound']) for t in tiers]
    rates = [Decimal(1) / (2 * t['maxLeverage']) for t in tiers]
    if not lower or lower[0] != 0 or rates[0] != Decimal(1)/(2*max_leverage):
        raise ValueError('Invalid first maintenance tier')
    deduction, brackets = Decimal(0), []
    for i, rate in enumerate(rates):
        if i:
            if lower[i] <= lower[i-1] or rate <= rates[i-1]:
                raise ValueError('Unordered maintenance tiers')
            deduction += lower[i] * (rate-rates[i-1])
        cap = float(lower[i+1]) if i+1 < len(lower) else sys.float_info.max
        brackets.append(dict(bracket_tier=i+1, notional_cap=cap, maintenance_rate=float(rate),
                             cumulative_maintenance_amount=float(deduction)))
    text = json.dumps(brackets, sort_keys=True, separators=(',', ':'))
    return text, f'hl-meta-{table}-' + sha256(text.encode()).hexdigest()


def rank(archive, assets, start, end):
    """Rank the core perps in today's metadata by summed daily quote volume."""
    volumes = []
    for coin in sorted(assets):
        bars = candle_rows(archive.rows('candles', coin, start, end, interval='1d'), start, end, DAY)
        missing = [t for t in range(start, end, DAY) if t not in bars]
        if missing:  # fine before listing or after delisting, when Hyperliquid has no candle either
            native = venue(type='candleSnapshot', req=dict(
                coin=coin, interval='1d', startTime=missing[0], endTime=missing[-1] + DAY - 1))
            gaps = {r['t'] for r in native if float(r['v']) > 0} & set(missing)
            if gaps:
                raise ValueError(f'{coin}: traded on {iso(min(gaps))[:10]} but has no daily candle, so the ranking would be wrong')
        total = sum((b['quote_volume'] for b in bars.values()), Decimal(0))
        volumes.append(dict(coin=coin, candle_days=len(bars), quote_volume_usd=str(total)))
    if len(volumes) < 10:
        raise ValueError('Expected at least ten core markets to rank')
    return sorted(volumes, key=lambda r: (-Decimal(r['quote_volume_usd']), r['coin']))


def save_coin(path, archive, coin, start, end, brackets, asof):
    import pandas as pd

    settled = settlements(coin, start, end)
    check = settlements(coin, end-DAY, end)
    if any(settled[t] != val for t, val in check.items()):
        raise ValueError(f'{coin}: repeat native funding query disagrees')
    candles = candle_rows(archive.rows('candles', coin, start, end, interval='1h'), start, end, HOUR)
    grid(candles, start, end, HOUR, f'{coin} candles')
    marks = sampled_marks(coin, archive.rows('openinterest', coin, start, end), start, end)
    text, version = brackets
    rows = []
    for t in range(start, end, HOUR):
        native, rate = settled[t]
        rows.append(dict(coin=coin, **candles[t], **marks[t], funding_rate=float(rate),
                         funding_rate_native=str(rate), funding_native_time_ms=native,
                         maintenance_brackets=text, maintenance_bracket_version=version))
    frame = pd.DataFrame(rows, index=pd.date_range(iso(start), periods=len(rows), freq='h', name='trade_date').tz_localize(None))
    frame['funding_settlement_time'] = frame.index
    frame.attrs.update(window=[iso(start), iso(end)], meta_fetched_at_utc=asof, native_day_recheck_hours=len(check))
    tmp = path.with_suffix('.tmp')
    frame.to_parquet(tmp, engine='pyarrow')
    pd.testing.assert_frame_equal(frame, pd.read_parquet(tmp, engine='pyarrow'), check_exact=True)
    tmp.replace(path)
    counts = frame.mark_sample_count
    print(f'{coin}: {len(frame)} hours; {counts.sum():,} marks ({counts.min()} to {counts.max()} an hour); 24/24 rate checks')


def download(args, archive):
    today = datetime.now(timezone.utc).date()
    if not 1 <= args.days <= 29 or (args.end and args.end > today):
        raise ValueError('Use 1 to 29 full UTC days ending no later than today')
    end = ms((args.end or today).isoformat() + 'T00:00:00+00:00')
    start = end - args.days * DAY
    meta, asof = venue(type='meta'), datetime.now(timezone.utc).isoformat()
    assets = {a['name']: a for a in meta['universe']}
    if (meta['collateralToken'] != 0 or len({c.upper() for c in assets}) != len(meta['universe'])
            or any(not re.fullmatch(r'[A-Za-z0-9]+', c) for c in assets)):
        raise ValueError('Unexpected Hyperliquid core market metadata')
    selected = args.coins or ['BTC']
    if len(set(selected)) != len(selected) or set(selected) - assets.keys():
        raise ValueError('Supply distinct core coin names with exact case, e.g. BTC ETH kPEPE')
    args.data.mkdir(exist_ok=True, parents=True)
    if args.top_ten:
        ranking = rank(archive, assets, start, end)
        selected = [r['coin'] for r in ranking[:10]]
    tables = dict(meta['marginTables'])
    for coin in selected:
        save_coin(args.data / f'{coin.upper()}.parquet', archive, coin, start, end, maintenance(assets[coin], tables), asof)
    if args.top_ten:
        (args.data/'ranking.json').write_text(json.dumps(dict(start=iso(start), end=iso(end), markets=ranking), indent=2), encoding='utf-8')
    print(f'Saved to {args.data}. {len(archive.pages)} credits.')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    group = ap.add_mutually_exclusive_group()
    group.add_argument('--coins', nargs='+', help='Exact Hyperliquid coin names; default BTC')
    group.add_argument('--top-ten', action='store_true', help='Rank core perps by window quote volume and download the top ten')
    ap.add_argument('--days', type=int, default=29)
    ap.add_argument('--end', type=date.fromisoformat, help='Exclusive UTC date; default today UTC')
    ap.add_argument('--data', type=Path, default=DATA, help='Folder for the Parquet files; default %(default)s')
    args = ap.parse_args()
    try:
        download(args, Archive())
    except (KeyError, OSError, RuntimeError, ValueError) as e:
        ap.exit(1, f'Download stopped: {e}\n')


if __name__ == '__main__':
    main()
