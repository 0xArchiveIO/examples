"""Offline contract tests. Run with: python -m unittest -v test_loader"""
import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from nautilus_trader.model import CryptoPerpetual, Currency, InstrumentId, Price, Quantity, Symbol
from requests import Response

from archive import Client, Leg, MINUTE, PairingError, Trade, pair, parse_leg
from backtest import SHIFT, replay
from bar_check import buckets, compare, independent, open_close_changes
import load_trades
from load_trades import build_catalog, check_replays, exact_fixed, trade_tick

START = 1_767_225_600_000
END = START + 2 * MINUTE


def make_instrument():
    return CryptoPerpetual(InstrumentId.from_str('BTC-USD-PERP.HYPERLIQUID'), Symbol('BTC'),
                           Currency.from_str('BTC'), Currency.from_str('USD'), Currency.from_str('USDC'),
                           False, 1, 5, Price.from_str('0.1'), Quantity.from_str('0.00001'), 0, 0)


def leg(**kwargs):
    return replace(Leg(9, START + 500, START + 500, 17, 0, 8, 'B', True, D('123.4'),
                       D('.5'), 'Open Long', False, False), **kwargs)


def page_row(**kwargs):
    return dict(dict(symbol='BTC', coin='BTC', timestamp='2026-01-01T00:00:00.500Z',
                     block_time='2026-01-01T00:00:00.500Z', bn=17, event_index=0,
                     trade_id=9, order_id=8, side='B', crossed=True, price='123.4', size='0.50000',
                     direction='Open Long'),
                **kwargs)


def make_response(rows, more=False, cursor=None):
    response = Response()
    response.status_code = 200
    data = dict(success=True, data=rows, meta=dict(symbol='BTC', venue='hyperliquid',
                                                  count=len(rows), has_more=more, next_cursor=cursor))
    response._content = json.dumps(data).encode()
    response._content_consumed = True
    return response


