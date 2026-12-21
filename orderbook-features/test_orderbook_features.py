from datetime import datetime, timezone

import pytest

from orderbook_features import features, read_sample


def snapshot(bids, asks):
    return {
        "timestamp": "2026-11-09T00:00:00.500Z",
        "symbol": "xyz:GOLD",
        "bids": [{"px": px, "sz": size} for px, size in bids],
        "asks": [{"px": px, "sz": size} for px, size in asks],
    }


def test_unsorted_book_includes_exact_boundaries_and_excludes_outer_levels():
    book = snapshot([("99.5", "4"), ("99.9", "2"), ("99.499", "8")],
                    [("100.25", "5"), ("100.1", "1"), ("100.5", "3")])
    row = features(book, "hyperliquid_hip3")
    assert row["timestamp"] == datetime(2026, 11, 9, microsecond=500000, tzinfo=timezone.utc)
    assert (row["venue"], row["coin"]) == ("hyperliquid", "xyz:GOLD")
    assert (row["best_bid"], row["best_ask"], row["mid"], row["spread_bps"]) == (99.9, 100.1, 100, 20)
    assert [row[f"depth_{b}bps_bid"] for b in (10, 25, 50)] == [2, 2, 6]
    assert [row[f"depth_{b}bps_ask"] for b in (10, 25, 50)] == [1, 6, 9]
    assert row["imbalance"] == pytest.approx(1 / 3)


def test_wide_spread_has_zero_depth_and_undefined_imbalance():
    book = snapshot([("99.8", "2")], [("100.2", "1")])
    row = features(book, "lighter")
    assert row["venue"] == "lighter"
    assert row["depth_10bps_bid"] == row["depth_10bps_ask"] == 0
    assert row["imbalance"] is None
    assert row["depth_25bps_bid"] == 2


def test_crossed_quotes_keep_signed_spread_and_use_both_bounds():
    row = features(snapshot([("100.2", "2"), ("100", "3")], [("99.8", "1")]), "lighter")
    assert row["spread_bps"] == -40
    assert row["depth_10bps_bid"] == 3 and row["depth_10bps_ask"] == 0
    assert row["imbalance"] == 1


def test_checksum_before_parsing(tmp_path):
    (tmp_path / "manifest.csv").write_bytes(b"truncated")
    with pytest.raises(ValueError, match="Checksum mismatch"):
        read_sample("manifest.csv", "0" * 64, tmp_path)


def test_empty_side_is_not_zero_liquidity():
    with pytest.raises(ValueError):
        features(snapshot([], [("100", "1")]), "hyperliquid")
