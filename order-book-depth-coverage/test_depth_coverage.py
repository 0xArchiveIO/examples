"""Synthetic books, independent of API credentials."""
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import depth_coverage as dc

from depth_coverage import HL, LT, HOUR, aggregate, checkpoint, classify, coverage, frozen_selection


def book(bids, asks, totals=None, venue=HL):
    def levels(prices):
        return [{"px": str(p), "sz": "2"} for p in prices]
    nb, na = totals or (len(bids), len(asks))
    return checkpoint({"timestamp": "2026-12-10T00:00:01Z", "symbol": "X",
                       "bids": levels(bids), "asks": levels(asks),
                       "bid_levels": nb, "ask_levels": na}, venue, "X")


@pytest.mark.parametrize("bids,asks,reason", [([], [], "empty"), ([1], [], "empty"),
    ([], [1], "empty"), ([11], [10], "crossed_or_locked"), ([10], [10], "crossed_or_locked")])
def test_skips(bids, asks, reason):
    assert book(bids, asks)["skip"] == reason


def test_boundaries_and_usd():
    row = book([99.9, 99, 98.5, 95.5], [100.1, 101, 101.5, 104.5])
    for side, sizes in [("bid", (397.8, 594.8, 785.8)), ("ask", (402.2, 605.2, 814.2))]:
        for band, size in zip((100, 150, 450), sizes):
            assert classify(row[side], band, None) == ("REACHED", pytest.approx(size))
    assert classify(book([0.0999, 0.099], [0.1001])["bid"], 100, 20)[0] == "REACHED"


def test_outside_price_excluded_from_size():
    row = book([99.9, 95], [100.1, 105])
    assert classify(row["bid"], 450, 50) == ("REACHED", 199.8)
    assert classify(row["ask"], 450, 20) == ("REACHED", 200.2)


def test_short_complete_vs_truncated():
    row = book([99.9], [100.1], (1, 2))
    for view in (20, 50, None):
        assert classify(row["bid"], 100, view) == ("BOOK ENDED", None)
        miss = "UNKNOWN"
        assert classify(row["ask"], 100, view) == (miss, None)
        assert classify(book([99.9], [100.1], venue=LT)["bid"], 100, view) == (miss, None)


def test_first_n_and_complete_view():
    row = book([99.99 - i / 100 for i in range(50)] + [95], [100.01])
    for n in (20, 50):
        assert classify(row["bid"], 450, n) == ("SHORT", None)
    assert classify(row["bid"], 450, None)[0] == "REACHED"
    d = book([99.99 - i / 100 for i in range(20)] + [99], [100.01])["bid"]
    assert classify(d, 100, 20)[0] == "SHORT"
    assert classify(d, 100, 50)[0] == "REACHED"
    assert classify(d, 150, 50)[0] == "BOOK ENDED"


def test_denominators_and_median():
    rows = [book([], []), book([99.9], [100.1]), book([99.9], [100.1], (2, 1)),
            book([99.9, 99], [100.1])]
    cells = aggregate(rows, "bid")["bands"]
    hit = cells["100"]["all"]
    assert hit["snapshots"] == 3 and hit["median_usd"] == 397.8
    assert hit["reached"] == hit["book_ended"] == hit["unknown"] == 1
    assert cells["450"]["all"]["median_usd"] is None


def test_bad_order_or_count():
    with pytest.raises(ValueError):
        book([99, 99.1], [101])
    with pytest.raises(ValueError):
        book([99, 98], [101], (1, 2))


def test_missing_hour_and_frozen_ranking():
    assert coverage([{"t": 1}, {"t": HOUR, "skip": "empty"}], 0, 2 * HOUR)["missing_hours"] == 1
    symbols = ["BTC", "ETH", "TAO", "CASHCAT"]
    assert frozen_selection(symbols)["ranked"][39]["symbol"] == "CASHCAT"
    with pytest.raises(ValueError):
        frozen_selection(["BTC", "ETH", "TAO", "ETHFI"])


