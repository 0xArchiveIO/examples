import hashlib
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal as D, Inexact, localcontext
from pathlib import Path

import pytest

import second_bars
from second_bars import (Bar, BarsClient, ChartSpan, InvalidPage, Trade, aggregate, build_bars,
                         chart_details, chart_example, chart_selection, choose_window, interval_checks,
                         minute_check, pair_trades, utc_ms, validate_grid, write_csv)


def fill(tid, stamp, side="B", crossed=True, price="100", size="0.125"):
    return {"trade_id": tid, "timestamp": stamp, "side": side, "crossed": crossed,
            "price": price, "size": size}


def test_boundary_tie_half_open_and_rollups(tmp_path):
    start = utc_ms("2026-12-10T12:00:00Z")
    end = start + 60_000
    tied = "2026-12-10T12:00:15.000Z"
    rows = [fill(1, "2026-12-10T12:00:00.010Z"), fill(3, tied, price="101"),
            fill(3, tied, "A", False, price="101"), fill(2, tied, "B", False, price="102")]
    trades, stats = pair_trades(rows, start, end, "hyperliquid", "BTC")
    assert stats["rows_in_window"] == 4
    assert stats["tied_milliseconds"] == 1
    assert stats["trades_in_tied_milliseconds"] == 2
    assert stats["paired_trade_ids"] == 1
    assert stats["single_leg_trade_ids"] == 2
    assert len(trades) == 3
    bars = {sec: build_bars(trades, start, end, sec * 1000)[0] for sec in (1, 5, 15)}
    target = start + 15_000
    assert all(items[target] == Bar(D("101"), D("102"), D("101"), D("102"), D("0.250"),
                                    D("25.375"), 2, D("0.125"), D("0.125")) for items in bars.values())
    assert bars[1][target - 1000] == Bar()
    _, ties = build_bars(trades, start, end, 1000)
    assert ties == {"open_ties": 1, "close_ties": 1, "either_edge_ties": 1,
                    "open_price_ambiguous": 1, "close_price_ambiguous": 1}
    span = chart_selection(trades, bars[1], start, end)
    assert span == ChartSpan(start, start + 30_000, trades[1], True)
    assert chart_example(bars, span) == {
        "boundary_trade": {"timestamp": tied, "price": D(101), "bar_opens": dict.fromkeys(("1s", "5s", "15s"), D(101))},
        "empty_1s_slot": {"timestamp": "2026-12-10T12:00:01.000Z", "trade_count": 0,
                           "volume": D(0), "quote_volume": D(0), "prev_close": D(100),
                           **dict.fromkeys(("open", "high", "low", "close"))},
    }
    wrong_bars = {**bars, 5: {**bars[5], target: Bar()}}
    with pytest.raises(ValueError, match="must set all three bar opens"):
        chart_example(wrong_bars, span)
    expected, conservation, rollups = interval_checks(trades, bars, start, end)
    assert expected == {"trade_count": 3, "volume": D("0.375"), "quote_volume": D("37.875")}
    assert all(check["passed"] for check in (*conservation.values(), *rollups.values()))
    bars[5][target] = Bar()  # A lost nonempty bar must fail both reconciliation paths.
    _, conservation, rollups = interval_checks(trades, bars, start, end)
    assert not conservation["5s"]["passed"] and not rollups["1s_to_5s"]["passed"]
    all_rows, nonempty = tmp_path / "all.csv", tmp_path / "nonempty.csv"
    write_csv(all_rows, bars[1], False)
    write_csv(nonempty, bars[1], True)
    assert "2026-12-10T12:00:01.000Z,,,,,0,0,0,0,0,true,100" in all_rows.read_text()
    assert len(nonempty.read_text().splitlines()) == 3


