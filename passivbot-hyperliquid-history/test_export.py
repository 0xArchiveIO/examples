import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from export_candles import DAY, MINUTE, export, midnight
from make_config import DEFAULT, make_config
from oxa import Archive as Client

START = midnight('2026-08-26')


class Archive:
    def __init__(self, missing=(), traded=(), fills=('Open Long', 'Close Long')):
        self.missing, self.traded, self.fills = set(missing), set(traded), fills

    def rows(self, route, coin, start, end, **options):
        if route == 'trades':
            if start + 1 in self.traded:
                for direction in self.fills:
                    yield dict(timestamp='2026-08-26T00:01:00Z', symbol=coin, trade_id=7, direction=direction)
            return
        for t in range(start, end, MINUTE):
            if t not in self.missing:
                stamp = np.datetime64(t, 'ms').astype(str) + 'Z'
                yield dict(timestamp=stamp, open=5, high=7, low=4, close=6, volume=2, trade_count=3)


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.venue = self.enterContext(patch('export_candles.venue_hours', return_value={}))
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.data = self.root / 'data'
        self.shards = self.data / 'hyperliquid/1m/BTC'

    def rows(self, day='2026-08-26'):
        with np.load(self.shards / f'{day}.npz', allow_pickle=False) as file:
            self.assertEqual(file.files, ['candles'])
            return file['candles']

    def test_layout_dtype_and_day_split(self):
        export(Archive(), ['BTC'], START, START + 2 * DAY, self.data)
        day1, day2 = self.rows(), self.rows('2026-08-27')
        self.assertEqual(day1.dtype.descr, [('ts', '<i8'), *[(k, '<f8') for k in ('o','h','l','c','bv')]])
        self.assertEqual((len(day1), len(day2)), (1440, 1440))
        self.assertEqual((day1['ts'][-1], day2['ts'][0]), (START + DAY - MINUTE, START + DAY))
        export(Archive(), ['BTC'], START, START + DAY, self.data)
        self.assertFalse((self.shards / '2026-08-27.npz').exists())

    def test_idle_minute_and_no_previous_close(self):
        export(Archive([START, START + 2 * MINUTE]), ['BTC'], START, START + DAY, self.data)
        rows = self.rows()
        self.assertEqual(rows[0]['ts'], START + MINUTE)
        self.assertEqual(tuple(rows[1]), (START + 2 * MINUTE, 6, 6, 6, 6, 0))
        gaps = json.loads((self.data / 'gaps.json').read_text())['coins']['BTC']
        self.assertEqual([gap['action'] for gap in gaps], ['no previous close', 'written'])

    def test_trades_stop_both_modes_and_keep_old_export(self):
        export(Archive(), ['BTC'], START, START + DAY, self.data)
        before = {p: p.read_bytes() for p in self.data.rglob('*') if p.is_file()}
        minute = START + MINUTE
        for leave in (True, False):
            with self.subTest(leave=leave), self.assertRaisesRegex(ValueError, 'candle missing, trades exist'):
                export(Archive([minute], [minute]), ['BTC'], START, START + DAY, self.data, leave_gaps=leave)
        self.assertEqual(before, {p: p.read_bytes() for p in self.data.rglob('*') if p.is_file()})

    def test_off_book_and_one_sided_trades_leave_a_minute_empty(self):
        minute = START + MINUTE
        for fills in (['Net Child Vaults'] * 2, ['Open Long', 'Liquidated Cross Long'], ['Open Long']):
            with self.subTest(fills=fills):
                export(Archive([minute], [minute], fills), ['BTC'], START, START + DAY, self.data)
                self.assertEqual(self.rows()[1]['bv'], 0)

    def test_leave_gaps(self):
        minute = START + MINUTE
        export(Archive([minute]), ['BTC'], START, START + DAY, self.data, leave_gaps=True)
        self.assertNotIn(minute, self.rows()['ts'])
        gaps = json.loads((self.data / 'gaps.json').read_text())['coins']['BTC']
        self.assertEqual([gap['action'] for gap in gaps], ['left gap'])

    def test_one_trade_check_covers_a_whole_stretch_across_midnight(self):
        client = Archive(range(START + DAY - 3 * MINUTE, START + DAY + 2 * MINUTE, MINUTE))
        real, calls = client.rows, []
        client.rows = lambda route, coin, start, end, **o: calls.append((route, start, end)) or real(route, coin, start, end, **o)
        export(client, ['BTC'], START, START + 2 * DAY, self.data)
        self.assertEqual([c[1:] for c in calls if c[0] == 'trades'],
                         [(START + DAY - 3 * MINUTE - 1, START + DAY + 2 * MINUTE)])
        self.assertEqual((len(self.rows()), len(self.rows('2026-08-27'))), (1440, 1440))

    def test_matching_venue_count_replaces_the_trade_check_only_for_that_hour(self):
        minute = START + MINUTE
        with self.assertRaisesRegex(ValueError, 'trades exist'):  # Hyperliquid counted one trade more than we did
            self.venue.return_value = {START: 59 * 3 + 1}
            export(Archive([minute], [minute]), ['BTC'], START, START + DAY, self.data)
        self.venue.return_value = {START: 59 * 3}
        export(Archive([minute], [minute]), ['BTC'], START, START + DAY, self.data)
        self.assertEqual(tuple(self.rows()[1]), (minute, 6, 6, 6, 6, 0))

    def test_stops_on_a_delisted_or_empty_coin_and_on_a_folder_it_did_not_write(self):
        with self.assertRaisesRegex(ValueError, 'no trades after 2026-08-26 23:59 UTC.*--end 2026-08-27'):
            export(Archive(range(START + DAY, START + 3 * DAY, MINUTE)), ['BTC'], START, START + 3 * DAY, self.data)
        with self.assertRaisesRegex(ValueError, 'no candles in these dates'):
            export(Archive(range(START, START + DAY, MINUTE)), ['BTC'], START, START + DAY, self.data)
        with self.assertRaisesRegex(ValueError, 'delisted. Leave it out'):  # no whole day left to suggest
            export(Archive(range(START + MINUTE, START + 2 * DAY, MINUTE)), ['BTC'], START, START + 2 * DAY, self.data)
        export(Archive(range(START + DAY, START + 2 * DAY, MINUTE)), ['BTC'], START, START + 2 * DAY, self.data)
        export(Archive(), ['BTC'], START, START + DAY, self.data)  # replaces its own export
        (self.data / 'gaps.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'holds other files'):
            export(Archive(), ['BTC'], START, START + DAY, self.data)

    def starter(self):
        folder = self.root / 'passivbot'
        templates = folder / 'configs/examples'
        templates.mkdir(parents=True)
        original = {'backtest': dict(exchanges=['binance'], start_date='old', end_date='old',
                                     ohlcv_source_dir=None, warmup=99),
                    'bot': {'global': {'universe': {'approved_coins': [], 'limit': 4}}, 'long': {'ema': 7}}}
        (templates / f'{DEFAULT}.json').write_text(json.dumps(original))
        return folder, original

    def test_config_changes_only_approved_fields(self):
        folder, expected = self.starter()
        export(Archive(), ['BTC'], START, START + 46 * DAY, self.data)
        config = make_config(folder, DEFAULT, self.data, self.root / 'config.json')
        self.assertEqual(config, self.root / 'config.json')
        expected['backtest'].update(exchanges=['hyperliquid'], start_date='2026-08-26',
                                    end_date='2026-10-10', ohlcv_source_dir=str(self.data.resolve()))
        expected['bot']['global']['universe']['approved_coins'] = ['BTC']
        self.assertEqual(json.loads(config.read_text()), expected)

    def test_short_export_refuses_before_writing_config(self):
        folder, _ = self.starter()
        export(Archive(), ['BTC'], START, START + DAY, self.data)
        with self.assertRaisesRegex(ValueError, 'needs 46 whole UTC days'):
            make_config(folder, DEFAULT, self.data)
        self.assertFalse((self.root / 'config.json').exists())

    def test_cursor_is_kept_and_repeated_cursor_is_rejected(self):
        client = Client.__new__(Client)  # No credentials or network in this test.
        calls = []

        def get(url):
            calls.append(url)
            return {'success': True, 'data': [{'page': len(calls)}], 'meta': {
                'symbol': 'BTC', 'venue': 'hyperliquid', 'count': 1,
                'has_more': True, 'next_cursor': 'opaque/+'}}

        client.get = get
        with self.assertRaisesRegex(ValueError, 'Invalid trades pagination'):
            list(client.rows('trades', 'BTC', START - 1, START + MINUTE))
        self.assertEqual(len(calls), 2)
        self.assertIn('cursor=opaque%2F%2B', calls[1])


if __name__ == '__main__':
    unittest.main()