def test_reach_by_view_and_uncertain_truncation():
    prices = [100 - i / 10 for i in range(1, 52)]
    row = book(prices, [100.1])
    assert row["bid"]["reach_bps"] == {"20": 200, "50": 500, "all": 510}
    assert row["ask"]["reach_bps"]["all"] == 10
    views = aggregate([row, book([99.9], [100.1])], "bid")["views"]
    assert views["50"]["truncated_share"] == 0.5
    assert views["all"]["reach_bps"] == {"min": 10, "p5": 10, "median": 260, "p95": 510, "max": 510}
    views = aggregate([book(prices, [100.1], venue=LT)], "bid")["views"]
    assert views["50"]["truncated_share"] == 1
    assert views["all"]["truncation_unknown_share"] == 1


@pytest.mark.parametrize("n", [1, 19, 20, 21, 49, 50, 51])
def test_view_only_short_when_omitting_returned_prices(n):
    bids = [str(9999 - i) for i in range(n)]
    rows = [book(bids, [10001], venue=LT), book(bids, [10001], (n + 1, 1)), book(bids, [10001])]
    views = aggregate(rows, "bid")["bands"]["450"]
    for view in dc.VIEWS:
        c = views[str(view or "all")]
        short = view is not None and view < n
        assert [c[s] for s in ("short", "unknown", "book_ended", "reached")] == (
            [3, 0, 0, 0] if short else [0, 2, 1, 0])
        assert sum(c[s + "_pct"] for s in ("short", "unknown", "book_ended", "reached")) == pytest.approx(100)


def test_joint_not_max_of_medians_and_mixed_censoring():
    a, b = [99.9, 95], [100.1, 105]
    rows = [book([99.9, 99, 97, 95], b), book(a, [100.1, 101, 103, 105]), book(a, b)]
    assert all(aggregate(rows, s)["levels_needed"]["450"]["median"] == 2 for s in dc.SIDES)
    rows.extend([book([99.9], b, (10, 2)), book(a, [100.1])])
    d = dc.paired(rows)["450"]
    assert d["observed"] == 3 and d["median"] == d["p95"] == d["max"] == 4
    assert d["book_ended"] == d["unknown"] == 1 and d["unknown_lower_bound_levels"]["min"] == 2
    assert dc.joint(book([99.9], [100.1], (1, 5)), 450) == ("BOOK ENDED", None)


@pytest.mark.parametrize("n, lower, majority", [(49, 0, "undecidable"), (50, 100, "yes")])
def test_lighter_unknown_crossing_at_view_limit(n, lower, majority):
    row = book([9999 - i for i in range(n)], [10001], venue=LT)
    assert all(classify(row[s], 450, 50)[0] == "UNKNOWN" for s in dc.SIDES)
    result = dc.miss_bounds([row])
    assert (result["lower_pct"], result["upper_pct"], result["majority"]) == (lower, 100, majority)
    assert result["unknown"] == int(n < 50)


def test_visible_ask_miss_resolves_pair_only_once():
    rows = [book([9999 - i for i in range(n)], [10001 + i for i in range(50)], venue=LT)
            for n in (49, 50)]
    result = dc.miss_bounds(rows)
    assert result["lower_pct"] == result["upper_pct"] == 100
    assert result["short"] == result["valid"] == 2
    assert result["unknown"] == result["both_reached"] == 0


def test_miss_bounds_and_majority():
    short = book([9999 - i for i in range(60)], [10001], (61, 5))
    unresolved = book([99.9], [100.1], venue=LT)
    ended = book([99.9], [100.1])
    hit = book([99.9, 95], [100.1, 105])
    x = dc.miss_bounds([short, unresolved, hit, ended])
    assert x["majority"] == "undecidable" and x["short"] == x["book_ended"] == 1
    assert (x["lower_pct"], x["upper_pct"]) == (50, 75)
    assert dc.miss_bounds([hit, unresolved])["majority"] == "no"
    assert dc.miss_bounds([short, short, unresolved])["majority"] == "yes"


def raw():
    return {"timestamp": "2026-12-10T00:00:00Z", "symbol": "BTC", "bid_levels": 2, "ask_levels": 2,
            "bids": [{"px": "99.9", "sz": 1}, {"px": "95", "sz": 2}],
            "asks": [{"px": "100.1", "sz": 1}, {"px": "105", "sz": 2}]}


