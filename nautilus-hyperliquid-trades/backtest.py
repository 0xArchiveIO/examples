"""Replay a NautilusTrader catalog with INTERNAL 1-minute LAST bars.

    python backtest.py data/catalog/BTC-2026-12-23 --day 2026-12-23
"""
import argparse
import json
from collections import Counter
from decimal import Decimal
from pathlib import Path

from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.common import LogLevel
from nautilus_trader.config import BacktestEngineConfig, DataEngineConfig, LoggerConfig, StrategyConfig
from nautilus_trader.execution import MakerTakerFeeModel
from nautilus_trader.model import (AccountType, BarAggregation, BarType, Money, OmsType,
                                   OrderSide, TimeInForce)
from nautilus_trader.persistence import ParquetDataCatalog
from nautilus_trader.trading import Strategy

from archive import MINUTE
from oxa import completed_day

NS = 1_000_000
SHIFT = 30_000


def read_catalog(path):
    catalog = ParquetDataCatalog(str(Path(path).resolve()))
    instruments = catalog.instruments()
    if len(instruments) != 1:
        raise RuntimeError('Expected exactly one instrument in this day catalog.')
    instrument, = instruments
    return instrument, catalog.query_trades(identifiers=[str(instrument.id)])


class ObserveAndOrder(Strategy):
    """Submit one simulated buy on the first complete bar; observe all later bars."""

    def __new__(cls, instrument, start, end, offset, submit):
        return super().__new__(cls, StrategyConfig(log_events=False, log_commands=False))

    def __init__(self, instrument, start, end, offset, submit):
        self.instrument = instrument
        self.bar_type = BarType.from_str(f'{instrument.id}-1-MINUTE-LAST-INTERNAL')
        self.start, self.end = start, end
        self.offset = offset
        self.submit = submit
        self.submitted = self.filled = self.rejected = 0
        self.bars = {}
        self.boundary_assignments = Counter()
        self.pending = Counter()
        self.count = 0
        self.observed_trades = 0
        self.order_mismatches = 0
        self.expected_ticks = iter(())

    def on_start(self):
        self.subscribe_trades(self.instrument.id)
        self.subscribe_bars(self.bar_type)

    def on_trade(self, trade):
        if trade.ts_event != trade.ts_init or trade.ts_event % NS:
            raise RuntimeError('Replay received an unexpected trade clock.')
        expected = next(self.expected_ticks, None)
        if expected is None or expected.ts_event != trade.ts_event or expected.trade_id != trade.trade_id:
            self.order_mismatches += 1
        self.count += 1
        self.observed_trades += 1
        stamp = trade.ts_event // NS
        if (stamp - self.offset) % MINUTE == 0:
            self.pending[stamp] += 1

    def on_bar(self, bar):
        stamp = bar.ts_event // NS
        if bar.ts_event % NS or (stamp - self.offset) % MINUTE or stamp in self.bars:
            raise RuntimeError('Engine emitted an off-grid or duplicate minute bar.')
        self.bars[stamp] = (*(getattr(bar, k).as_decimal() for k in ('open', 'high', 'low', 'close')),
                            bar.volume.as_decimal(), self.count)
        for boundary, n in self.pending.items():
            relation = {boundary - MINUTE: 'earlier', boundary: 'later'}.get(stamp, 'other')
            self.boundary_assignments[relation] += n
        self.pending.clear()
        self.count = 0
        if self.submit and not self.submitted and self.start <= stamp < self.end - MINUTE:
            # Whole base unit: a simple one-order plumbing check, not a trading rule.
            size = max(1, self.instrument.min_quantity.as_decimal()) if self.instrument.min_quantity else 1
            order = self.order_factory.market(self.instrument.id, OrderSide.BUY,
                                              self.instrument.make_qty(size), TimeInForce.IOC)
            self.submit_order(order)
            self.submitted += 1

    def on_order_filled(self, event):
        self.filled += 1

    def on_order_denied(self, event):
        self.rejected += 1

    def on_order_rejected(self, event):
        self.rejected += 1


def replay(instrument, ticks, start, end, offset=0, submit=True, interval='left-open'):
    config = BacktestEngineConfig(
        logging=LoggerConfig(stdout_level=LogLevel.ERROR, is_colored=False),
        run_analysis=False,
        data_engine=DataEngineConfig(time_bars_build_with_no_updates=False,
                                     time_bars_timestamp_on_close=False,
                                     time_bars_interval_type=interval,
                                     time_bars_build_delay=0,
                                     time_bars_origin_offset={BarAggregation.MINUTE: offset * NS}),
    )
    engine = BacktestEngine(config)
    try:
        engine.add_venue(instrument.venue, OmsType.NETTING, AccountType.MARGIN,
                         [Money(1_000_000, instrument.settlement_currency)],
                         fee_model=MakerTakerFeeModel(Decimal(0), Decimal(0)))
        engine.add_instrument(instrument)
        engine.add_data(ticks)
        observer = ObserveAndOrder(instrument, start, end, offset, submit)
        observer.expected_ticks = iter(ticks)
        engine.add_strategy(observer)
        # Include the opening edge and let the native simulated clock close the
        # trailing partial shifted bar. No dummy trades or timestamps are inserted.
        engine.run(start=start * NS - 1, end=(end + offset) * NS)
        result = engine.get_result()
        observed = {rel: observer.boundary_assignments[rel] for rel in ('earlier', 'later', 'other')}
        observed['unassigned'] = sum(observer.pending.values())
        return observer.bars, dict(iterations=result.iterations, orders=result.total_orders,
                                   submitted=observer.submitted, fill_events=observer.filled,
                                   rejected=observer.rejected, observed_trades=observer.observed_trades,
                                   replay_order_mismatches=observer.order_mismatches,
                                   unclosed_trades=observer.count, boundary_trades=observed)
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('catalog', type=Path)
    parser.add_argument('--day', required=True, help='UTC date of the loaded catalog (YYYY-MM-DD).')
    args = parser.parse_args()
    _, start, end = completed_day(args.day)
    instrument, ticks = read_catalog(args.catalog)
    if not ticks or any(not start * NS <= x.ts_event < end * NS for x in ticks):
        parser.error('Catalog does not contain trades confined to this UTC day.')
    for offset in (0, SHIFT):
        bars, result = replay(instrument, ticks, start, end, offset)
        print(json.dumps(dict(origin_offset_seconds=offset // 1000, bars=len(bars), **result)))


if __name__ == '__main__':
    main()