def test_chart_selects_first_aligned_complete_span_with_both_cases():
    noon = utc_ms("2026-12-10T12:00:00Z")
    start, end = noon + 100, noon + 150_000
    # The partial first span has both cases, but does not qualify. The next span
    # has a boundary and no gaps; the one after it has gaps and no boundary.
    offsets = [15_000, *range(30_000, 60_000, 1000), 60_001, 105_000, 135_000]
    trades = [Trade(noon + ms, D(100), D(1), "B") for ms in offsets]
    bars = {sec: build_bars(trades, start, end, sec * 1000)[0] for sec in (1, 5, 15)}
    span = chart_selection(trades, bars[1], start, end)
    assert span == ChartSpan(noon + 90_000, noon + 120_000, trades[-2], True)
    details = chart_details(bars, span)
    assert details is not None
    assert details["boundary_trade"] == "2026-12-10T12:01:45.000Z"
    assert details["empty_1s_slots"][0] == "2026-12-10T12:01:30.000Z"
    assert len(details["empty_1s_slots"]) == 29
    assert details["bars"] == {"1s": 30, "5s": 6, "15s": 2}


def test_chart_fallback_clips_to_request_and_does_not_invent_boundary():
    noon = utc_ms("2026-12-10T12:00:00Z")
    start, end = noon + 100, noon + 32_000
    first = Trade(noon + 900, D(100), D(1), "B")
    later = Trade(noon + 30_000, D(101), D(1), "B")
    bars, _ = build_bars([first, later], start, end, 1000)
    assert chart_selection([first, later], bars, start, end) == ChartSpan(start, noon + 30_000, None, False)


@pytest.mark.parametrize("other_side,other_crossed,size,other_stamp", [
    ("A", True, "0.125", "2026-12-10T12:00:00.100Z"),
    ("B", False, "0.125", "2026-12-10T12:00:00.100Z"),
    ("A", False, "0.5", "2026-12-10T12:00:00.100Z"),
    ("A", False, "0.125", "2026-12-10T12:00:00.101Z"),
])
def test_malformed_pair_stops(other_side, other_crossed, size, other_stamp):
    start = utc_ms("2026-12-10T12:00:00Z")
    one = fill(1, "2026-12-10T12:00:00.100Z")
    two = fill(1, other_stamp, other_side, other_crossed, size=size)
    with pytest.raises(ValueError, match="Trade pairing failed"):
        pair_trades([one, two], start, start + 60_000, "hyperliquid", "BTC")


@pytest.mark.parametrize("offset", [-1, 0, 999, 1000])
def test_trade_wire_bounds(offset):
    start = utc_ms("2026-12-10T12:00:00Z")
    row = fill(5, second_bars.iso(start + offset))
    if 0 <= offset < 1000:
        trades, _ = pair_trades([row], start, start + 1000, "hyperliquid", "BTC")
        assert [trade.ms for trade in trades] == [start + offset]
    else:
        with pytest.raises(ValueError, match="outside the requested wire bounds"):
            pair_trades([row], start, start + 1000, "hyperliquid", "BTC")


def test_lighter_non_candle_types_excluded():
    stamp = "2026-12-10T12:00:00Z"
    start = utc_ms(stamp)
    rows = [dict(fill(i, stamp), source="bucket", is_maker=False, trade_type=kind)
            for i, kind in enumerate(("trade", "liquidation", "deleverage", "market_settlement"))]
    trades, stats = pair_trades(rows, start, start + 1, "lighter", "BTC")
    assert len(trades) == 2
    assert stats["excluded_trade_ids"] == 2
    assert stats["trade_types_by_id"] == {row["trade_type"]: 1 for row in rows}


def test_minute_comparison_distinguishes_absent_exact_tolerated_and_mismatched():
    class Client:
        def pages(self, path, params, kind):
            assert path == "/v1/hyperliquid/candles/BTC"
            assert params == {"interval": "1m", "start": start, "end": end - 1, "limit": 10_000}
            assert kind == "candles"
            yield from candles

    stamp = "2026-12-10T12:00:00Z"
    exact_stamp = "2026-12-10T12:02:00Z"
    start = utc_ms(stamp)
    end = start + 180_000
    candle = {"timestamp": stamp, "open": 100, "high": 100, "low": 100, "close": 100,
              "volume": 0.12500000000000003, "trade_count": 1}
    candles = [candle, dict(candle, timestamp=exact_stamp, volume=0.125)]
    trades, _ = pair_trades([fill(1, stamp), fill(2, exact_stamp)], start, end, "hyperliquid", "BTC")
    bars, _ = build_bars(trades, start, end, 1000)
    check = minute_check(Client(), "hyperliquid", "BTC", bars, start, end)
    assert check["status"] == "pass" and check["complete_minutes"] == 3
    assert (check["candles_compared"], check["both_absent"], check["exact_value_matches"]) == (2, 1, 1)
    volume = check["volume_within_tolerance"][0]["differences"]["volume"]
    assert volume["derived"] == D("0.125") and volume["absolute_difference"] == D("3e-17")
    assert volume["absolute_difference"] <= volume["tolerance"]
    candle["volume"] = 0.126
    candle["trade_count"] = 2
    candles.pop()
    check = minute_check(Client(), "hyperliquid", "BTC", bars, start, end)
    assert check["status"] == "fail" and check["exact_value_matches"] == 0
    assert len(check["mismatches"]) == 2 and check["candles_compared"] == 1
    assert check["mismatches"][0]["differences"]["trade_count"] == {"derived": 1, "archive": 2}
    assert check["mismatches"][1]["archive"] is None
    candle["symbol"] = "ETH"
    with pytest.raises(ValueError, match="requested symbol"):
        minute_check(Client(), "hyperliquid", "BTC", bars, start, end)


