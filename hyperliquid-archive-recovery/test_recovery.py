"""Run offline contract checks with `python -m unittest test_recovery`."""

import csv
import io
import unittest
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from recovery import (
    BOOK_GAP_MS, DEPTH, MINUTE_MS, History, book, book_level,
    check_parameters, contexts, iso, measure,
)


class PageClient:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.queries = []
        self.credits = self.fresh_credits = 0
        self.session = SimpleNamespace(send=lambda *args, **kwargs: None)

    def get(self, path, query):
        self.queries.append((path, dict(query)))
        self.credits += 1
        return next(self.pages)


def page(rows, cursor=None, more=None):
    return {"success": True, "data": rows, "meta": {
        "count": len(rows), "next_cursor": cursor,
        "has_more": bool(cursor) if more is None else more,
    }}


def row(stamp, **kwargs):
    return {"symbol": "BTC", "timestamp": iso(stamp), **kwargs}


class RecoveryContract(unittest.TestCase):
    def test_half_open_and_opaque_cursor(self):
        client = PageClient([page([row(0), row(1)], "next"), page([row(2)])])
        crawl = History(client, 3)
        rows = list(crawl.rows("funding", "BTC", 1, 3))
        self.assertEqual([stamp for stamp, _ in rows], [1, 2])
        self.assertEqual(client.queries[0][1], {
            "start": 0, "end": 2, "limit": 1000,
        })
        self.assertEqual(client.queries[1][1]["cursor"], "next")

    def test_bad_rows_and_pages_abort(self):
        for packet in [page([row(3)]), page([row(-1)]),
                       page([row(1)], "stray", False),
                       page([row(1)], None, True)]:
            with self.subTest(packet=packet):
                with self.assertRaises(AssertionError):
                    crawl = History(PageClient([packet]), 10)
                    list(crawl.rows("funding", "BTC", 1, 3))
        repeated = [page([row(1)], "same"), page([row(2)], "same")]
        with self.assertRaisesRegex(AssertionError, "Stuck cursor"):
            crawl = History(PageClient(repeated), 10)
            list(crawl.rows("funding", "BTC", 1, 3))

    def test_l2_cursor_recovers_both_sources_at_boundary(self):
        level = {"px": "1.00", "sz": "2.00", "n": 3}
        kw = {"bids": [level], "asks": [level]}
        first = row(500, source="node", **kw)
        at_cut = row(1000, source="node", **kw)
        tied = row(1000, source="venue", **kw)
        end = row(1001 + BOOK_GAP_MS, source="venue", **kw)
        client = PageClient([
            page([first, at_cut], "1000"), page([tied, at_cut, end]),
        ])
        crawl = History(client, 3)
        output = io.StringIO()
        stats = book(crawl, "BTC", 0, 5000, output)
        self.assertEqual(stats["rows_by_source"], {"venue": 2, "node": 2})
        self.assertEqual(stats["merged_gaps_over_threshold"][0]["gap_ms"],
                         BOOK_GAP_MS + 1)
        self.assertEqual(stats["max_venue_inter_row_gap_ms"], BOOK_GAP_MS + 1)
        self.assertEqual(client.queries[1][1]["start"], 999)
        self.assertEqual(client.queries[1][1]["depth"], DEPTH)
        self.assertNotIn("source", client.queries[1][1])
        self.assertEqual(len(output.getvalue().splitlines()), 4)

    def test_split_context_exact_time_and_missing_buckets(self):
        a = row(5005, open_interest="1.00")
        b = row(5006, funding_rate="0.00")
        crawl = History(PageClient([page([a]), page([b])]), 10)
        output = io.StringIO()
        with self.assertRaisesRegex(AssertionError, "Join mismatch"):
            contexts(crawl, "BTC", 0, MINUTE_MS, csv.writer(output))
        self.assertEqual(output.getvalue(), "")
        stats = measure([5, 8, 3 * MINUTE_MS], 0)
        self.assertEqual(stats["minutes_covered"], 2)
        self.assertEqual(stats["missing_minute_intervals"][0], {
            "start": iso(MINUTE_MS), "end_exclusive": iso(3 * MINUTE_MS),
            "missing_minutes": 2,
        })

    def test_nonfinite_levels_and_plan_guard(self):
        for value in ("NaN", "Infinity", "not decimal", 2.0):
            with self.subTest(value=value), self.assertRaises(AssertionError):
                book_level({"px": value, "sz": "0.02", "n": 1})
        today = datetime.now(timezone.utc).date()
        too_old = "Free cannot read this START"
        with self.assertRaisesRegex(SystemExit, too_old):
            check_parameters(date(2020, 1, 1), today, ["BTC"], [], None,
                             "free")
        with self.assertRaisesRegex(SystemExit, "END no later than today"):
            check_parameters(today, today + timedelta(days=1), ["BTC"], [],
                             None, "free")
