"""Offline contract tests. No key or network required."""
import csv
import json
from decimal import Decimal
from types import SimpleNamespace

import pytest

import btc_flow_funding as btc
from btc_flow_funding import BAR, HOUR


def candle(volume=10, count=1):
    return dict(open=10, high=10, low=10, close=10, volume=volume / 10,
                quote_volume=volume, trade_count=count)


def flow(buy=10.0, sell=0.0):
    return dict(buy_volume=buy, sell_volume=sell)


def leg(side, crossed, **extras):
    return dict(dict(trade_id=1, price="10", size="1", crossed=crossed, side=side), **extras)


def test_grid_and_empty_slots():
    errors = []
    bars, stats = btc.flow_grid({0: candle(30, 2), BAR: candle(0, 0)},
                                {0: flow(10, 20)}, 0, HOUR, errors)
    assert errors == [dict(timestamp=btc.iso(BAR), candle_usd=0, cvd_usd=None)]
    assert list(bars) == list(range(0, HOUR, BAR))
    assert stats["bars_compared"] == 1 and stats["both_absent"] == 10
    assert stats["candle_only"] == 1
    assert bars[BAR]["routes_agree"] == "false" and bars[2 * BAR]["routes_agree"] is None
    assert bars[0]["timestamp"] == "1970-01-01T00:00:00Z"
    assert bars[0]["delta_usd"] == -10 and bars[0]["taker_buy_share"] == 1 / 3
    for t in (BAR, 2 * BAR):
        assert bars[t]["empty"] == "true"
        assert all(bars[t][k] is None for k in ("open", "high", "low", "close", "taker_buy_share"))
        assert bars[t]["delta_usd"] is None
    assert bars[BAR]["trade_count"] == bars[BAR]["quote_volume_usd"] == 0
    assert bars[2 * BAR]["trade_count"] is bars[2 * BAR]["quote_volume_usd"] is None


def test_half_open_and_cursor_even_after_empty_page():
    class Client(btc.Archive):
        def __init__(self):
            self.calls = 0

        def get(self, path, params=None, kind="rows"):
            self.calls += 1
            assert params is not None
            assert kind == "flat" and (params["start"], params["end"]) == (0, BAR - 1)
            if self.calls == 1:
                return dict(data=[], meta=dict(symbol="BTC", venue="hyperliquid", count=0, has_more=True, next_cursor="a"))
            assert params["cursor"] == "a"
            return dict(data=[dict(timestamp=0)], meta=dict(symbol="BTC", venue="hyperliquid", count=1, has_more=False))

    client = Client()
    assert list(client.rows("cvd", "BTC", 0, BAR, "5m")) == [(0, {"timestamp": 0})]
    assert client.calls == 2


@pytest.mark.parametrize("side,crossed,expected", [
    ("B", True, "buy"), ("A", True, "sell"), ("B", False, "sell"), ("A", False, "buy")])
def test_aggressor(side, crossed, expected):
    assert btc.aggressor(side, crossed) == expected


def test_pairs_single_leg_and_bar_boundary():
    bars, _ = btc.flow_grid({0: candle(), BAR: candle()}, {0: flow(), BAR: flow(0, 10)}, 0, HOUR, [])
    rows = [(0, leg("B", True)), (BAR, leg("B", False, trade_id=2)), (0, leg("A", False))]
    result = btc.reconcile(rows, bars, 0)
    assert result["single_leg"] == result["paired"] == 1
    assert result["distinct_trades"] == 2
    with pytest.raises(ValueError, match="Trade count"):
        btc.reconcile(rows[::2], bars, 0)
    with pytest.raises(ValueError, match="Trade buy"):
        btc.reconcile([(0, leg("A", True))], bars, 0)


@pytest.mark.parametrize("t,other", [(1, leg("A", False)), (0, leg("B", False)),
                                    (0, leg("A", True)), (0, leg("A", False, size="2")),
                                    (0, leg("A", False, price="9")), (0, leg("A", False, size=1.0))])