def test_tiny_partial_empty_window_keeps_slot_without_candle_request():
    start = utc_ms("2026-12-10T12:00:41.201Z")
    end = start + 600
    bars, _ = build_bars([], start, end, 1000)
    assert bars == {start - 201: Bar()}
    assert aggregate(bars, start, end, 5000) == {start - 1201: Bar()}
    assert minute_check(None, "hyperliquid", "BTC", bars, start, end)["status"] == "skipped"
    assert chart_selection([], bars, start, end) is None


@pytest.mark.parametrize("venue", ["hyperliquid", "lighter"])
def test_explicit_future_end_rejected_before_any_request(venue):
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    start = utc_ms(now.isoformat()) - 15_000
    with pytest.raises(ValueError, match="Window end must not be in the future"):
        choose_window(None, venue, "BTC", start, 30_000, now)


def test_end_equal_to_now_is_allowed():
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    end = utc_ms(now.isoformat())
    actual_start, actual_end, *_ = choose_window(None, "hyperliquid", "BTC", end - 30_000, 30_000, now)
    assert (actual_start, actual_end) == (end - 30_000, end)


@pytest.mark.parametrize("extra_ms", [0, 1])
def test_lighter_inclusive_watermark_at_midnight(extra_ms):
    class Client:
        def get_fresh(self, path, params):
            assert path == "/v1/lighter/trades/BTC"
            return page([], finalized_through="2026-12-10T23:59:59.999Z")

    start = utc_ms("2026-12-10T23:59:00Z")
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    if extra_ms:
        with pytest.raises(ValueError, match="beyond inclusive finalized_through"):
            choose_window(Client(), "lighter", "BTC", start, 60_000 + extra_ms, now)
    else:
        actual_start, end, watermark, _ = choose_window(Client(), "lighter", "BTC", start, 60_000, now)
        assert watermark is not None
        assert actual_start == start and end == watermark + 1 == utc_ms("2026-12-11T00:00:00Z")


@pytest.mark.parametrize("edge,offset,duration,intervals,grid", [
    ("start", 1, 180_000, (1,), 1),
    ("start", 15_000, 60_000, (1,), 60),
    ("end", 0, 75_000, (1,), 60),
    ("end", 0, 45_000, (10,), 10),
])
def test_window_grid_errors(edge, offset, duration, intervals, grid):
    start = utc_ms("2026-12-10T12:00:00Z") + offset
    with pytest.raises(ValueError, match=f"Window {edge} must align to the {grid}s UTC grid"):
        validate_grid(start, start + duration, intervals)


def test_short_aligned_window_skips_minute_grid():
    start = utc_ms("2026-12-10T12:00:15Z")
    validate_grid(start, start + 30_000, (3,))


@pytest.mark.parametrize("suffix", ["Z", "+00:00"])
def test_utc_timestamp_millisecond_precision(suffix):
    base = "2026-12-10T12:00:00"
    assert utc_ms(base + ".123" + suffix) == utc_ms(base + "+00:00") + 123
    with pytest.raises(ValueError, match="millisecond precision"):
        utc_ms(base + ".1230000" + suffix)


@pytest.mark.parametrize("where,value", [("symbol", "ETH"), ("coin", "ETH"), ("price", 100.0),
                                         ("size", 0.125), ("price", True)])
