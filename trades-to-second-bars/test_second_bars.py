from decimal import Decimal as D

import pytest

from second_bars import (Bar, ChartSpan, Trade, aggregate, build_bars, chart_details,
                         chart_selection, interval_checks, minute_check, pair_trades, utc_ms, write_csv)


def fill(tid, stamp, side="B", crossed=True, price="100", size="0.125"):
    return {"trade_id": tid, "timestamp": stamp, "side": side, "crossed": crossed,
            "price": price, "size": size}


def test_boundary_tie_half_open_and_rollups(tmp_path):
    start = utc_ms("2026-12-10T12:00:00Z")
    end = start + 60_000
    tied = "2026-12-10T12:00:15.000Z"
    rows = [fill(1, "2026-12-10T12:00:00.010Z"), fill(3, tied, price="101"),
            fill(3, tied, "A", False, price="101"), fill(2, tied, "B", False, price="102"),
            fill(4, "2026-12-10T12:01:00Z", price="999")]
    trades, stats = pair_trades(rows, start, end, "hyperliquid")
    assert stats["rows_in_window"] == 4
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
    assert chart_selection(trades, bars[1], start, end) == ChartSpan(start, start + 30_000, trades[1], True)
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
    ("A", False, "0.125", "2026-12-10T12:01:00.000Z"),
])
def test_malformed_pair_stops(other_side, other_crossed, size, other_stamp):
    start = utc_ms("2026-12-10T12:00:00Z")
    one = fill(1, "2026-12-10T12:00:00.100Z")
    two = fill(1, other_stamp, other_side, other_crossed, size=size)
    with pytest.raises(ValueError, match="Trade pairing failed"):
        pair_trades([one, two], start, start + 60_000, "hyperliquid")


def test_lighter_non_candle_types_excluded():
    stamp = "2026-12-10T12:00:00Z"
    start = utc_ms(stamp)
    rows = [dict(fill(i, stamp), source="bucket", is_maker=False, trade_type=kind)
            for i, kind in enumerate(("trade", "liquidation", "deleverage", "market_settlement"))]
    trades, stats = pair_trades(rows, start, start + 1, "lighter")
    assert len(trades) == 2
    assert stats["excluded_trade_ids"] == 2
    assert stats["trade_types_by_id"] == {row["trade_type"]: 1 for row in rows}


def test_minute_comparison_records_roundoff_and_real_mismatch():
    class Client:
        def pages(self, path, params, kind):
            assert path == "/v1/hyperliquid/candles/BTC"
            assert params == {"interval": "1m", "start": start, "end": end - 1, "limit": 10_000}
            assert kind == "candles"
            yield candle

    stamp = "2026-12-10T12:00:00Z"
    start = utc_ms(stamp)
    end = start + 60_000
    candle = {"timestamp": stamp, "open": 100, "high": 100, "low": 100, "close": 100,
              "volume": 0.12500000000000003, "trade_count": 1}
    trades, _ = pair_trades([fill(1, stamp)], start, end, "hyperliquid")
    bars, _ = build_bars(trades, start, end, 1000)
    check = minute_check(Client(), "hyperliquid", "BTC", bars, start, end)
    assert check["status"] == "pass" and check["exact_matches"] == 0
    assert check["rounding_only_matches"][0]["differences"]["volume"]["derived"] == D("0.125")
    candle["volume"] = 0.126
    candle["trade_count"] = 2
    check = minute_check(Client(), "hyperliquid", "BTC", bars, start, end)
    assert check["status"] == "fail" and check["matches"] == 0
    assert check["mismatches"][0]["differences"]["trade_count"] == {"derived": 1, "archive": 2}


def test_tiny_partial_empty_window_keeps_slot_without_candle_request():
    start = utc_ms("2026-12-10T12:00:41.201Z")
    end = start + 600
    bars, _ = build_bars([], start, end, 1000)
    assert bars == {start - 201: Bar()}
    assert aggregate(bars, start, end, 5000) == {start - 1201: Bar()}
    assert minute_check(None, "hyperliquid", "BTC", bars, start, end)["status"] == "skipped"
    assert chart_selection([], bars, start, end) is None