def test_zero_best_boundary_and_all_zero():
    r = raw()
    r["bids"].insert(0, {"px": 101, "sz": 0})
    r["bids"].insert(2, {"px": 99, "sz": 0})
    d = checkpoint(r, HL, "BTC")
    assert d["zero"]["bid"] == 2 and d["bid"]["best"] == "99.9"
    assert d["bid"]["bands"]["100"] == [2, 99.9]
    for level in r["asks"]:
        level["sz"] = 0
    assert checkpoint(r, HL, "BTC")["skip"] == "empty"


@pytest.mark.parametrize("field,value", [("px", "NaN"), ("px", 0), ("px", "Infinity"), ("sz", "-1"),
                                          ("sz", "NaN"), ("sz", "Infinity"), ("n", 1.5), ("n", -1)])
def test_invalid_l2_tail(field, value):
    r = raw()
    r["asks"].append({"px": 1000, "sz": 1, field: value})
    r["ask_levels"] = 3
    with pytest.raises(ValueError):
        checkpoint(r, HL, "BTC")
    with pytest.raises(ValueError):
        book([99], [101], (2.5, 1))


@pytest.mark.parametrize("p,q,hit", [("99", "101", True),
    ("99.000000000000000001", "100.999999999999999999", False),
    ("98.999999999999999999", "101.000000000000000001", True)])
def test_exact_crossing(p, q, hit):
    r = book([99.9, p], [100.1, q])
    assert all((classify(r[s], 100, None)[0] == "REACHED") == hit for s in dc.SIDES)


def l4():
    return {"timestamp": raw()["timestamp"], "coin": "BTC", "bid_count": 3, "ask_count": 2,
            "bids": [{"price": p, "size": 1} for p in ("99.90", "95", "95.0")],
            "asks": [{"price": p, "size": 1} for p in ("100.1", "105")]}


@pytest.mark.parametrize("field", ["size", "price"])
@pytest.mark.parametrize("value", [0, -1, "NaN", "Infinity"])
def test_bad_l4_tail(field, value):
    x = l4()
    x["asks"][-1][field] = value
    with pytest.raises(ValueError):
        dc.project_l4(x, {"count": 5})


def test_l4_partial_exact_prefix_and_opposite_best():
    r = checkpoint(raw(), HL, "BTC")
    for meta in ({"count": 5, "has_more": True}, {"count": 5, "next_cursor": "more"}, {"count": 4}):
        with pytest.raises(ValueError):
            dc.project_l4(l4(), meta)
    b = dc.project_l4(l4(), {"count": 5})
    assert dc.verify_l4(r, b) == (True, {"bid": 2, "ask": 2})
    b["t"] += 1
    assert not dc.verify_l4(r, b)[0]
    for index, price in [(0, "100.100000000000000001"), (1, "105.000000000000000001")]:
        x = l4()
        x["asks"][index]["price"] = price
        assert not dc.verify_l4(r, dc.project_l4(x, {"count": 5}))[0]
    x = l4()
    x["bids"][-1]["price"] = "95.000000000000000001"
    assert dc.project_l4(x, {"count": 5})["bid"]["served"] == 3


def test_l4_stops_and_empty_results():
    r = checkpoint(raw(), HL, "BTC")
    b = dc.project_l4(l4(), {"count": 5})
    bad = dict(b, t=b["t"] + 1)
    wire = SimpleNamespace(page=lambda *_: {"data": bad})
    a = dc.l4_sample(wire, [r, r, r, None])
    assert a["scheduled"] == 4 and a["fetched"] == a["unknown_450"] == a["not_fetched"] == 2
    assert a["paired"]["450"]["median"] is None and a["stop_reason"]
    responses = iter([b, b, bad])
    wire.page = lambda *_: {"data": next(responses)}
    a = dc.l4_sample(wire, [r, r, r])
    assert a["reached_450"] == a["jointly_verified"] == 2 and a["rejected"] == 1
    assert dc.l4_sample(wire, [None])["not_fetched"] == 1


