"""Pot computation (cahier des charges §7): worked examples, then properties."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.finance.pot import PotError, Prize, commission_of, settle, ticket

# --- Worked examples ----------------------------------------------------------


def test_ticket_example_from_specification() -> None:
    # Duel Tsabo Sivy at 1 000 Ar, commission 800 bps (§7).
    t = ticket(stake=1_000, players=2, commission_bps=800)
    assert (t.total_pot, t.commission, t.net_win, t.profit) == (2_000, 160, 1_840, 840)


def test_duel_winner_takes_net_pot() -> None:
    s = settle({1: 1_000, 2: 1_000}, 800, [Prize(100, (2,))])
    assert s.commission == 160
    assert dict(s.payouts) == {1: 0, 2: 1_840}


def test_commission_rounds_down() -> None:
    # 3 x 500 = 1 500; 1 500 x 0.0833 = 124.95 -> 124
    assert commission_of(1_500, 833) == 124


def test_poker_six_players_65_35() -> None:
    stakes = dict.fromkeys(range(1, 7), 5_000)  # 30 000 Ar
    s = settle(stakes, 1_000, [Prize(65, (4,)), Prize(35, (2,))])
    assert s.net_pot == 27_000
    assert s.payouts[4] == 17_550
    assert s.payouts[2] == 9_450
    assert s.paid_out + s.commission == 30_000


def test_shared_prize_remainder_goes_to_smallest_seat() -> None:
    # Net pot 1 001 split in 3: 333 each, 2 Ar left over -> seat 2 (smallest winner).
    s = settle({1: 1_001, 2: 0, 3: 0, 4: 0}, 0, [Prize(100, (4, 2, 3))])
    assert dict(s.payouts) == {1: 0, 2: 335, 3: 333, 4: 333}


def test_domino_2v2_partners_share_equally() -> None:
    s = settle(dict.fromkeys(range(1, 5), 2_000), 800, [Prize(100, (1, 3))])
    assert s.net_pot == 7_360
    assert (s.payouts[1], s.payouts[3]) == (3_680, 3_680)


def test_loto_card_can_win_several_tiers() -> None:
    stakes = {1: 1_500, 2: 500, 3: 1_000, 4: 500, 5: 1_500}  # 10 cards x 500 Ar
    prizes = [Prize(15, (3,)), Prize(25, (3,)), Prize(60, (1, 5))]
    s = settle(stakes, 1_000, prizes)
    assert s.net_pot == 4_500
    assert s.payouts[3] == 675 + 1_125
    assert s.payouts[1] == s.payouts[5] == 1_350


def test_practice_match_pays_nothing() -> None:
    s = settle({1: 0, 2: 0}, 800, [Prize(100, (1,))])
    assert s.total_pot == s.commission == s.paid_out == 0


@pytest.mark.parametrize(
    ("stakes", "bps", "prizes", "message"),
    [
        ({1: 100}, 800, [Prize(100, (1,))], "at least 2 seats"),
        ({1: 100, 2: -1}, 800, [Prize(100, (1,))], "stakes must be >= 0"),
        ({1: 100, 2: 100}, 800, [], "at least one prize"),
        ({1: 100, 2: 100}, 800, [Prize(90, (1,))], "add up to 100"),
        ({1: 100, 2: 100}, 800, [Prize(100, ())], "at least one winning seat"),
        ({1: 100, 2: 100}, 800, [Prize(100, (1, 1))], "appears twice"),
        ({1: 100, 2: 100}, 800, [Prize(100, (3,))], "not in the match"),
        ({1: 100, 2: 100}, 800, [Prize(110, (1,)), Prize(-10, (2,))], "must be > 0"),
        ({1: 100, 2: 100}, 10_001, [Prize(100, (1,))], "between 0 and 10000"),
    ],
)
def test_invalid_input_is_rejected(
    stakes: dict[int, int], bps: int, prizes: list[Prize], message: str
) -> None:
    with pytest.raises(PotError, match=message):
        settle(stakes, bps, prizes)


# --- Properties -----------------------------------------------------------------

STAKE_TIERS = [500, 1_000, 2_000, 5_000, 10_000, 25_000]


@st.composite
def matches(draw: st.DrawFn) -> tuple[dict[int, int], int, list[Prize]]:
    """Any valid match: 2-30 seats, any stakes, 1-4 prizes, ties included."""
    n_seats = draw(st.integers(2, 30))
    seats = list(range(1, n_seats + 1))
    stake = st.one_of(st.sampled_from(STAKE_TIERS), st.integers(0, 10**12))
    stakes = {seat: draw(stake) for seat in seats}
    bps = draw(st.integers(0, 10_000))

    n_prizes = draw(st.integers(1, 4))
    cuts = sorted(draw(st.sets(st.integers(1, 99), min_size=n_prizes - 1, max_size=n_prizes - 1)))
    percents = [b - a for a, b in zip([0, *cuts], [*cuts, 100], strict=True)]
    prizes = [
        Prize(p, tuple(draw(st.lists(st.sampled_from(seats), min_size=1, max_size=6, unique=True))))
        for p in percents
    ]
    return stakes, bps, prizes


@settings(max_examples=500)
@given(matches())
def test_invariant_payouts_plus_commission_equal_pot(
    match: tuple[dict[int, int], int, list[Prize]],
) -> None:
    stakes, bps, prizes = match
    s = settle(stakes, bps, prizes)
    assert s.paid_out + s.commission == s.total_pot == sum(stakes.values())


@settings(max_examples=300)
@given(matches())
def test_amounts_are_whole_non_negative_and_rounded_down(
    match: tuple[dict[int, int], int, list[Prize]],
) -> None:
    stakes, bps, prizes = match
    s = settle(stakes, bps, prizes)
    assert s.commission == s.total_pot * bps // 10_000
    assert set(s.payouts) == set(stakes)
    assert all(isinstance(v, int) and v >= 0 for v in s.payouts.values())


@settings(max_examples=300)
@given(matches())
def test_each_winner_gets_at_least_its_floor_share_and_losers_nothing(
    match: tuple[dict[int, int], int, list[Prize]],
) -> None:
    stakes, bps, prizes = match
    s = settle(stakes, bps, prizes)
    floor_share = dict.fromkeys(stakes, 0)
    for p in prizes:
        for seat in p.seats:
            floor_share[seat] += s.net_pot * p.percent // 100 // len(p.seats)
    first_winner = min(seat for p in prizes for seat in p.seats)
    for seat, payout in s.payouts.items():
        if seat == first_winner:
            # The rounding remainder: less than one Ariary per prize and per winner.
            extra = payout - floor_share[seat]
            assert 0 <= extra < len(prizes) + sum(len(p.seats) for p in prizes)
        else:
            assert payout == floor_share[seat]


@given(
    stake=st.sampled_from(STAKE_TIERS),
    players=st.integers(2, 6),
    bps=st.integers(0, 10_000),
)
def test_ticket_matches_settlement_of_a_win(stake: int, players: int, bps: int) -> None:
    t = ticket(stake, players, bps)
    s = settle(dict.fromkeys(range(1, players + 1), stake), bps, [Prize(100, (1,))])
    assert t.net_win == s.payouts[1]
    assert t.profit == t.net_win - stake