class ArchiveTests(unittest.TestCase):
    def test_price_size_and_taker_from_opposite_fills(self):
        results, report, _ = pair([leg(side='A', crossed=False, order=7), leg()])
        self.assertEqual([(x.tid, x.side, x.price, x.size) for x in results], [(9, 'B', D('123.4'), D('.5'))])
        self.assertEqual((report['fills'], report['pairs'], report['taker_buy']), (2, 1, 1))

    def test_tie_order_uses_block_minimum_fill_index_then_trade_id(self):
        def fills(tid, block, taker_index, maker_index, stamp=START + 500):
            return [leg(tid=tid, block=block, index=taker_index, ms=stamp),
                    leg(tid=tid, block=block, index=maker_index, ms=stamp,
                        crossed=False, side='A', order=7)]

        legs = (fills(31, 18, 0, 1) + fills(90, 17, 9, 6) + fills(15, 17, 8, 6)
                + fills(200, 17, 50, 1) + fills(77, 99, 3, 4, START + 499))
        tape, _, api_order = pair(legs)
        self.assertEqual([trade.tid for trade in tape], [77, 200, 15, 90, 31])
        self.assertEqual([trade.tid for trade in api_order], [77, 31, 90, 15, 200])

    def test_pairing_refuses_and_counts_every_bad_group(self):
        paired = [leg(), leg(side='A', crossed=False, order=7)]
        duplicate = [replace(x, tid=10) for x in [*paired, paired[0]]]
        contradictory = [leg(tid=11), leg(tid=11, side='A', crossed=False, order=7, size=D('0.6'))]
        singleton = [leg(tid=12)]
        with self.assertRaises(PairingError) as error:
            pair(paired + duplicate + contradictory + singleton)
        report = error.exception.counts
        self.assertEqual(tuple(report[k] for k in ('pairs', 'unpaired_ids', 'contradictory_ids',
                                                   'duplicate_ids', 'duplicate_fills')), (1, 1, 1, 1, 1))
        self.assertEqual(report['contradiction_reasons'], {'size': 1})

    def test_trades_that_filled_no_resting_order_are_counted_but_not_loaded(self):
        book = [leg(), leg(side='A', crossed=False, order=7)]
        def pair_of(tid, direction, **flags):
            return [parse_leg(page_row(trade_id=tid, order_id=o, side=side, crossed=side == 'A',
                                       direction=direction, **flags), 'BTC', START, END)
                    for o, side in ((7, 'B'), (8, 'A'))]

        adl = pair_of(10, 'Auto-Deleveraging')
        backstop = pair_of(11, 'Liquidated Cross Long', is_liquidation=True)
        ordinary = pair_of(12, 'Close Long', is_liquidation=True)
        tape, report, api_order = pair(book + adl + backstop + ordinary)
        self.assertEqual([[x.tid for x in rows] for rows in (tape, api_order)], [[9, 12], [9, 12]])
        self.assertEqual([report[k] for k in ('pairs', 'non_book_pairs', 'taker_buy', 'taker_sell')], [4, 2, 1, 1])
        with self.assertRaises(PairingError):
            pair(adl)

    def test_fill_without_a_direction_is_refused(self):
        for value in (None, ''):
            with self.assertRaises(ValueError):
                parse_leg(page_row(direction=value), 'BTC', START, END)

    def test_day_that_differs_from_the_candles_is_not_loaded(self):
        instrument = make_instrument()
        source = [Trade(1, START + 1, D('123.4'), D('.1'), 'B', 1, 1)]
        bars = independent(buckets(source))
        stamp, bar = next(iter(bars.items()))
        candles = {stamp: (*bar[:4], D('.3'), 2)}

        async def venue(symbol):
            return instrument

        with (tempfile.TemporaryDirectory(dir='.') as temp, patch('load_trades.venue_instrument', venue),
              patch('load_trades.fetch_trades', return_value=(source, {}, source)),
              patch('load_trades.fetch_candles', return_value=candles)):
            args = ('BTC', '2026-01-01', START, END, Path(temp), 100)
            with self.assertRaisesRegex(SystemExit, '1 of 1,440 minutes differ'):
                load_trades.run(*args)
            self.assertFalse((Path(temp) / 'catalog').exists())
            report = load_trades.run(*args, accept_differences=True)
            self.assertEqual(report['archive_comparison']['differences'], 1)

    def test_credit_limit_stops_before_the_request(self):
        with tempfile.TemporaryDirectory(dir='.') as cache, patch.dict('os.environ', {'OXARCHIVE_API_KEY': 'fixture'}):
            client = Client(cache, max_credits=9)
            with patch.object(client.session, 'get') as req, self.assertRaises(SystemExit):
                client.get('/v1/hyperliquid/trades/BTC', dict(start=START, end=END-1, limit=10_000))
            req.assert_not_called()
            client.session.close()

    def test_wire_validation_fails_closed(self):
        for row in [page_row(symbol='ETH'), page_row(crossed=1), page_row(trade_id=1.4),
                    page_row(timestamp='2026-01-01T00:03:00.001Z')]:
            with self.subTest(fields=set(row)), self.assertRaises(ValueError):
                parse_leg(row, 'BTC', START, END)

    def test_projection_pagination_cache_and_billing(self):
        path = '/v1/hyperliquid/trades/BTC'
        params = dict(start=START, end=END-1, limit=10_000)
        fake_first = make_response([page_row(user_address='never-store-me')], True, 'opaque')
        fake_second = make_response([page_row(order_id=100, crossed=False, side='A')])
        with tempfile.TemporaryDirectory(dir='.') as cache, patch.dict('os.environ', {'OXARCHIVE_API_KEY': 'fixture'}):
            client = Client(cache)
            with patch.object(client.session, 'get', side_effect=[fake_first, fake_second]) as req:
                rows = list(client.pages(path, params))
                self.assertEqual(req.call_count, 2)
                self.assertEqual(req.call_args.kwargs['params']['cursor'], 'opaque')
                self.assertFalse(req.call_args.kwargs['allow_redirects'])
            self.assertEqual(pair(parse_leg(row, 'BTC', START, END) for row in rows)[1]['pairs'], 1)
            self.assertEqual(client.usage_receipt()['estimated_fresh_credits'], 2)
            self.assertTrue(all('never-store-me' not in file.read_text() for file in Path(cache).glob('*.json')))
            warm = Client(cache)
            warm.session.headers.pop('X-API-Key', None)
            with patch.object(warm.session, 'get') as req:
                self.assertEqual(rows, list(warm.pages(path, params)))
                req.assert_not_called()
            self.assertEqual(warm.usage_receipt()['cold_cost_credits'], 2)
            self.assertEqual(warm.usage_receipt()['estimated_fresh_credits'], 0)
            # Mutate the actual cache entry to show warm reads enforce the same market binding.
            for file in Path(cache).glob('*.json'):
                body = json.loads(file.read_text())
                body['data'][0]['coin'] = 'ETH'
                file.write_text(json.dumps(body))
            with self.assertRaisesRegex(RuntimeError, 'Invalid projected row'):
                list(warm.pages(path, params))
            client.session.close()
            warm.session.close()


class CatalogTests(unittest.TestCase):
    def test_refuses_off_precision(self):
        self.assertEqual(exact_fixed(D('123.4000'), 1, Price).as_decimal(), D('123.4'))
        with self.assertRaisesRegex(ValueError, 'no rounding'):
            exact_fixed(D('123.41'), 1, Price)
        with self.assertRaisesRegex(ValueError, 'no rounding'):
            exact_fixed(D('0.000001'), 5, Quantity)

    def test_catalog_reads_exact_ticks_with_tied_milliseconds(self):
        source = [Trade(100, START + 1, D('123.4'), D('0.50000'), 'B', 1, 0),
                  Trade(9, START + 1, D('123.5'), D('0.00001'), 'A', 1, 1)]
        with tempfile.TemporaryDirectory(dir='.') as temp:
            path = Path(temp) / 'catalog'
            for _ in range(2):
                _, read, receipt = build_catalog(path, source, make_instrument())
                self.assertTrue(receipt['passed'])
                self.assertEqual([str(t.trade_id) for t in read], ['100', '9'])
                self.assertEqual(D(receipt['read_base_volume']), D('0.50001'))