def test_frozen_rank_integrity():
    for change in ({"symbol": "ETH"}, {"rank": 2}, {"symbol": "btc"}, {"dayNtlVlm": "1"}, {"extra": 1}):
        data = frozen_selection(dc.SYMBOLS)
        data["ranked"][0].update(change)
        with pytest.raises(ValueError):
            dc.validate_selection(data, dc.SYMBOLS)


def test_window_and_paginated_capture_gap_boundaries():
    start, end = dc.oxa.window(1, "2026-12-17")
    for a, b in ((start - 1, end), (start, end - 1), (end, start), (end, end)):
        with pytest.raises(ValueError):
            dc.validate_window(a, b)
    gap = {"start_ms": start + 1, "end_ms": start + 10}
    times = [start - 1, start, start + 1, start + 9, start + 10, start + HOUR, start + 6 * HOUR, end - 1, end]
    def page(path, params):
        assert params["start"] == start - 1 and params["end"] == end - 1
        first = "cursor" not in params
        return {"data": [{"t": t, "zero": {"bid": 0, "ask": 0}} for t in (times[:3] if first else times[3:])],
                "meta": {"capture_gaps": [] if first else [gap, gap], "next_cursor": "abc" if first else None}}
    rows, info = dc.history(SimpleNamespace(page=page), LT, "BTC", start, end)
    assert [r["t"] for r in rows] == [start, start + 10, start + HOUR, start + 6 * HOUR, end - 1]
    assert info["hours_present"] == 4 and info["minutes_present"] == 4
    assert info["flagged_gaps"] == 1 and info["excluded_in_gaps"] == 2
    assert dc.slots(rows, start, end) == [rows[0], rows[3], None, rows[4]]


def test_cache_and_cost_guard(tmp_path, monkeypatch):
    assert len({dc.namespace(), dc.namespace(5), dc.namespace(validation=2), dc.namespace(views=(10,)),
                dc.namespace(bands=(150,))}) == 5
    monkeypatch.setenv("OXARCHIVE_API_KEY", "offline-test")
    client = dc.oxa.Client(str(tmp_path))
    wire = dc.CompactPages(client, offline=True)
    path = "/v1/hyperliquid/orderbook/BTC/l4"
    params = {"timestamp": 123}
    with pytest.raises(RuntimeError, match="Offline"):
        wire.page(path, params)
    wire.offline = False
    client.fresh_credits = 2499
    with pytest.raises(dc.CostStop):
        wire.page(path, params)
    assert wire.calls == 0
    meta = {"symbol": "BTC", "venue": "hyperliquid", "count": 5}
    page = dc.project_page({"data": l4(), "meta": meta}, path, params)
    tag = dc.hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    (tmp_path / f"{tag}.json").write_text(json.dumps(page))
    assert wire.page(path, params)["data"]["orders"] == 5 and wire.calls == 0
    page["meta"]["count"] = 10
    with pytest.raises(ValueError, match="checksum"):
        dc.validate_page(page, path, params)
    wire.http.close()


def test_public_files_are_aggregates():
    folder = Path(__file__).parent
    summary = json.loads((folder / "summary.json").read_text())
    selection = json.loads((folder / "selection.json").read_text())
    dc.validate_selection(selection, dc.SYMBOLS)
    assert set(summary) == {"parameters", "valid_checkpoints", "headline", "coverage", "markets", "l4_sample", "cost"}
    def check(x):
        if isinstance(x, dict):
            assert not set(x).intersection({"address", "user", "bids", "asks", "instants", "timestamp", "t",
                                           "native", "separate_live_check", "top", "prefix", "orders", "eth"})
            for v in x.values():
                check(v)
        if isinstance(x, list):
            assert not any(isinstance(v, (dict, list)) for v in x)
    check(summary)
    nb = json.loads((folder / "order_book_depth_coverage.ipynb").read_text())
    outputs = [o for c in nb["cells"] for o in c.get("outputs", [])]
    assert outputs and all(o["output_type"] in ("display_data", "stream") for o in outputs)
    text = "".join("".join(o.get("text", [])) for o in outputs)
    assert not re.search(r"None|[{}]|\d{2}:\d{2}:\d{2}\.\d{3}(?<!000)Z|separate_live_check|instants", text)
    assert not re.search(r"0x[0-9a-fA-F]{40}", json.dumps([summary, selection, outputs]))