def test_reject_wrong_trade_identity_or_numeric_type(where, value):
    stamp = "2026-12-10T12:00:00Z"
    start = utc_ms(stamp)
    row = {**fill(1, stamp), "symbol": "BTC", "coin": "BTC", where: value}
    match = "requested symbol" if where in ("symbol", "coin") else "decimal strings or integers"
    with pytest.raises(ValueError, match=match):
        pair_trades([row], start, start + 1000, "hyperliquid", "BTC")


def test_arithmetic_uses_local_precision_and_traps_inexact_product_and_sum():
    with localcontext() as ambient:
        ambient.prec = 4
        first = Trade(0, D("1.1234567890123456789"), D(2), "B")
        bars, _ = build_bars([first], 0, 1000, 1000)
        assert bars[0].quote_volume == D("2.2469135780246913578")
        assert ambient.prec == 4 and not ambient.traps[Inexact]
        high = D("9" * 50)
        with pytest.raises(Inexact):
            build_bars([Trade(0, high, D(2), "B")], 0, 1000, 1000)
        with pytest.raises(Inexact):
            build_bars([Trade(0, D(1), high, "B"), Trade(1, D(1), D(2), "B")], 0, 1000, 1000)


def page(rows, **meta):
    return {"success": True, "data": rows, "meta": {"count": len(rows), "has_more": False, **meta}}


def cache_page(path, params, body):
    tag = hashlib.sha1(json.dumps([path, params], sort_keys=True).encode()).hexdigest()[:16]
    target = Path("data/cache") / f"{tag}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(body))
    return target


class Response:
    status_code = 200
    headers = {}

    def __init__(self, page):
        self.page = page

    def json(self):
        return self.page


def test_watermark_bypasses_existing_cache_and_counts_each_live_probe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "test-only")
    client = BarsClient()
    path, params = "/v1/lighter/trades/BTC", {"limit": 1}
    cached = cache_page(path, params, page([], finalized_through="stale"))
    previous = cached.read_bytes()
    marks = iter(("2026-12-09T23:59:59.999Z", "2026-12-10T23:59:59.999Z"))
    monkeypatch.setattr(client.session, "get", lambda *a, **kw: Response(page([], finalized_through=next(marks))))
    for day in (9, 10):
        assert client.get_fresh(path, params)["meta"]["finalized_through"] == f"2026-12-{day:02d}T23:59:59.999Z"
    assert (client.requests, client.credits, client.fetched, client.fresh_credits, client.cache_hits) == (2, 2, 2, 2, 0)
    assert cached.read_bytes() == previous and list(cached.parent.iterdir()) == [cached]
    assert client.get(path, params)["meta"]["finalized_through"] == "stale" and client.cache_hits == 1


@pytest.mark.parametrize("body,match", [
    ({"meta": {"has_more": False}}, "data list"),
    ({"data": None, "meta": {"has_more": False}}, "data list"),
    ({"data": []}, "pagination metadata"),
    ({"data": [], "meta": {"has_more": 0}}, "pagination metadata"),
    (page([{}], has_more=True), "Contradictory pagination"),
    (page([{}], next_cursor="extra"), "Contradictory pagination"),
    (page([], has_more=True, next_cursor="extra"), "Contradictory pagination"),
    (page([], count=1), "Page count"),
    (page([], symbol="ETH"), "Page symbol"),
])
@pytest.mark.parametrize("cached", [True, False])
def test_invalid_pages_fail_live_or_cached(tmp_path, monkeypatch, body, match, cached):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "test-only")
    client = BarsClient()
    path, params = "/v1/hyperliquid/trades/BTC", {"limit": 1}
    entry = cache_page(path, params, body) if cached else None
    if entry is not None:
        monkeypatch.setattr(client.session, "get", lambda *a, **kw: pytest.fail("must not refetch bad page"))
    else:
        monkeypatch.setattr(client.session, "get", lambda *a, **kw: Response(body))
    with pytest.raises(InvalidPage, match=match):
        list(client.pages(path, params))
    assert client.requests == 0
    assert sorted(Path("data/cache").iterdir()) == ([entry] if entry is not None else [])