def test_bad_leg(t, other):
    with pytest.raises(ValueError):
        btc.reconcile([(0, leg("B", True)), (t, other)], {}, 0)


class ExportClient:
    requests = credits = fetched = fresh_credits = cache_hits = 0

    def receipt(self):
        return "offline"

    def rows(self, route, symbol, lo, hi, interval=None):
        pages = {"candles": {0: candle(), HOUR: candle(), 2 * HOUR: candle()},
                 "cvd": {0: flow(), HOUR: flow(10.0001), 3 * HOUR: flow(0, 20)},
                 "funding": {0: dict(funding_rate="0.001", premium="0")},
                 "trades": {0: leg("B", True)}}
        return [(lo + t, row) for t, row in pages[route].items()]


def arguments():
    return SimpleNamespace(start=None, end="2026-01-02", days=1, coin="BTC",
                           funding_start=None, no_venue_funding=True, refresh_venue=False)


def test_disagreements_export_both_routes(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    btc.DATA.mkdir()
    target = btc.export(ExportClient(), arguments())
    with (target / "hyperliquid_BTC_flow_5m.csv").open() as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["routes_agree"] == "true"
    assert [r["routes_agree"] for r in rows].count("false") == 3
    assert rows[12]["quote_volume_usd"] == "10.0" and rows[12]["taker_buy_usd"] == "10.0001"
    assert rows[24]["trade_count"] == "1" and rows[24]["taker_buy_usd"] == ""
    assert rows[36]["taker_sell_usd"] == "20.0" and rows[36]["empty"] == "false"
    assert all(rows[36][key] == "" for key in ("close", "volume_base", "quote_volume_usd", "trade_count"))
    summary = json.loads((target / "summary.json").read_text())
    issues = summary["checks"]["flow_vs_candles"]["disagreements"]
    assert issues["count"] == 3
    assert [(r["timestamp"], r["candle_usd"], r["cvd_usd"]) for r in issues["bars"]] == [
        (rows[12]["timestamp"], 10, 10.0001), (rows[24]["timestamp"], 10, None),
        (rows[36]["timestamp"], None, 20)]


@pytest.mark.parametrize("broken", ["candles", "funding", "trades"])
def test_structural_failure_writes_nothing(tmp_path, monkeypatch, broken):
    monkeypatch.chdir(tmp_path)

    class Broken(ExportClient):
        def rows(self, route, symbol, lo, hi, interval=None):
            rows = super().rows(route, symbol, lo, hi, interval)
            if route == broken:
                return [] if route == "trades" else rows + rows
            return rows

    with pytest.raises(ValueError, match="Duplicate|Trade count mismatch"):
        btc.export(Broken(), arguments())
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("stamp,more", [(-1, False), (BAR, False), (0, True)])
def test_out_of_window_or_missing_cursor(stamp, more):
    page = dict(data=[dict(timestamp=stamp)], meta=dict(symbol="BTC", venue="hyperliquid", count=1, has_more=more))
    class Client(btc.Archive):
        def __init__(self):
            pass

        def get(self, path, params=None, kind="rows"):
            return page

    with pytest.raises(ValueError, match="outside|cursor"):
        list(Client().rows("cvd", "BTC", 0, BAR, "5m"))


def test_funding_gaps_and_alignment():
    class Client:
        def rows(self, *args):
            return [(0, dict(funding_rate="-0.001", premium="0.01"))]

    grid, stats = btc.funding_grid(Client(), "BTC", 0, 2 * HOUR, False, {})
    assert stats["present"] == 1 and stats["missing_hours"] == [btc.iso(HOUR)]
    assert grid[0]["funding_rate_8h"] is None and grid[0]["funding_rate_settled_venue"] is None
    assert "venue_check" not in stats
    assert grid[HOUR]["premium"] is None and grid[HOUR][stats["rate_column"]] is None
    bars = dict.fromkeys(range(0, 2 * HOUR, BAR))
    assert btc.alignment(bars, grid, 0, 2 * HOUR)["overlap_hours"] == 2
    del bars[BAR]
    with pytest.raises(ValueError, match="12 slots"):
        btc.alignment(bars, grid, 0, 2 * HOUR)


def test_funding_settlement_alignment_and_tolerance():
    raw = {t: dict(funding_rate=x, premium="0") for t, x in
           [(1, "0.01"), (HOUR - 1, "0.03"), (HOUR + 1, "-0.01")]}
    values = btc.candidates(raw, {}, 0, 3 * HOUR)
    assert values["last_within_180s_before_utc_hour"] == {HOUR: (Decimal("0.03"), Decimal(0))}
    assert values["first_strictly_after_utc_hour_in_hour"][HOUR][0] == Decimal("-0.01")
    assert values["mean"][0][0] == values["previous_mean"][HOUR][0] == Decimal("0.02")
    for reference, expected in [("0.030000000001", 1), ("0.030000000002", 0)]:
        assert btc.differences(values["last_within_180s_before_utc_hour"], {HOUR: Decimal(reference)})["matches"] == expected


def test_floor_before_grid_and_future_end():
    args = SimpleNamespace(start="2025-03-22", end="2025-03-23", funding_start=None, coin="BTC")
    client = SimpleNamespace(rows=lambda *a: iter([(btc.ms("2025-03-22T12:00Z"), {})]))
    with pytest.raises(ValueError, match="2025-03-22T12:00:00Z"):
        btc.windows(client, args)
    args.start = "2025-03-22T12:05Z"
    with pytest.raises(ValueError, match="whole UTC hours"):
        btc.windows(client, args)
    args.end = "2999-01-01"
    with pytest.raises(SystemExit, match="future"):
        btc.windows(client, args)


def test_venue_and_archive_gaps_are_independent(monkeypatch):
    class Client:
        def rows(self, route, coin, lo, hi, interval=None):
            if interval:
                return [(0, dict(funding_rate="0.02", premium="0.01")),
                        (HOUR, dict(funding_rate="0.01", premium="0"))]
            return [(1, dict(funding_rate="0.01", premium="0.02")),
                    (HOUR - 1, dict(funding_rate="0.03", premium="0")),
                    (HOUR + 1, dict(funding_rate="0.01", premium="0"))]

    venue = {0: btc.Settlement(5, Decimal("0.01"), 1, None),
             2 * HOUR: btc.Settlement(2 * HOUR, Decimal("-0.02"), 1, None)}
    monkeypatch.setattr(btc, "settled", lambda *args: venue)
    grid, stats = btc.funding_grid(Client(), "BTC", 0, 3 * HOUR, True, {})
    assert grid[0]["funding_rate_hourly_mean"] == Decimal("0.02")
    assert grid[0]["funding_rate_settled_venue"] == Decimal("0.01")
    assert grid[0]["premium"] == Decimal("0.01") and grid[0]["funding_rate_8h"] == Decimal("0.08")
    assert grid[HOUR]["funding_rate_settled_venue"] is grid[HOUR]["funding_rate_8h"] is None
    assert grid[2 * HOUR]["funding_rate_hourly_mean"] is grid[2 * HOUR]["premium"] is None
    assert grid[2 * HOUR]["funding_rate_8h"] == Decimal("-0.16")
    assert stats["venue"]["missing_hours"] == [btc.iso(HOUR)]
    assert stats["missing_hours"] == [btc.iso(2 * HOUR)]


def test_settlement_pages_round_down_and_cache(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (btc.DATA / "cache").mkdir(parents=True)
    starts = []

    def post(url, json, **kwargs):
        starts.append(json["startTime"])
        assert json["endTime"] == 501 * HOUR - 1
        hours = range(500) if len(starts) == 1 else [500]
        return SimpleNamespace(status_code=200, json=lambda: [
            dict(coin="BTC", time=h * HOUR + 5, fundingRate="0.001") for h in hours])

    monkeypatch.setattr(btc.requests, "post", post)
    usage = dict(venue_requests=0, venue_cache_hits=0)
    for _ in range(2):
        result = btc.settled("BTC", 0, 501 * HOUR, usage)
        assert list(result) == list(range(0, 501 * HOUR, HOUR))
    assert starts == [0, 499 * HOUR + 6]
    assert usage["venue_requests"] == usage["venue_cache_hits"] == 2


def test_duplicates_and_off_grid_rejected():
    with pytest.raises(ValueError, match="Duplicate"):
        btc.indexed([(0, {}), (0, {})], BAR)
    with pytest.raises(ValueError, match="off-grid"):
        btc.indexed([(1, {})], BAR)


@pytest.mark.parametrize("prices", [dict(low=0), dict(high=-1), dict(low=11), dict(open=9), dict(close=11)])
def test_candle_range(prices):
    with pytest.raises(ValueError, match="prices"):
        btc.flow_grid({0: {**candle(), **prices}}, {}, 0, BAR, [])


def test_undefined_relative_and_missing_sample_comparisons():
    bars, stats = btc.flow_grid({0: candle(0, 0)}, {0: flow()}, 0, HOUR, [])
    assert stats["zero_quote_mismatches"] == 1 and stats["max_relative_positive_quote"] is None
    with pytest.raises(ValueError, match="Trade buy"):
        btc.reconcile([], bars, 0)
    bars, _ = btc.flow_grid({0: candle(0, 0), BAR: candle(0, 0)}, {0: flow(0)}, 0, HOUR, [])
    check = btc.reconcile([], bars, 0)
    assert check["counts_compared"] == 2
    assert check["buys_compared"] == check["sells_compared"] == check["bars_compared"] == 1
    assert bars[0]["delta_usd"] == 0 and bars[0]["taker_buy_share"] is None


def test_missing_delta_restarts_sum():
    bars = {t: dict(delta_usd=v) for t, v in enumerate([1000000, 0, None, -3000000])}
    assert list(btc.cumulative_delta(bars)) == [1, 1, None, -3]


@pytest.mark.parametrize("field,value", [("start", ""), ("funding_start", ""), ("start", "20260101"),
                                         ("start", "2026-01-01T00:00+00:00"), ("funding_start", "2026-01-01T01Z")])
def test_strict_start(field, value):
    args = arguments()
    setattr(args, field, value)
    with pytest.raises(ValueError, match="whole UTC"):
        btc.windows(None, args)


def test_probe_all_rows():
    args = arguments()
    args.start = "2025-03-22T12:00Z"
    args.funding_start = "2023-05-01"
    def rows(route, *args):
        first, step = (btc.CANDLE_FLOOR, BAR) if route == "candles" else (btc.BTC_EARLY, HOUR)
        return [(first + step, {}), (first, {})]
    assert btc.windows(SimpleNamespace(rows=rows), args)[3] == dict(
        first_candle=btc.iso(btc.CANDLE_FLOOR), first_funding_hour=btc.iso(btc.BTC_EARLY))
    with pytest.raises(ValueError, match="off-grid"):
        btc.windows(SimpleNamespace(rows=lambda *a: [(btc.CANDLE_FLOOR, {}), (1, {})]), args)
    client = btc.Archive.__new__(btc.Archive)
    client.get = lambda path, params=None, kind="rows": dict(meta=dict(count=1, has_more=True, symbol="BTC", venue="hyperliquid"),
                                 data=[dict(timestamp=btc.CANDLE_FLOOR)])
    with pytest.raises(ValueError, match="cursor"):
        btc.windows(client, args)


@pytest.mark.parametrize("field,where,value", [("interval", "row", "1m"), ("interval", "meta", "5m"),
                                                ("venue", "row", "other"), ("symbol", "meta", None),
                                                ("coin", "row", None), ("symbol", "row", None)])
def test_archive_identity(field, where, value):
    row = dict(symbol="BTC", coin="BTC", timestamp=0)
    meta = dict(count=1, has_more=False, symbol="BTC", venue="hyperliquid")
    target = row if where == "row" else meta
    if value is None:
        del target[field]
    else:
        target[field] = value
    client = btc.Archive.__new__(btc.Archive)
    client.get = lambda path, params=None, kind="rows": dict(meta=meta, data=[row])
    with pytest.raises(ValueError, match="symbol"):
        list(client.rows("funding", "BTC", 0, HOUR, "1h"))


@pytest.mark.parametrize("raw", [{}, {HOUR: dict(funding_rate="0.01", premium="0.02")}],
                         ids=["empty", "disjoint"])
def test_raw_check_requires_overlap(raw):
    hourly = {0: (Decimal("0.01"), Decimal("0.02"))}
    with pytest.raises(ValueError, match="No overlapping archive and raw funding hours to verify"):
        btc.raw_check(raw, hourly, {}, 0, 2 * HOUR)


def test_raw_hours_and_premium():
    raw = {t: dict(funding_rate="0.01", premium="0.02") for t in (0, 2 * HOUR)}
    hourly = {t: (Decimal("0.01"), Decimal("0.02")) for t in (0, HOUR)}
    d = btc.raw_check(raw, hourly, {}, 0, 3 * HOUR)
    assert d["expected_hours"] == 3 and d["coverage"] == "partial"
    assert d["raw_rows_per_hour"] == {1: 2, 0: 1}
    assert d["archive_only_hours"] == [btc.iso(HOUR)] and d["raw_only_hours"] == [btc.iso(2 * HOUR)]
    assert d["premium_vs_raw_mean"]["matches"] == 1
    raw[0]["premium"] = "0.01"
    with pytest.raises(ValueError, match="premiums"):
        btc.raw_check(raw, hourly, {}, 0, 3 * HOUR)


def test_btc_period_change_and_event_times(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (btc.DATA / "cache").mkdir(parents=True)
    h = btc.FIRST_HOURLY
    times = [h - 9 * HOUR, h - HOUR, h, h + 2 * HOUR]
    rows = [dict(coin="BTC", time=t + 1500, fundingRate="0.0001" if t < h else "0.0000125", premium="0")
            for t in times]
    monkeypatch.setattr(btc.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: rows))
    client = SimpleNamespace(rows=lambda *a: [(t, dict(funding_rate="0.0000125", premium="0")) for t in times])
    grid, info = btc.funding_grid(client, "BTC", times[0], times[-1] + HOUR, True, dict(venue_requests=0))
    assert [grid[t]["settlement_period_hours"] for t in times] == [8, 8, 1, 1]
    assert {grid[t]["funding_rate_8h"] for t in times} == {Decimal("0.0001")}
    assert grid[h]["settlement_time_ms"] == h + 1500 and grid[h]["settlement_offset_gt_1s"]
    assert info["venue"]["archive_vs_settled"]["compared"] == 2
    assert info["venue_check"]["vs_settlements"]["mean"]["compared"] == 2
    assert info["venue"]["hourly_internal_gaps"] == [btc.iso(h + HOUR)]
    assert info["venue"]["between_eight_hour_events"] == 7
    assert info["venue"]["transition_scale_check"]["early"]["as_8h"] == 2
    assert btc.period_hours("ETH", h - HOUR) is None
    assert btc.period_hours("BTC", btc.BTC_EARLY - 8 * HOUR) is None


@pytest.mark.parametrize("first", [[], [dict(coin="BTC", time=1, fundingRate="0")],
                                   [dict(coin="BTC", time=1.2, fundingRate="0")]])
def test_bad_or_truncated_venue_page(first, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (btc.DATA / "cache").mkdir(parents=True)
    pages = iter([first, []])
    monkeypatch.setattr(btc.requests, "post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: next(pages)))
    with pytest.raises(ValueError, match="truncated|integer"):
        btc.settled("BTC", 0, 2 * HOUR, dict(venue_requests=0))
    assert all(json.loads(f.read_text()) for f in (btc.DATA / "cache").iterdir())


def test_refresh_venue(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (btc.DATA / "cache").mkdir(parents=True)
    values = iter(["1", "2"])
    def post(*a, **k):
        return SimpleNamespace(status_code=200, json=lambda: [dict(coin="BTC", time=2, fundingRate=next(values))])
    monkeypatch.setattr(btc.requests, "post", post)
    usage = dict(venue_requests=0, venue_cache_hits=0)
    assert [btc.settled("BTC", 0, HOUR, usage, refresh)[0].value for refresh in (False, True, False)] == [1, 2, 2]


def test_complete_run_publication_and_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    def draw(path, *args):
        path.write_bytes(b"test")
    monkeypatch.setattr(btc, "chart", draw)
    args = arguments()
    first = btc.export(ExportClient(), args)
    args.end = "2026-01-03"
    second = btc.export(ExportClient(), args)
    args.coin = "ETH"
    third = btc.export(ExportClient(), args)
    assert len({first, second, third}) == 3
    def snapshot():
        return {p: p.read_bytes() for p in (btc.DATA / "exports").glob("*/*")}
    previous = snapshot()
    assert len(previous) == 12
    def interrupt(*args):
        raise OSError("interrupted publication")
    monkeypatch.setattr(btc.Path, "rename", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        btc.export(ExportClient(), args)
    assert previous == snapshot()


@pytest.fixture
def chart_lines(monkeypatch):
    import matplotlib.axes
    lines = []
    plot = matplotlib.axes.Axes.plot
    def trace(ax, x, y, **kwargs):
        drawn = plot(ax, x, y, **kwargs)
        lines.extend(drawn)
        return drawn
    monkeypatch.setattr(matplotlib.axes.Axes, "plot", trace)
    return lines


@pytest.mark.parametrize("venue", [True, False])
def test_chart_times(chart_lines, tmp_path, venue):
    bars = {t: dict(close=100, delta_usd=10) for t in range(0, 2 * HOUR, BAR)}
    column = "funding_rate_settled_venue" if venue else "funding_rate_hourly_mean"
    funding = {t: {column: 0.0001, "settlement_time_ms": t + 5 if venue else None} for t in (0, HOUR)}
    src = dict(rate_column=column)
    summary = dict(flow={}, coin="BTC", funding=dict(venue=src) if venue else src)
    btc.chart(tmp_path / "chart.png", bars, funding, summary, False)
    traces = [list(line.get_xdata()) for line in chart_lines]
    assert traces[0] == traces[1] == [btc.utc(t + BAR) for t in bars]
    assert traces[2] == [btc.utc(t + (5 if venue else HOUR)) for t in funding]


@pytest.mark.parametrize("venue", [True, False])
def test_one_hour_funding_marker(chart_lines, tmp_path, venue):
    bars = {t: dict(close=100, delta_usd=10) for t in range(0, HOUR, BAR)}
    column = "funding_rate_settled_venue" if venue else "funding_rate_hourly_mean"
    funding = {0: {column: 0.0001, "settlement_time_ms": 0 if venue else None}}
    src = dict(rate_column=column)
    summary = dict(flow={}, coin="BTC", funding=dict(venue=src) if venue else src)
    btc.chart(tmp_path / "chart.png", bars, funding, summary, False)
    rates = chart_lines[2]
    assert list(rates.get_xdata()) == [btc.utc(0 if venue else HOUR)]
    assert list(rates.get_ydata()) == [1.0]
    assert rates.get_marker() == "o" and rates.get_markevery() == [0]
    assert not rates.get_clip_on()


def test_chart_marks_only_isolated_observations(chart_lines, tmp_path):
    bars: dict[int, dict[str, int | None]] = {t: dict(close=100, delta_usd=10) for t in range(0, 5 * HOUR, BAR)}
    for t in (BAR, 3 * BAR):
        bars[t] = dict(close=None, delta_usd=None)
    bars[2 * BAR]["delta_usd"] = 0
    column = "funding_rate_hourly_mean"
    funding = {i * HOUR: {column: value} for i, value in enumerate([0.001, 0.001, None, 0, None])}
    summary = dict(flow={}, coin="BTC", funding=dict(rate_column=column))
    btc.chart(tmp_path / "chart.png", bars, funding, summary, False)
    assert all(line.get_marker() == "o" for line in chart_lines)
    assert [line.get_markevery() for line in chart_lines] == [[0, 2], [0, 2], [3]]
