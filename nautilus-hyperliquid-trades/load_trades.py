"""Load a completed Hyperliquid UTC day into NautilusTrader and check its bars.

    python load_trades.py
    python load_trades.py --symbol BTC --day 2026-12-23

Set OXARCHIVE_API_KEY for uncached pages. Everything it writes stays under data/.
"""
import argparse
import asyncio
import json
import re
import tempfile
from decimal import Decimal, Inexact, localcontext
from pathlib import Path

from nautilus_trader import __version__ as version
from nautilus_trader.adapters.hyperliquid import HyperliquidHttpClient
from nautilus_trader.model import AggressorSide, Price, Quantity, TradeId, TradeTick
from nautilus_trader.persistence import ParquetDataCatalog

from archive import Client, MINUTE, fetch_candles, fetch_trades
from backtest import NS, SHIFT, read_catalog, replay
from bar_check import buckets, compare, draw_boundary_chart, independent, open_close_changes
from oxa import completed_day


async def venue_instrument(symbol):
    client = HyperliquidHttpClient(timeout_secs=30)
    instruments = await client.load_instrument_definitions(include_spot=False)
    selected = [i for i in instruments if str(i.raw_symbol) == symbol]
    if len(selected) != 1:
        raise RuntimeError('No unique exact core perpetual symbol in Hyperliquid instrument definitions.')
    instrument, = selected
    if str(instrument.id) != f'{symbol}-USD-PERP.HYPERLIQUID':
        raise RuntimeError('Unexpected live NautilusTrader instrument ID.')
    return instrument


def exact_fixed(value, precision, constructor):
    if value <= 0 or value % Decimal(1).scaleb(-precision):
        raise ValueError('Trade price or size does not fit the venue instrument precision; no rounding applied.')
    result = constructor.from_str(f'{value:.{precision}f}')
    if result.precision != precision or result.as_decimal() != value:
        raise ValueError('NautilusTrader fixed-point conversion changed the source value.')
    return result


def trade_tick(trade, instrument):
    return TradeTick(instrument.id, exact_fixed(trade.price, instrument.price_precision, Price),
                     exact_fixed(trade.size, instrument.size_precision, Quantity),
                     AggressorSide.BUY if trade.side == 'B' else AggressorSide.SELL,
                     TradeId(str(trade.tid)), trade.ms * NS, trade.ms * NS)


def source_matches(trade, tick, instrument_id):
    return (tick.instrument_id == instrument_id and tick.ts_init == tick.ts_event == trade.ms * NS
            and str(tick.trade_id) == str(trade.tid) and tick.price.as_decimal() == trade.price
            and tick.size.as_decimal() == trade.size and tick.aggressor_side ==
            (AggressorSide.BUY if trade.side == 'B' else AggressorSide.SELL))


def check_catalog(path, source, live):
    instrument, read = read_catalog(path)
    if (instrument.id, instrument.price_precision, instrument.size_precision,
        instrument.price_increment, instrument.size_increment) != (
        live.id, live.price_precision, live.size_precision, live.price_increment, live.size_increment
    ):
        raise RuntimeError('Catalog instrument differs from the live definition.')
    base = sum((x.size for x in source), Decimal(0))
    receipt = dict(source_trades=len(source), read_trades=len(read), source_base_volume=format(base, 'f'),
                   read_base_volume=format(sum((x.size.as_decimal() for x in read), Decimal(0)), 'f'),
                   first_trade_equal=bool(read) and source_matches(source[0], read[0], live.id),
                   last_trade_equal=bool(read) and source_matches(source[-1], read[-1], live.id),
                   positional_trade_mismatches=sum(not source_matches(s, t, live.id) for s, t in zip(source, read)))
    receipt['passed'] = (receipt['source_trades'] == receipt['read_trades'] and
                         base == Decimal(receipt['read_base_volume']) and receipt['first_trade_equal']
                         and receipt['last_trade_equal'] and not receipt['positional_trade_mismatches'])
    if not receipt['passed']:
        raise RuntimeError(f'Catalog round-trip differs from source: {receipt}')
    return instrument, read, receipt


def build_catalog(path, source, instrument):
    # Validate every source value on both cold and warm runs. Do not append to
    # a previously written day. Check its exact contents before reusing it.
    data = [trade_tick(x, instrument) for x in source]
    if path.exists():
        del data
        return check_catalog(path, source, instrument)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.staging-', dir=path.parent) as temp:
        stage = Path(temp) / 'catalog'
        stage.mkdir(mode=0o700)
        catalog = ParquetDataCatalog(str(stage.resolve()))
        catalog.write_instruments([instrument])
        catalog.write_trades(data)
        del data, catalog
        result = check_catalog(stage, source, instrument)
        stage.rename(path)
        return result


