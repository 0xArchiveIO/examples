import json
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal
from unittest.mock import patch

import pandas as pd

from download import DAY, HOUR, candle_rows, iso, maintenance, rank, sampled_marks, settlements
from install import EDITS, LOADER, TARGET, install
from oxarchive_loader import OxArchiveLoader, read_bars


class DataTests(unittest.TestCase):
    def test_marks_sort_by_time_and_reject_a_missing_hour(self):
        row = dict(coin='SUI', symbol='SUI', oracle_price=2)
        marks = [dict(row, timestamp=f'1970-01-01T00:{m}:00Z', mark_price=p) for m, p in [('59', 3), ('01', 1)]]
        result = sampled_marks('SUI', marks, 0, HOUR)[0]
        self.assertEqual((result['mark_open'], result['mark_close'], result['mark_sample_count']), (1, 3, 2))
        with self.assertRaisesRegex(ValueError, 'SUI mark samples: missing'):
            sampled_marks('SUI', marks, 0, 2*HOUR)

    def test_ranking_stops_on_a_missing_day_and_candles_on_a_nan_close(self):
        def bar(t, close=1):
            return dict(timestamp=iso(t), open=1, high=1, low=1, close=close, volume=1, quote_volume=1)

        class Fake:
            def __init__(self, days):
                self.days = days

            def rows(self, *args, **options):
                return [bar(d * DAY) for d in self.days]
        for days in ([0, 2], [1, 2], [0, 1], []):  # inside, first, last and every day missing
            gap = min({0, 1, 2} - set(days))
            with patch('download.venue', return_value=[dict(t=gap * DAY, v='1.0')]):
                with self.assertRaisesRegex(ValueError, f'A: traded on 1970-01-0{gap + 1} but has no daily candle'):
                    rank(Fake(days), {'A': {}}, 0, 3 * DAY)
        with patch('download.venue', return_value=[]):  # listed on the last day: a real partial history
            ranked = rank(Fake([2]), {c: {} for c in 'ABCDEFGHIJ'}, 0, 3 * DAY)
        self.assertEqual((ranked[0]['coin'], ranked[0]['candle_days']), ('A', 1))
        with self.assertRaisesRegex(ValueError, 'Non-finite'):
            candle_rows([bar(0, float('nan'))], 0, DAY, DAY)

    def test_native_time_and_signed_decimal_settlements(self):
        row = dict(coin='SUI', time=7, fundingRate='-0.000001234')
        with patch('download.venue', return_value=[row]):
            self.assertEqual(settlements('SUI', 0, HOUR), {0: (7, Decimal(row['fundingRate']))})
            with self.assertRaisesRegex(ValueError, 'SUI native settlements: missing'):
                settlements('SUI', 0, 2*HOUR)

    def test_single_tier_and_multi_tier_maintenance(self):
        def brackets(ident, tables):
            return json.loads(maintenance(dict(marginTableId=ident, maxLeverage=40), tables)[0])
        self.assertEqual(brackets(40, {})[0]['maintenance_rate'], .0125)
        tiers = {'marginTiers': [dict(lowerBound='0', maxLeverage=40), dict(lowerBound='150000000', maxLeverage=20)]}
        a, b = brackets(56, {56: tiers})
        self.assertEqual((a['notional_cap'], b['maintenance_rate'], b['cumulative_maintenance_amount']),
                         (150_000_000, .025, 1_875_000))

    def test_loader_missing_coin_missing_hour_and_no_coarser_bars(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with self.assertRaisesRegex(FileNotFoundError, 'run download.py --coins SUI'):
                read_bars(root, 'SUI')
            bars = pd.DataFrame({'coin': ['SUI']}, index=pd.DatetimeIndex(['2026-12-24'], name='trade_date'))
            bars.attrs['window'] = ['2026-12-24T00:00:00+00:00', '2026-12-24T02:00:00+00:00']
            bars.to_parquet(root/'SUI.parquet')
            self.assertEqual(len(read_bars(root, 'SUI', '2026-12-24 00:00', '2026-12-24 00:00')), 1)
            with self.assertRaisesRegex(ValueError, '23 missing'):  # a plain end date means the whole day
                read_bars(root, 'SUI', '2026-12-24', '2026-12-24')
            with self.assertRaisesRegex(ValueError, 'SUI: missing local hour 2026-12-24 01:00:00'):
                read_bars(root, 'SUI')
            with self.assertRaisesRegex(ValueError, 'requires 1H'):
                OxArchiveLoader().fetch(['SUI-USDT-PERP'], '', '', interval='4H')

    def test_install_preserves_unrelated_bytes_and_round_trips_crlf(self):
        with tempfile.TemporaryDirectory() as folder:
            clone = Path(folder).resolve()
            registry = clone / TARGET / 'registry.py'
            registry.parent.mkdir(parents=True)
            old = b'# other edits\r\n' + b''.join(anchor + b'\r\n' for anchor, _ in EDITS)
            registry.write_bytes(old)
            install(clone)
            install(clone)
            self.assertEqual((registry.parent / LOADER.name).read_bytes(), LOADER.read_bytes())
            self.assertEqual(registry.read_bytes().count(b'oxarchive'), 2)
            install(clone, remove=True)
            self.assertEqual(registry.read_bytes(), old)
            self.assertFalse((registry.parent / LOADER.name).exists())
            registry.write_bytes(b'# no anchors\r\n')
            with self.assertRaisesRegex(ValueError, 'exactly one registry anchor'):
                install(clone)
