"""Offline tests: python -m unittest -v"""
import sqlite3
import unittest
from unittest.mock import Mock

from dashboard import HOUR, SCHEMA, change, sync, utc


def page(*hours, venue="hyperliquid"):
    return {
        "success": True,
        "data": [dict(timestamp=utc(t * HOUR), symbol="BTC", open_interest="10") for t in hours],
        "meta": dict(venue=venue, symbol="BTC", count=len(hours), has_more=False),
    }


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute(SCHEMA)
        self.api = Mock()

    def read(self, start, end, venue="hyperliquid"):
        return sync(self.db, self.api, venue, "BTC", "openinterest", start * HOUR, end * HOUR)

    def test_lighter_uses_its_own_route_and_rejects_the_other_venue(self):
        self.api.get.return_value = page(0, venue="lighter")
        self.assertEqual(set(self.read(0, 1, "lighter")), {0})
        self.assertEqual(self.api.get.call_args.args[0], "/v1/lighter/openinterest/BTC")
        self.api.get.return_value = page(1)
        with self.assertRaises(ValueError):
            self.read(1, 2, "lighter")

    def test_hole_then_restart_then_new_hour(self):
        self.api.get.side_effect = [page(0, 2), page(1), page(3)]
        self.assertEqual(set(self.read(0, 3)), {0, 2 * HOUR})
        self.assertEqual(set(self.read(0, 3)), {0, HOUR, 2 * HOUR})
        self.read(0, 3)
        self.assertEqual(self.api.get.call_count, 2)
        self.read(1, 4)
        spans = [c.args[1] for c in self.api.get.call_args_list]
        self.assertEqual([(p['start'], p['end']) for p in spans],
                         [(0, 3 * HOUR - 1), (HOUR, 2 * HOUR - 1), (3 * HOUR, 4 * HOUR - 1)])
        self.assertTrue(all(p['interval'] == '1h' for p in spans))
        self.assertEqual(self.db.execute('SELECT count(*) FROM hourly').fetchone()[0], 4)

    def test_invalid_page_does_not_partially_commit(self):
        for key, value in [('timestamp', utc(2 * HOUR)), ('timestamp', utc(HOUR + 1000)),
                           ('symbol', 'ETH'), ('open_interest', 'NaN'), ('open_interest', '-1')]:
            bad = page(0, 1)
            bad['data'][1][key] = value
            self.api.get.return_value = bad
            with self.assertRaises(ValueError):
                self.read(0, 2)
        for bad in [page(0, 0), page(0)]:
            if len(bad['data']) == 1:
                bad['meta']['has_more'] = True
            self.api.get.return_value = bad
            with self.assertRaises(ValueError):
                self.read(0, 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM hourly').fetchone()[0], 0)

    def test_change_needs_exact_endpoints(self):
        self.assertIsNone(change({HOUR: 10, 24 * HOUR: 12}, 25 * HOUR))
        self.assertIsNone(change({0: 0, 24 * HOUR: 12}, 25 * HOUR))
        self.assertEqual(change({0: 10, 24 * HOUR: 12}, 25 * HOUR), 20)