def check_replays(instrument, ticks, source, start, end, utc_bars, candles):
    results = []
    base = sum((x.size for x in source), Decimal(0))
    for offset in (0, SHIFT):
        built, replay_result = replay(instrument, ticks, start, end, offset)
        earlier = independent(buckets(source, offset, earlier=True))
        later = independent(buckets(source, offset)) if offset else utc_bars
        boundary = replay_result['boundary_trades']
        result = dict(origin_offset_seconds=offset // 1000, bars_emitted=len(built),
                      # A bar includes its closing instant, and the download stops before `end`.
                      bars_reaching_outside_download=sum(t < start or t + MINUTE >= end for t in built),
                      expected_boundary_trades=sum((x.ms - offset) % MINUTE == 0 for x in source),
                      trades_received_in_closed_bars=sum(bar[5] for bar in built.values()),
                      emitted_base_volume=format(sum((bar[4] for bar in built.values()), Decimal(0)), 'f'),
                      vs_source_earlier=compare(built, earlier),
                      vs_source_later=compare(built, later, conventions=(earlier, later)),
                      **replay_result)
        if not offset:
            # Archive candles open on the UTC minute, so only the unshifted run is compared.
            complete = {t: v for t, v in built.items() if start <= t < end}
            result['vs_archive_utc_candles'] = compare(
                complete, candles, grid=range(start, end, MINUTE), archive_volume=True,
                conventions=(earlier, later))
        print(f'Engine report: {json.dumps(result, sort_keys=True)}', flush=True)
        failed = [name for name, ok in {
            'every trade observed once': result['observed_trades'] == len(source) == result['trades_received_in_closed_bars'],
            'trades observed in catalog order': not result['replay_order_mismatches'],
            'every trade inside a closed bar': not result['unclosed_trades'],
            'volume conserved': Decimal(result['emitted_base_volume']) == base,
            'boundary trades accounted for': (not boundary['other'] and not boundary['unassigned']
                                              and sum(boundary.values()) == result['expected_boundary_trades']),
            'bars equal the same trades bucketed (open, close]': not result['vs_source_earlier']['differences'],
        }.items() if not ok]
        if failed:
            raise RuntimeError(f'Replay check failed: {"; ".join(failed)}. No report written.')
        results.append(result)
    return results


def run(symbol, day, start, end, root, max_credits, accept_differences=False):
    instrument = asyncio.run(venue_instrument(symbol))
    print(f'Live instrument {instrument.id}: price dp={instrument.price_precision}, '
          f'size dp={instrument.size_precision}', flush=True)
    client = Client(root / 'cache' / f'{symbol}-{day}', max_credits)
    try:
        source, pairing, api_order = fetch_trades(client, symbol, start, end)
        print(f'Pairing: {json.dumps(pairing, sort_keys=True)}', flush=True)
        candles = fetch_candles(client, symbol, start, end)
    finally:
        usage = client.usage_receipt()
        print(f'Archive requests: {json.dumps(usage, sort_keys=True)}', flush=True)
        client.session.close()

    utc = independent(buckets(source))
    count = sum(b[5] for b in utc.values())
    volume = sum((b[4] for b in utc.values()), Decimal(0))
    if count != len(source) or volume != sum((x.size for x in source), Decimal(0)):
        raise RuntimeError('Independent UTC bars do not conserve the source tape.')
    api_order_changes = open_close_changes(utc, independent(buckets(api_order)))
    del api_order
    archive_comparison = compare(utc, candles, grid=range(start, end, MINUTE), archive_volume=True)
    print(f'Source vs 0xArchive candles: {json.dumps(archive_comparison, sort_keys=True)}', flush=True)
    if archive_comparison['differences'] and not accept_differences:
        raise SystemExit(f"Stopped: {archive_comparison['differences']} of 1,440 minutes differ from 0xArchive's candles, "
                         'so the download may be missing trades. No catalog written. '
                         'Use --accept-differences to load the day anyway.')

    instrument, ticks, receipt = build_catalog(root / 'catalog' / f'{symbol}-{day}', source, instrument)
    print(f'Catalog round-trip: {json.dumps(receipt, sort_keys=True)}', flush=True)
    runs = check_replays(instrument, ticks, source, start, end, utc, candles)
    report = dict(symbol=symbol, day=day, instrument=str(instrument.id), nautilus_version=version,
                  native_config=dict(interval='left-open', label='open', delay_us=0, build_empty_bars=False),
                  precision=dict(price=instrument.price_precision, size=instrument.size_precision),
                  pairing=pairing, catalog=receipt, archive_comparison=archive_comparison,
                  utc_bars_with_changed_open_or_close_in_api_order=api_order_changes, backtests=runs,
                  api=dict(pages=usage['pages'], cold_cost_credits=usage['cold_cost_credits']))
    reports = root / 'reports' / f'{symbol}-{day}'
    reports.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.report-', dir=reports) as directory:
        staging = Path(directory)
        draw_boundary_chart(report, staging / 'minute-boundary.png')
        (staging / 'summary.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
        (staging / 'minute-boundary.png').replace(reports / 'minute-boundary.png')
        (staging / 'summary.json').replace(reports / 'summary.json')
    print(f'Report: {reports}/summary.json', flush=True)
    return report


def main():
    parser = argparse.ArgumentParser(description='Load one completed UTC day of Hyperliquid trades.')
    parser.add_argument('--symbol', default='BTC', help='Exact core Hyperliquid perpetual symbol (default: BTC).')
    parser.add_argument('--day', help='Completed UTC date (YYYY-MM-DD, default: yesterday UTC).')
    parser.add_argument('--max-credits', type=int, default=5_000,
                        help='Stop before a run could use more credits than this (default: 5000).')
    parser.add_argument('--accept-differences', action='store_true',
                        help="Load the day even if its trades differ from 0xArchive's 1-minute candles.")
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_@-]+', args.symbol):
        parser.error('Choose an exact core Hyperliquid perpetual symbol.')
    if args.max_credits < 1:
        parser.error('--max-credits must be at least 1.')
    day, start, end = completed_day(args.day)
    with localcontext() as ctx:
        ctx.prec = 80
        ctx.traps[Inexact] = True
        run(args.symbol, day, start, end, Path('data'), args.max_credits, args.accept_differences)


if __name__ == '__main__':
    main()