class BarTests(unittest.TestCase):
    def test_independent_intervals_and_reference_comparison(self):
        source = [Trade(1, START + MINUTE - 1, D('9.0'), D('.005'), 'B', 1, 1),
                  Trade(2, START + MINUTE, D('12.0'), D('.02'), 'A', 1, 2)]
        left = independent(buckets(source, earlier=True))
        right = independent(buckets(source))
        self.assertEqual(left[START], (D('9'), D('12'), D('9'), D('12'), D('.025'), 2))
        self.assertEqual(right[START], (D('9'), D('9'), D('9'), D('9'), D('.005'), 1))
        self.assertEqual(right[START + MINUTE][4:], (D('.02'), 1))
        rounded = {START: (*left[START][:4], D('.025000000000000005'), 2)}
        report = compare(left, rounded, archive_volume=True)
        self.assertEqual((report['volume_only_within_tolerance'], report['substantive_mismatches']), (1, 0))
        report = compare(left, {START: (*left[START][:5], 3)}, archive_volume=True)
        self.assertEqual(report['mismatch_fields'], {'trade_count': 1})

    def test_missing_bars_and_unexplained_bars_are_counted(self):
        bar = (D('9'), D('9'), D('9'), D('9'), D('1'), 1)
        self.assertNotIn('both_empty', compare({START: bar}, {START: bar}))
        self.assertEqual(compare({START: bar}, {START: bar}, grid=(START, START + MINUTE))['both_empty'], 1)
        report = compare({START: bar}, {START + MINUTE: bar})
        self.assertEqual((report['substantive_mismatches'], report['differences']), (0, 2))
        wrong = (*bar[:3], D('8'), *bar[4:])
        for candidate, expected in [(wrong, 'not_attributed'), (bar, 'boundary_assignment')]:
            later = (*bar[:4], D('2'), 2)
            report = compare({START: candidate}, {START: later}, conventions=({START: bar}, {START: later}))
            self.assertEqual(report['mismatch_causes'], {expected: 1})
        report = compare({START: wrong}, {START: bar}, conventions=({START: bar}, {START: bar}))
        self.assertEqual(report['mismatch_causes'], {'not_attributed': 1})

    def test_replay_check_stops_on_a_wrong_bar(self):
        instrument = make_instrument()
        source = [Trade(1, START + 1, D('123.4'), D('.1'), 'B', 1, 1),
                  Trade(2, START + MINUTE, D('123.5'), D('.2'), 'A', 2, 1)]
        ticks = [trade_tick(x, instrument) for x in source]
        bars = independent(buckets(source))
        self.assertEqual(len(check_replays(instrument, ticks, source, START, END, bars, bars)), 2)

        def broken(*args):
            built, result = replay(*args)
            stamp = next(iter(built))
            return {**built, stamp: (*built[stamp][:3], D('1'), *built[stamp][4:])}, result

        with patch('load_trades.replay', broken), self.assertRaisesRegex(RuntimeError, 'bars equal'):
            check_replays(instrument, ticks, source, START, END, bars, bars)

    def test_api_order_counts_a_changed_open_and_close_once(self):
        first = Trade(2, START, D('10'), D('1'), 'B', 1, 0)
        second = Trade(1, START, D('11'), D('1'), 'B', 1, 1)
        tape = independent(buckets([first, second]))
        api = independent(buckets([second, first]))
        self.assertEqual(open_close_changes(tape, api), 1)
        self.assertEqual(open_close_changes(tape, tape), 0)

    def test_native_timer_keeps_exact_boundary_ticks_in_earlier_bar(self):
        instrument = make_instrument()
        for offset in (0, SHIFT):
            with self.subTest(offset=offset):
                boundary = START + MINUTE + offset
                source = [Trade(1, boundary - 1, D('123.4'), D('.1'), 'B', 1, 1),
                          Trade(2, boundary, D('123.5'), D('.2'), 'A', 2, 1),
                          Trade(3, boundary, D('123.6'), D('.3'), 'A', 2, 2),
                          Trade(4, boundary + 1, D('123.7'), D('.4'), 'B', 2, 3)]
                observed, receipt = replay(instrument, [trade_tick(x, instrument) for x in source],
                                           START, END, offset, submit=False)
                self.assertEqual(receipt['replay_order_mismatches'], 0)
                self.assertEqual(receipt['observed_trades'], len(source))
                self.assertEqual(receipt['boundary_trades'], {'earlier': 2, 'later': 0, 'other': 0, 'unassigned': 0})
                self.assertEqual(observed, independent(buckets(source, offset, earlier=True)))
                self.assertEqual(observed[boundary - MINUTE],
                                 (D('123.4'), D('123.6'), D('123.4'), D('123.6'), D('.6'), 3))


if __name__ == '__main__':
    unittest.main()
