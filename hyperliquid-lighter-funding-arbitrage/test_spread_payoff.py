"""Offline checks for the funding spread payoff."""
import pytest

from spread_payoff import HL, LT, meets_floor, one_side_usd, score, starts


@pytest.mark.parametrize("gap, future, short, paid", [
    (0.002, 0.0001, HL, 24),
    (-0.002, -0.0001, LT, 24),
    (-0.002, 0.0001, LT, -24),
])
def test_direction_and_payoff_excludes_entry(gap, future, short, paid):
    hl = {h: future for h in range(1, 25)}
    hl[0] = gap
    result = score({"BTC": (hl, dict.fromkeys(hl, 0))}, {}, 0, 25,
                   top=1, days_held=1, min_oi=0)
    pick, = result["by_start"][0]["picks"]
    assert (pick["short"], pick["showed_bps"], pick["paid_bps"]) == (short, 480, paid)
    assert result["share_above_fee"] == (paid > 9)
    assert result["share_below_zero"] == (paid < 0)


def test_lookback_sets_side_but_showed_uses_entry_gap():
    hl = {h: 0.0001 for h in range(25)} | {-1: -0.0003}
    result = score({"BTC": (hl, dict.fromkeys(hl, 0))}, {}, 0, 25,
                   top=1, days_held=1, min_oi=0, rank_hours=2)
    pick, = result["by_start"][0]["picks"]
    assert (pick["short"], pick["showed_bps"], pick["paid_bps"]) == (LT, 24, -24)
    del hl[-1]
    result = score({"BTC": (hl, dict.fromkeys(hl, 0))}, {}, 0, 25,
                   top=1, days_held=1, min_oi=0, rank_hours=2)
    assert result["starts"] == 0


def test_missing_hour_skips_contract_and_short_start():
    hl = dict.fromkeys(range(25), 0.0001)
    lt = dict.fromkeys(hl, 0)
    del lt[24]
    result = score({"BAD": (hl, lt), "GOOD": (hl, dict.fromkeys(hl, 0))}, {},
                   0, 25, top=2, days_held=1, min_oi=0)
    assert (result["starts"], result["skipped_starts"], result["picks"]) == (0, 1, 0)
    assert result["eligible_per_start"] == {"min": 1, "median": 1, "max": 1}


def test_floor_units_and_latest_row_on_both_venues():
    hl = one_side_usd(HL, {"open_interest": "40000", "mark_price": "50"})
    lt = one_side_usd(LT, {"open_interest": "1000000", "mark_price": "50"})
    assert hl == lt == 1_000_000
    rates = {"BTC": (dict.fromkeys(range(25), 1e-4), dict.fromkeys(range(25), 0))}
    oi = {"BTC": ({-72: hl}, {-5: lt})}
    assert score(rates, oi, 0, 25, top=1, days_held=1)["picks"] == 1
    oi["BTC"][1][-1] = 999_999
    assert score(rates, oi, 0, 25, top=1, days_held=1)["picks"] == 0
    assert not meets_floor({-73: 1_000_000, 0: 1_000_000}, 0, 1_000_000)


def test_starts_do_not_overlap_and_last_settlement_excludes_end():
    assert list(starts(0, 505, 168)) == [0, 168, 336]
    assert list(starts(0, 504, 168)) == [0, 168]
