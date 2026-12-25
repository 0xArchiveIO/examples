import unittest

import books
import metrics
from spread_lifetime import btc_range


class PricingTests(unittest.TestCase):
    def test_walk_partial_level_and_unpriceable_depth(self):
        levels = [(101, 1), (103, 2)]
        self.assertEqual(books.walk(levels, 2.5), 255.5)
        self.assertEqual(books.walk(levels, 3), 307)
        self.assertIsNone(books.walk(levels, 3.01))

    def test_equal_base_size_and_thin_side_count(self):
        h = books.book([(110, 1000)], [(112, 10)])
        l = books.book([(99, 1000)], [(101, 1000)])
        statuses, basis, fills = books.fill_pair(h, l)
        self.assertEqual(statuses, ('ok', 'ok'))
        self.assertAlmostEqual(basis, 11 / 105.5 * 10000)
        self.assertAlmostEqual(fills[0][0] / 110, fills[0][3] / 101)
        s = metrics.summarize([(statuses, basis, fills)], (4.5, 0))['sizes']['10000']
        self.assertEqual(s['unknown_by_reason'], {'insufficient_depth': 1})

    def test_entry_and_exit_fees_use_both_correct_sides(self):
        fills = (1100, 1110, 990, 1000)
        self.assertEqual(metrics.fees_score(fills, 1000, (100, 200), 0), (1000, 690, 381))
        gross, entry, both = metrics.fees_score(fills, 1000, (100, 200), 1)
        self.assertAlmostEqual(gross, -1200)
        self.assertAlmostEqual(entry, -1509)
        self.assertAlmostEqual(both, -1819)

    def test_a_tie_after_fees_is_not_a_gap(self):
        h = books.book([(39960, 1000)], [(40000, 1000)])
        l = books.book([(40018, 1000)], [(40022, 1000)])
        fills = books.fill_pair(h, l)[2][0]
        self.assertEqual(metrics.fees_score(fills, 1000, (4.5, 0), 1)[1], 0)

    def test_crossed_locked_invalid_and_missing_have_distinct_reasons(self):
        b = books.book([(99, 1000)], [(100, 1000)])
        self.assertEqual(books.book([(100, 1)], [(100, 1)]), 'crossed')
        self.assertEqual(books.book([(101, 1)], [(100, 1)]), 'crossed')
        self.assertIsNone(books.book([(float('nan'), 1)], [(100, 1)]))
        data = {books.HL: {1000:b, 2000:b, 3000:'invalid'},
                books.LT: {0:'crossed', 1000:b, 2000:'stale', 3000:'crossed'}}
        s = metrics.summarize(books.pairs(data, 0, 4000), (4.5, 0))
        self.assertEqual(s['book_status']['lighter'], {'ok': 1, 'stale': 1, 'crossed': 2})
        r = metrics.compact(s['sizes']['1000'])
        self.assertEqual((r['priced'], r['unknown']), (1,3))
        self.assertEqual(r['unknown_by_reason'], {'hyperliquid_missing+lighter_crossed': 1, 'lighter_stale': 1,
                                                  'hyperliquid_invalid+lighter_crossed': 1})

    def test_btc_daily_range_uses_common_valid_book_grid(self):
        a = books.book([(99, 30)], [(101, 30)])
        b = books.book([(109, 30)], [(111, 30)])
        r = btc_range({books.HL:{0:a, 1000:b, 2000:'crossed'}, books.LT:{0:a, 1000:a, 2000:b}})
        self.assertEqual(r, dict(low=100.0, high=105.0, low_to_high_pct=5.0, matched_mids=2))


class SurvivalTests(unittest.TestCase):
    def test_runs_count_first_seen_and_threshold_zero(self):
        r = metrics.runs([0, 2, 3, 0, 1, -1])
        self.assertEqual(metrics.positive(r), 3)
        n, med, longest, unknown, survival = metrics.run_stats(r)
        self.assertEqual((n, med, longest, unknown), (2, [1.5, 1.5], [2,2], 0))
        self.assertEqual(survival[:2], [[.5,.5],[0,0]])

    def test_censor_missing_and_window_end_without_assuming_closure(self):
        r = metrics.runs([0, 2, None, 3, 0, None, 4])
        self.assertEqual(r['unknown_ends'], 2)
        n, med, longest, unknown, survival = metrics.run_stats(r)
        self.assertEqual((n, med, longest), (3, [1,3], [1,None]))
        self.assertAlmostEqual(unknown, 2/3)
        self.assertEqual(survival[1][0], 0)
        self.assertAlmostEqual(survival[1][1], 2/3)

    def test_day_pool_uses_all_runs_and_never_bridges_midnight(self):
        a = metrics.runs([1, 0, 1, 0, 1])
        b = metrics.runs([1, 1, 1, 1, 1, 0])
        r = metrics.merge_runs([a,b])
        n, med, longest, unknown, survival = metrics.run_stats(r)
        self.assertEqual((n, med, longest, unknown), (4,[1,3],[5,None],.25))
        self.assertEqual(survival[0], [.25,.50])

    def test_trailing_average_never_uses_current_point_or_extends_for_missing(self):
        actual = list(metrics.prior_mean([1, 3, None, 7, 50, 100], span=3, minimum=2))
        self.assertEqual(actual, [None, None, 2, 2, 5, 28.5])

    def test_standing_offset_removed_and_each_day_rewarms(self):
        h = books.book([(110, 2000)], [(111, 2000)])
        l = books.book([(99, 2000)], [(100, 2000)])
        r = [books.fill_pair(h,l)] * 250
        a = metrics.summarize(r, (4.5,0))['sizes']['10000']
        t = metrics.merge_sizes([a,a])
        self.assertEqual(metrics.rate(t,'entry_net'), [1,500,0])
        self.assertEqual(metrics.rate(t,'entry_net_offset_filtered'), [0,0,0])
        self.assertEqual(t['filtered_priced'], 20)

    def test_positive_shift_delays_lighter_without_interpolation(self):
        h = books.book([(100, 2000)], [(102, 2000)])
        l = books.book([(97, 2000)], [(99, 2000)])
        data = {books.HL: {1000:h}, books.LT: {0:l}}
        self.assertIsNotNone(books.pairs(data, 1000, 2000, shift=1000)[0][1])
        self.assertIsNone(books.pairs(data, 1000, 2000, shift=-1000)[0][1])


if __name__ == '__main__':
    unittest.main()
