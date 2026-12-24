import unittest
from decimal import Decimal as D
from tempfile import TemporaryDirectory
from unittest.mock import patch

import book_costs
from book_costs import HL, LT, HOUR, Book, Unscored, direction, funding_per_base, ms, parse_book, score, walk
from settlements import Settlements


def one_level(bid, ask):
    return Book(0, (D(bid) + D(ask)) / 2, ((D(bid), D(10)),), ((D(ask), D(10)),))


class BookCostsTest(unittest.TestCase):
    def test_book_walk_crosses_one_level_and_part_of_the_next(self):
        asks = [(D("101"), D("0.3")), (D("102"), D("1"))]
        self.assertEqual(walk(asks, D("0.5")), D("50.7"))
        self.assertEqual(walk(asks, D("1.3")), D("132.3"))
        with self.assertRaisesRegex(Unscored, "insufficient"):
            walk(asks, D("1.30001"))

    def test_size_that_cannot_fill_identifies_leg(self):
        b = one_level(99, 101)
        books = {(t, v): b for t in ("entry", "exit") for v in (HL, LT)}
        with self.assertRaisesRegex(Unscored, "entry hyperliquid sell: insufficient"):
            score(books, 1, D(1001), {HL: D(0), LT: D(0)}, D(0))

    def test_stale_future_missing_timestamps_and_boundary(self):
        capture = "2026-12-01T00:00:00.000Z"
        t = ms(capture)
        data = {"timestamp": capture, "bids": [{"px": 99, "sz": 2}], "asks": [{"px": 101, "sz": 4}]}
        self.assertEqual(parse_book(data, t + 60_000).mid, D(100))
        with self.assertRaisesRegex(Unscored, "stale"):
            parse_book(data, t + 60_001)
        with self.assertRaisesRegex(Unscored, "after trade instant"):
            parse_book(data, t - 1)
        with self.assertRaisesRegex(Unscored, "missing or invalid book time"):
            parse_book({**data, "timestamp": None}, t)

    def test_both_directions_reconcile_exactly(self):
        books = {("entry", HL): one_level(101, 103), ("entry", LT): one_level(97, 99),
                 ("exit", HL): one_level(95, 97), ("exit", LT): one_level(98, 100)}
        fees = {HL: D("4.5"), LT: D("2")}
        for sign, expected in ((1, "39.715"), (-1, "-122.285")):
            with self.subTest(sign=sign):
                result, base = score(books, sign, D(1000), fees, sign * D("1.1"))
                self.assertEqual(base, D(10))
                self.assertEqual(D(result["usd"]["price_gap"]), 70 * sign)
                self.assertEqual(D(result["usd"]["book_cost"]), -40)
                self.assertEqual(D(result["usd"]["fees"]), D("-1.285"))
                self.assertEqual(D(result["usd"]["net"]), D(expected))
                self.assertEqual(D(result["bp"]["net"]), D(expected) * 10)
                for parts in result.values():
                    self.assertEqual(D(parts["net"]), sum(D(parts[k]) for k in ("funding", "fees", "book_cost", "price_gap")))

    def test_direction_uses_first_nonzero_pair_and_enters_one_hour_later(self):
        for sign in (1, -1):
            rates = {HL: {0: 0.0, HOUR: sign * 1e-5, 2 * HOUR: -sign * 1e-5}, LT: {0: 0.0, HOUR: 0.0, 2 * HOUR: 0.0}}
            self.assertEqual(direction(rates, 0, 4 * HOUR), (2 * HOUR, sign))
            self.assertIsNone(direction(rates, 0, 3 * HOUR))  # No settlement would follow the entry.

    def test_funding_uses_price_before_the_hour_and_refuses_gaps(self):
        rates = {HL: {h * HOUR: 0.02 for h in range(5)}, LT: {h * HOUR: 0.01 for h in range(5)}}
        rows = [{"timestamp": f"1970-01-01T{t}Z", "oracle_price": p} for t, p in
                (("01:59:30.000", "100"), ("02:00:01.000", "999"), ("02:59:59.000", "200"))]
        with patch.object(book_costs, "raw_rows", return_value=rows):
            self.assertEqual(funding_per_base(None, "X", rates, HOUR, 4 * HOUR, 1), D("3.00"))
            self.assertEqual(funding_per_base(None, "X", rates, HOUR, 4 * HOUR, -1), D("-3.00"))
            with self.assertRaisesRegex(Unscored, "no oracle price"):
                funding_per_base(None, "X", rates, HOUR, 5 * HOUR, 1)

    def test_venue_units_payer_side_and_window(self):
        hl = [{"time": HOUR + 5, "fundingRate": "0.00001"}, {"time": 3 * HOUR + 5, "fundingRate": "0.00003"}]
        lt = {"fundings": [{"timestamp": h * 3600, "direction": side, "rate": "0.0012"}
                           for h, side in ((0, "long"), (1, "short"), (2, "long"), (3, "long"))]}
        with TemporaryDirectory() as folder:
            venues = Settlements(folder)
            venues.market_ids = {"BTC": 1}
            with patch.object(venues, "get", side_effect=[hl, lt]):
                rates = venues.rates("BTC", HOUR, 3 * HOUR)
            self.assertEqual(venues.rates("GONE", HOUR, 3 * HOUR), {HL: {}, LT: {}})
        self.assertEqual(rates[HL], {HOUR: 0.00001})
        self.assertEqual({h: round(r, 12) for h, r in rates[LT].items()}, {HOUR: -0.000012, 2 * HOUR: 0.000012})


if __name__ == "__main__":
    unittest.main()
