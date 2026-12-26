import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

import download as d

MIN5, H = d.STEPS['5m'], d.HOUR


def iso(ms):
    return pd.Timestamp(ms, unit='ms', tz='UTC').isoformat()


class Archive:
    """Every 5m and 1h candle, three trades each, except `missing`; `fills` is what the trades route returns."""
    def __init__(self, missing=(), fills=()):
        self.missing, self.fills, self.calls = set(missing), fills, []

    def rows(self, route, coin, start, end, **options):
        if route == 'trades':
            self.calls.append((start, end))
            return [dict(timestamp=iso(start + 1), trade_id=1, direction=x) for x in self.fills]
        step = d.STEPS[options['interval']]
        return [dict(timestamp=iso(t), open=5, high=7, low=4, close=6, volume=2, trade_count=3 * step // MIN5)
                for t in range(start, end, step) if t not in self.missing]


def venue(**request):
    if request['type'] == 'meta':
        return {'universe': [{'name': 'BTC'}, {'name': 'kPEPE'}, {'name': 'OLD', 'isDelisted': True}]}
    return [dict(time=t + 22, fundingRate='-0.0001') for t in range(request['startTime'], request['endTime'], H)]


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(d, 'venue', venue))
        self.hours = self.enterContext(patch.object(d, 'venue_hours', return_value={}))
        self.enterContext(patch('builtins.print'))

    def test_files_columns_types_and_the_1h_candles_funding_needs(self):
        dest = d.download(Archive(), self.root, ['KPEPE/USDC:USDC'], ['5m'], 0, d.DAY)
        self.assertEqual(sorted(p.name for p in dest.iterdir()), [
            f'KPEPE_USDC_USDC-{x}.feather' for x in ('1h-funding_rate', '1h-futures', '5m-futures')])
        bars = pd.read_feather(dest / 'KPEPE_USDC_USDC-5m-futures.feather')
        rates = pd.read_feather(dest / 'KPEPE_USDC_USDC-1h-funding_rate.feather')
        self.assertEqual([str(t) for t in bars.dtypes], ['datetime64[ms, UTC]'] + ['float64'] * 5)
        self.assertEqual((len(bars), list(bars.columns)), (288, d.OHLCV))
        self.assertEqual((len(rates), rates.date[1].isoformat(), rates.funding_rate[1]), (24, '1970-01-01T01:00:00+00:00', -0.0001))

    def test_only_listed_core_perps(self):
        for pair in ('kPEPE/USDC:USDC', 'OLD/USDC:USDC', 'BTC/USDT:USDT'):
            with self.subTest(pair=pair), self.assertRaisesRegex(ValueError, 'not a core perp'):
                d.markets([pair])

    def test_gap_checks(self):
        self.hours.return_value = {0: 33}  # Hyperliquid counted the same trades, so no paid check
        archive = Archive([MIN5])
        self.assertEqual((len(d.candles(archive, 'BTC', '5m', 0, H)[0]), archive.calls), (11, []))
        self.hours.return_value = {0: 36}
        archive = Archive([MIN5, 2 * MIN5], ['Open Long', 'Close Long'])
        with self.assertRaisesRegex(ValueError, 'candle is missing'):
            d.candles(archive, 'BTC', '5m', 0, H)
        self.assertEqual(archive.calls, [(MIN5 - 1, 3 * MIN5)])  # one request for the whole stretch
        for fills in (['Net Child Vaults'] * 2, ['Open Long', 'Liquidated Cross Long'], ['Open Long'], []):
            with self.subTest(fills=fills):
                self.assertEqual(d.candles(Archive([MIN5], fills), 'BTC', '5m', 0, H)[1], 1)

    def test_first_candle_of_the_window_is_checked_too(self):
        with self.assertRaisesRegex(ValueError, 'candle is missing'):
            d.candles(Archive([0], ['Open Long', 'Close Long']), 'BTC', '5m', 0, H)

    def test_most_days_for_a_coin_listed_inside_the_window(self):
        for first, hole, advice in ((9 * 24 + 7, None, 'Use --days 2 or'), (9 * 24, None, 'Use --days 3 or'), (9 * 24, 10 * 24 + 12, 'Use --days 1 or'),
                                    (11 * 24 + 7, None, 'Choose other'), (12 * 24, None, 'no funding rate for 1970-01-12 23:00 UTC. Choose other')):
            rates = [dict(time=t * H + 9, fundingRate='0.1') for t in range(first, 12 * 24) if t != hole]
            with self.subTest(first=first), patch.object(d, 'venue', return_value=rates), self.assertRaisesRegex(ValueError, advice):
                d.funding('BTC', 0, 12 * d.DAY)

    def test_funding_needs_every_hour_once(self):
        good = [dict(time=t * H + 9, fundingRate='0.1') for t in range(24)]
        for rows in (good[1:], good[:5] + good[6:], good[:-1], good + good[:1], good[:-1] + [dict(time=23 * H, fundingRate='nan')]):
            with self.subTest(rows=len(rows)), patch.object(d, 'venue', return_value=rows), self.assertRaisesRegex(ValueError, 'funding rate'):
                d.funding('BTC', 0, d.DAY)

    def test_second_download_extends_and_never_leaves_a_hole(self):
        def go(start, end):
            dest = d.download(Archive(), self.root, ['BTC/USDC:USDC'], ['1h'], start * d.DAY, end * d.DAY)
            return pd.read_feather(dest / 'BTC_USDC_USDC-1h-futures.feather').date
        go(1, 3)
        dates = go(2, 5)
        self.assertEqual((len(dates), dates.is_monotonic_increasing, dates.is_unique), (96, True, True))
        self.assertEqual(len(go(0, 1)), 120)
        with self.assertRaisesRegex(ValueError, 'Choose dates that touch it'):
            go(7, 8)

    def test_keeps_files_it_did_not_write(self):
        dest = self.root / 'data/hyperliquid/futures'
        dest.mkdir(parents=True)
        mine = dest / 'BTC_USDC_USDC-1h-futures.feather'
        pd.DataFrame({'date': [1]}).to_feather(mine)
        before = mine.read_bytes()
        with self.assertRaisesRegex(ValueError, 'not written by this script'):
            d.download(Archive(), self.root, ['BTC/USDC:USDC'], ['5m'], 0, d.DAY)
        self.assertEqual([p.read_bytes() for p in dest.iterdir()], [before])


if __name__ == '__main__':
    unittest.main()
