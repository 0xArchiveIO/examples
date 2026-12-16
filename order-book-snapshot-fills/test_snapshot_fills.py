"""Synthetic replay checks and aggregate-only checks of the published run."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import snapshot_fills as sf


def book():
    return {"B": {99: (1, 2), 98: (3, 1)}, "A": {101: (1, 1), 102: (2, 1)}}


def checkpoint(bid=1.0):
    return dict(bids=[dict(px=99, sz=bid, n=2)], asks=[dict(px=101, sz=2, n=1)],
                bid_levels=1, ask_levels=1, total_bid_size=bid, total_ask_size=2)


def change(t, block, px=99, qty=2):
    return t, dict(side="B", price=px, size=qty, count=2 if qty else 0, block_number=block)


def test_replace_then_delete():
    levels = book()
    sf.apply(levels, (1, 2, "A", 101, .5, 3))
    assert levels["A"][101] == (.5, 3)
    sf.apply(levels, (2, 3, "A", 101, 0, 0))
    assert 101 not in levels["A"]


def test_matching_prices_counts_and_size_tolerance():
    row = checkpoint()
    cp = sf.checkpoint(row)
    assert sf.matches(sf.checkpoint(checkpoint(1 + 1e-10)), cp, row)
    assert not sf.matches(sf.checkpoint(checkpoint(1 + 2e-9)), cp, row)
    for wrong in [{99: (1, 3)}, {98: (1, 2)}]:
        assert not sf.matches({**cp, "B": wrong}, cp, row)


def test_l2_wins_and_only_deeper_l4_prices_are_used():
    row = dict(checkpoint(), bid_levels=2, total_bid_size=4)
    snap = dict(coin="BTC", timestamp=sf.iso(0), bids=[dict(price=99, size=5),
                dict(price=98, size=3)], asks=[dict(price=101, size=1)])
    h = SimpleNamespace(get=lambda *args: dict(data=snap, meta=dict(count=3)))
    assert sf.seed(h, 0, row, sf.checkpoint(row))["B"] == {99: (1, 2), 98: (3, 1)}
    row["total_bid_size"] = 5
    with pytest.raises(ValueError, match="tail"):
        sf.seed(h, 0, row, sf.checkpoint(row))


def test_checkpoint_includes_boundary_and_reseeds_after_mismatch():
    cps = [(0, checkpoint()), (1000, checkpoint(3)), (2000, checkpoint(3))]
    h = SimpleNamespace(rows=lambda *args: [change(1000, 5)])
    *_, issues, proof = sf.verify(h, cps, 500, 1500)
    assert issues == [{"checkpoint_mismatch"}, set()]
    assert proof["unverified_share"] == .5 and proof["matched"] == 1
    cps[1:] = [(1000, checkpoint(2)), (2000, checkpoint(2))]
    assert sf.verify(h, cps, 0, 2000)[-1]["matched_before_boundary"] == 1


@pytest.mark.parametrize("rows", [
    [change(1, 2), change(2, 1)], [change(1, 1), change(1, 1)],
    [change(2, 2), change(1, 1)], [change(1, 1), change(2, 1)]])
def test_duplicate_and_out_of_order(rows):
    assert sf.changes(iter(rows), [0, 3])[1] == [{"order_or_duplicate"}]


def test_tied_blocks_are_ordered():
    rows = [change(1, 2, 98), change(1, 2), change(1, 3, qty=5)]
    events, issues = sf.changes(rows, [0, 2])
    assert issues == [set()]
    assert [b.book["B"][99][0] for _, b, _ in
            sf.timeline([0, 1], [0, 2], [book()], events, issues)] == [1, 5]
    assert sf.changes(rows, [0, 1, 2])[1] == [{"ambiguous_boundary"}] * 2


def test_gap_threshold():
    h = SimpleNamespace(rows=lambda *args: [])
    for width in [2000, 2001]:
        proof = sf.verify(h, [(0, checkpoint()), (width, checkpoint())], 0, width)[-1]
        assert proof["unverified_intervals"] == int(width > 2000)


@pytest.mark.parametrize("side,limit,displayed", [("buy", 102, 3), ("sell", 98, 4)])
def test_walk_and_partial(side, limit, displayed):
    b = sf.Ladder(book())
    order = sf.quote(b, 0, side, 200)
    assert order is not None
    assert (order.limit, order.btc, order.displayed) == (limit, 2, displayed)
    b.update((10, 1, "A" if side == "buy" else "B", limit, 0, 0))
    f = sf.execute(order, 10, b, [])
    assert f.ratio == .5 and f.missing_usd == limit
    assert sf.summarize([f], 2)["median_fill_ratio"] == .5


def test_attribution_cap_and_direction():
    order = sf.Order(5, "buy", 200, 2, 101, 2)
    tape = [(5, "buy", 99, 1), (6, "sell", 101, 2), (7, "buy", 102, 1),
            (8, "buy", 101, .2), (9, "buy", 100, 3)]
    assert sf.execute(order, 8, sf.Ladder(book()), tape).attributed_usd == pytest.approx(20.2)
    assert sf.execute(order, 9, sf.Ladder(book()), tape).attributed_usd == 101
    assert sf.prints(tape, 5, 8, "sell", 101) == [(6, 2)]


def test_bounds_and_uncapped_favorable_depth():
    b = sf.Ladder(book())
    o = sf.quote(b, 0, "buy", 100)
    b.update((1, 2, "A", 101, 3, 2))
    more = sf.execute(o, 1, b, [])
    b.update((2, 3, "A", 101, 0, 0))
    less = sf.execute(o, 2, b, [])
    r = sf.summarize([more, less], 4)
    assert r["unknown"] == 2 and r["overstated_share"] == r["favorable_share"] == .5
    assert (r["lower"], r["upper"]) == (.25, .75)
    assert sf.summarize([], 4)["overstated_share"] is None


def test_unknown_at_either_endpoint_and_final_arrival():
    replay = ([0, 250, 500, 1250], [book()] * 3, [[], [], []], [set(), {"gap"}, set()])
    rows, *_ = sf.sample(replay, {}, [], 0, 1000, [0, 1], [100], 250)
    assert [r["unknown"] for r in rows] == [2, 2, 1, 1]


def test_pairing_and_single_maker():
    r = dict(trade_id=1, side="B", crossed=True, price="100", size="1")
    maker = dict(r, side="A", crossed=False)
    tape, stats = sf.trades([(1, r), (1, maker), (2, dict(r, trade_id=2, crossed=False))])
    assert tape == [(1, "buy", 100, 1), (2, "sell", 100, 1)]
    assert stats["paired"] == stats["single_leg"] == 1
    for t, m in [(2, maker), (1, r), (1, dict(maker, size="2")), (1, dict(maker, crossed=True))]:
        with pytest.raises(ValueError):
            sf.trades([(1, r), (t, m)])


def test_millisecond_precision_and_offsets():
    expected = sf.ms("2026-12-15T14:00:00.123Z")
    assert expected == sf.ms("2026-12-15T09:00:00.1230000-05:00")
    for fraction in ("1234", "1230009"):
        with pytest.raises(ValueError, match="millisecond"):
            sf.ms(f"2026-12-15T14:00:00.{fraction}Z")


def test_gap_across_checkpoint_and_both_edges():
    cps = [(0, checkpoint()), (2000, checkpoint(2)), (4000, checkpoint(2))]
    h = SimpleNamespace(rows=lambda *args: [change(500, 1), change(3500, 2)])
    *_, issues, proof = sf.verify(h, cps, 0, 4000)
    assert issues == [{"gap"}, {"gap"}]
    assert proof["max_diff_gap_ms"] == 3000
    assert proof["seed_to_first_change_ms"] == proof["last_change_to_checkpoint_ms"] == 500


def test_check_complete_seed_and_ambiguous_initial_boundary():
    row = dict(checkpoint(), total_ask_size=3)
    with pytest.raises(ValueError, match="totals"):
        sf.seed(None, 0, row, sf.checkpoint(row))
    with pytest.raises(ValueError, match="crossed"):
        sf.checkpoint(dict(checkpoint(), bids=[dict(px=102, sz=1, n=1)]))
    events, issues = sf.changes([change(0, 1), change(0, 2), change(1, 3)], [0, 2])
    assert issues == [{"ambiguous_boundary"}] and len(events[0]) == 1
    assert sf.changes([change(1, 3), change(1, 3, 98)], [0, 2])[1][0]


def observation(t, source="node", **fields):
    return dict(timestamp=sf.iso(t), symbol="BTC", source=source, **fields)


def page(rows, cursor=None):
    return dict(data=rows, meta=dict(count=len(rows), has_more=cursor is not None, next_cursor=cursor))


def pages(*responses):
    h = sf.History(None, None)
    seq = iter(responses)
    h.get = lambda name, query: next(seq)
    return h


@pytest.mark.parametrize("route", ["checkpoints", "diffs", "native", "trades"])
def test_wire_window_for_each_route(route):
    h = sf.History(None, None)
    source = [observation(t) for t in (9, 10, 19, 20)]

    def fetch(name, query):
        assert name == route and query["end"] == 19
        assert query["start"] == (10 if name == "diffs" else 9)
        # Positive IDs at the wire start survive the compound cursor.
        lo = query["start"] + int(name in ("native", "checkpoints"))
        return page([r for r in source if lo <= sf.ms(r["timestamp"]) <= query["end"]])

    h.get = fetch
    assert [t for t, _ in h.rows(route, 10, 20)] == [10, 19]
    with pytest.raises(ValueError, match="range"):
        list(pages(page(source[-1:])).rows(route, 10, 20))


def test_split_native_tie_and_terminal_page():
    a, b, c, d = observation(10), observation(12), observation(12, "venue"), observation(19)
    h = pages(page([a, b], "12"), page([b, c, d], "19"), page([d]))
    assert [r for _, r in h.rows("native", 10, 20)] == [a, b, c, d]
    for bad in ([], [d], [c, d], [b, b], [dict(b, bids=[]), c, d], [a, b, c]):
        with pytest.raises(ValueError):
            list(pages(page([a, b], "12"), page(bad)).rows("native", 10, 20))
    with pytest.raises(ValueError, match="capacity"):
        list(pages(page([a], "10")).rows("native", 10, 20))
    with pytest.raises(ValueError, match="stuck"):
        list(pages(page([a, b], "12"), page([b, c], "12")).rows("native", 10, 20))


def test_split_diff_block_and_trade_legs():
    a, b = [observation(10) | change(10, 5, px)[1] for px in (98, 99)]
    h = pages(page([a], "next"), page([b]))
    events, issues = sf.changes(h.rows("diffs", 10, 20), [9, 20])
    assert issues == [set()] and len(events[0]) == 2
    maker = observation(19, trade_id=1, side="B", crossed=False, price=101, size=2)
    taker = dict(maker, side="A", crossed=True)
    h = pages(page([maker], "next"), page([taker]))
    tape, stats = sf.trades(h.rows("trades", 10, 20))
    assert tape == [(19, "sell", 101, 2)] and stats["all_observed_ids_paired"]


@pytest.mark.parametrize("side,better,worse", [("buy", 99, 101), ("sell", 101, 99)])
def test_aggressor_boundaries(side, better, worse):
    tape = [(t, side, 100, 1) for t in (0, 10, 11)]
    tape += [(5, side, better, 2), (6, side, worse, 3)]
    assert sf.prints(sorted(tape), 0, 10, side, 100) == [(5, 2), (10, 1)]


@pytest.mark.parametrize("arrival", [125, 250])
@pytest.mark.parametrize("bad", [[("B", 102, 1)], [("A", 101, 0), ("A", 102, 0)]])
def test_invalid_arrival_only_or_final(arrival, bad):
    events = [(arrival, 1, side, px, qty, int(bool(qty))) for side, px, qty in bad]
    replay = ([0, 501], [book()], [events], [set()])
    _, _, total, *_ = sf.sample(replay, {}, [], 0, 250, [0], [100], arrival)
    assert total["unknown"] == 2 and total["invalid_sample_times"] == 1
    assert (total["lower"], total["upper"]) == (0, 1)


def test_no_shortfall_and_thin_snapshots_are_not_unknown():
    replay = ([0, 501], [book()], [[]], [set()])
    _, pooled, total, _, fills = sf.sample(replay, {}, [], 0, 250, [5], [100, 500_000], 250)
    assert pooled[0]["overstated_share"] == 0 and pooled[1]["lower"] is None
    assert total["snapshot_insufficient"] == 2 and total["verified"] == 2
    assert total["trade_cap_share"] is None and total["unknown"] == 0
    assert sf.episode(fills, replay, [], 250, 250) == (None, None)


@pytest.mark.parametrize("stamp,wrong", [(0, (98, 101)), (125, (99, 102))])
def test_reference_disagreement_at_poll_or_arrival(stamp, wrong):
    replay = ([0, 501], [book()], [[]], [set()])
    native = {stamp: [("node", wrong), ("venue", (99, 101))]}
    _, _, total, cross, _ = sf.sample(replay, native, [], 0, 500, [0], [100], 125)
    assert cross["snapshots"] == cross["verified_snapshots"] == 2
    assert cross["matched"] == cross["verified_matched"] == 1
    assert total["unknown"] == total["verified"] == 2
    assert total["snapshot_insufficient"] == 0


def test_episode_skips_largest_shortfall_with_invalid_intermediate_book():
    seed = {"B": {49_999: (10, 1)}, "A": {50_001: (10, 1)}}
    events = [(250, 1, "A", 50_001, 1, 1),
              (1000, 2, "B", 50_001, 1, 1),  # Locked after arrival, before path end.
              (1100, 3, "B", 50_001, 0, 0),
              (5000, 4, "A", 50_001, 10, 1),
              (5250, 5, "A", 50_001, 4, 1)]
    replay = ([0, 10001], [seed], [events], [set()])
    first, second = [sf.quote(sf.Ladder(seed), p, "buy", 500_000) for p in (0, 5000)]
    assert first is not None and second is not None
    fills = [sf.Fill(first, 250, 1, .1, 9 * first.limit, 0),
             sf.Fill(second, 5250, 4, .4, 6 * second.limit, 0)]
    results = {(5, 500_000, "buy"): fills, (5, 500_000, "sell"): []}
    assert sf.episode(results, replay, [], 5000, 250) == (None, None)
    event, depths = sf.episode(results, replay, [], 10000, 250)
    assert event is not None and event["poll"] == sf.iso(5000)
    assert depths == {5000: 10, 5250: 4, 10000: 4}


def test_episode_crop_and_right_closed_buckets():
    replay = ([0, 6001], [book()], [[(1, 1, "A", 101, 0, 0)]], [set()])
    order = sf.Order(0, "buy", 500_000, 1, 101, 1)
    tape = [(t, "buy", 101, 1) for t in (0, 250, 250, 251, 750, 751, 5000)]
    for x in (250, 5000):
        fill = sf.Fill(order, x, 0, 0, 101, 101)
        results = {(5, 500_000, "buy"): [fill], (5, 500_000, "sell"): []}
        e, trace = sf.episode(results, replay, tape, 6000, 250)
        assert e is not None and trace is not None
        assert isinstance(e["trades_per_bucket"], list)
        assert sf.ms(e["chart_end"]) == min(x + 500, max(trace))
        assert e["qualifying_trades_in_path"] == 6
        assert e["trades_per_bucket"][:3] == [2, 1, 1]
        assert e["qualifying_trades_in_chart"] == (4 if x == 250 else 6)


def test_reuse_client_and_restore_after_exception(monkeypatch):
    original = lambda: None
    c = SimpleNamespace(session=SimpleNamespace(send=original), requests=11, fetched=4,
                        cache_hits=7, credits=13, fresh_credits=4)

    def get(*args):
        c.session.send()
        c.requests += 1
        c.fetched += 1
        c.credits += 2
        c.fresh_credits += 2
        return {"success": True}

    def one_page(h, *args):
        h.get("native", {})
        with pytest.raises(ValueError, match="target"):
            h.get("native", {})
        return {"usage": h.receipt()}, None

    c.get = get
    monkeypatch.setattr(sf, "_study", one_page)
    args = (sf.iso(0), 1, [5], [500_000], 250)
    for _ in range(2):
        summary, _ = sf.study(*args, budget=1, client=c)
        r = summary["usage"]
        assert r["live_requests"] == r["fetched_pages"] == r["pages_if_cache_empty"] == 1
        assert r["credits_this_run"] == r["credits_if_cache_empty"] == 2
        assert r["cache_hits"] == 0 and c.session.send is original
    with pytest.raises(ValueError, match="target"):
        sf.study(*args, budget=0, client=c)
    assert c.session.send is original


def published():
    return json.loads(Path(__file__).with_name("summary.json").read_text())


def test_missing_rates_and_last_success(tmp_path, monkeypatch):
    data = published()
    data["episode"] = None
    for r in data["pooled"]:
        r.update(sf.summarize([], 1))
    out = sf.publish(data, None, tmp_path)
    assert (out / "overstatement_by_interval.png").exists()
    assert not (out / "example_episode.png").exists()
    assert json.loads((out / "summary.json").read_text())["run_id"] == out.name
    manifest = tmp_path / "current.json"
    assert json.loads(manifest.read_text())["run_id"] == out.name

    replace = Path.replace

    def interrupt(path, target):
        if target == manifest:
            raise RuntimeError("Interrupted")
        return replace(path, target)

    monkeypatch.setattr(Path, "replace", interrupt)
    with pytest.raises(RuntimeError, match="Interrupted"):
        sf.publish(data, None, tmp_path)
    assert json.loads(manifest.read_text())["run_id"] == out.name


def test_chart_inputs_and_date():
    import charts
    assert charts.label(1_000_001) != charts.label(1_000_002)
    assert charts.rate(None) == "N/A"
    assert charts.window(dict(start=sf.iso(0), end=sf.iso(86400000))) == (
        "[1970-01-01 00:00, 1970-01-02 00:00) UTC")
    with pytest.raises(ValueError, match="three"):
        sf.study(sf.iso(0), 1, [5], [1, 2, 3, 500_000], 250)


def test_published_results():
    data = published()
    assert data["parameters"]["start"] == "2026-12-15T14:00:00.000+00:00"
    total = data["overall"]
    assert (total["decisions"], total["verified"], total["unknown"]) == (345600, 339012, 6588)
    assert (total["overstated"], total["favorable"]) == (130236, 175239)
    assert total["snapshot_insufficient"] == total["invalid_sample_times"] == 0
    assert len(data["pooled"]) == 12 and len(data["by_side"]) == 24
    for side in data["by_side"]:
        assert side["decisions"] == 14400
        assert side["unknown"] == {0: 245, 1: 247, 5: 263, 30: 343}[side["delta_s"]]
    counts = ("verified", "unknown", "decisions", "snapshot_insufficient", "overstated", "favorable")
    for group in data["pooled"]:
        sides = [s for s in data["by_side"] if (s["delta_s"], s["size_usd"]) ==
                 (group["delta_s"], group["size_usd"])]
        assert {s["side"] for s in sides} == {"buy", "sell"}
        for key in counts:
            assert group[key] == sum(s[key] for s in sides)
        if group["delta_s"] == 5 and group["size_usd"] == 500_000:
            assert group["overstated"] == 12528
    for key in counts:
        assert total[key] == sum(g[key] for g in data["pooled"])
    for r in data["by_side"] + data["pooled"] + [total]:
        assert r["overstated_share"] == r["overstated"] / r["verified"]
        assert r["lower"] == r["overstated"] / r["decisions"]
        assert r["upper"] == (r["overstated"] + r["unknown"]) / r["decisions"]
    e = data["episode"]
    assert e["candidates"] == 12508 and e["qualifying_trades_in_path"] == 25
    assert e["qualifying_trades_in_chart"] == sum(e["trades_per_bucket"]) == 23
    assert e["qualifying_times_in_chart"] == 12
    for k in ("usage", "empty_cache", "rerun"):
        u = data[k]
        assert u["pages_if_cache_empty"] == sum(u["pages_by_route"].values()) == 2279
        assert u["credits_if_cache_empty"] == sum(u["credits_by_route_if_cache_empty"].values()) == 2379
    assert data["empty_cache"]["live_requests"] == data["rerun"]["cache_hits"] == 2279
    assert data["rerun"]["live_requests"] == 0