@pytest.mark.parametrize("offset", [-1, 60_000])
def test_cli_rejects_bad_wire_rows_without_writing_files(tmp_path, monkeypatch, offset):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "test-only")
    stamp = "2026-12-10T12:00:00Z"
    monkeypatch.setattr(sys, "argv", ["second_bars.py", "--start", stamp, "--minutes", "1"])
    good = fill(1, stamp)
    bad = fill(2, second_bars.iso(utc_ms(stamp) + offset))

    def response(session, url, **kwargs):
        assert url.endswith("/trades/BTC")
        return Response(page([good, bad]))

    monkeypatch.setattr(second_bars.oxa.requests.Session, "get", response)
    with pytest.raises(SystemExit, match="outside the requested wire bounds") as exc:
        second_bars.main()
    assert exc.value.code != 0
    assert not any(path.is_file() for path in tmp_path.rglob("*"))


def test_short_window_summary_names_skipped_reference(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "test-only")
    stamp = "2026-12-10T12:00:00Z"
    start = utc_ms(stamp)
    monkeypatch.setattr(sys, "argv", ["second_bars.py", "--start", stamp, "--minutes", "0.5"])
    cache_page("/v1/hyperliquid/trades/BTC", {"start": start, "end": start + 29_999, "limit": 1000},
               page([fill(1, stamp)]))
    monkeypatch.setattr(second_bars.oxa.requests.Session, "get", lambda *a, **kw: pytest.fail("must use cache"))
    monkeypatch.setattr(second_bars, "draw_chart", lambda *args: args[-1].touch())
    second_bars.main()
    checks = json.loads(Path("output/summary.json").read_text())["checks"]
    assert checks["passed"] is True
    assert checks["skipped"] == ["one_minute_reference"]
    assert checks["one_minute_reference"]["status"] == "skipped"


@pytest.mark.parametrize("control,reason", [
    ("both null", "Expected a data list on /v1/hyperliquid/trades/BTC"),
    ("candle null", "Expected a data list on /v1/hyperliquid/candles/BTC"),
    ("both empty", "No included trades"),
    ("missing reference", "Verification failed"),
    ("render failure", "draw failed"),
])
def test_failed_or_empty_cli_preserves_existing_outputs(tmp_path, monkeypatch, capsys, control, reason):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OXARCHIVE_API_KEY", "test-only")
    stamp = "2026-12-10T12:00:00Z"
    monkeypatch.setattr(sys, "argv", ["second_bars.py", "--start", stamp, "--minutes", "1"])
    start, wire_end = utc_ms(stamp), utc_ms(stamp) + 59_999
    null = {"data": None, "meta": {"has_more": False}}
    trade, candle = fill(1, stamp), {"timestamp": stamp, "open": 100, "high": 100, "low": 100,
                                     "close": 100, "volume": 0.125, "trade_count": 1}
    trade_body = null if control == "both null" else page([] if control == "both empty" else [trade])
    candle_body = (null if control in ("both null", "candle null") else
                   page([candle] if control == "render failure" else []))
    cache_page("/v1/hyperliquid/trades/BTC", {"start": start, "end": wire_end, "limit": 1000}, trade_body)
    cache_page("/v1/hyperliquid/candles/BTC", {"start": start, "end": wire_end, "limit": 10_000,
                                              "interval": "1m"}, candle_body)
    paths = [tmp_path / name for name in ("data/hyperliquid_BTC_1s.csv", "output/summary.json",
                                           "output/hyperliquid_BTC_second_bars.png")]
    for path in paths:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"previous artefact")
    if control == "both empty":
        second_bars.main()
        assert reason in capsys.readouterr().out
    elif control == "render failure":
        def fail_render(*args):
            assert args[-1].parent != tmp_path / "output"
            raise RuntimeError("draw failed")
        monkeypatch.setattr(second_bars, "draw_chart", fail_render)
        with pytest.raises(RuntimeError, match=reason):
            second_bars.main()
    else:
        with pytest.raises(SystemExit, match=reason):
            second_bars.main()
    assert set(tmp_path.glob("data/*.csv")) | set(tmp_path.glob("output/*")) == set(paths)
    assert all(path.read_bytes() == b"previous artefact" for path in paths)
    assert not list(tmp_path.glob(".second-bars-*"))
