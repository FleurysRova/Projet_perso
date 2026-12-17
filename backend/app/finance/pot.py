"""Pot, commission and payouts of a match (cahier des charges §7).

Pure functions, integers only (whole Ariary, no float anywhere):

    pot_total  = sum(stakes)
    commission = floor(pot_total * commission_bps / 10 000)
    pot_net    = pot_total - commission
    prize      = floor(pot_net * percent / 100), split equally between its winners

Every rounding goes down. What rounding leaves over (a few Ariary at most)
goes to the winner with the smallest seat number, so that the invariant
``sum(payouts) + commission == pot_total`` always holds.

A match result is a list of prizes. Examples:
- duel, one winner:          [Prize(100, (2,))]
- Poker 4-6 players:         [Prize(65, (first,)), Prize(35, (second,))]
- Domino 2v2, team wins:     [Prize(100, (seat_a, seat_c))]
- Loto, 2 cards win 1 line:  [Prize(15, (s1, s2)), Prize(25, (...)), Prize(60, (...))]
A seat may win several prizes (Loto); its payout is the sum.

Refunds (cancellation, draw) are not a pot: every stake goes back without
commission, through STAKE_REFUND, so they do not go through this module.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

BPS_DENOMINATOR = 10_000
PERCENT_DENOMINATOR = 100


class PotError(ValueError):
    """Inconsistent input: the caller has a bug, nothing must be paid."""


@dataclass(frozen=True, slots=True)
class Prize:
    """A share of the net pot (whole percent), split equally between its winning seats."""

    percent: int
    seats: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Settlement:
    total_pot: int
    commission_bps: int
    commission: int
    net_pot: int
    payouts: Mapping[int, int]  # seat -> Ariary; every seat of the match, losers at 0

    @property
    def paid_out(self) -> int:
        return sum(self.payouts.values())


def commission_of(total_pot: int, commission_bps: int) -> int:
    _check_bps(commission_bps)
    if total_pot < 0:
        raise PotError("total_pot must be >= 0")
    return total_pot * commission_bps // BPS_DENOMINATOR


def settle(stakes: Mapping[int, int], commission_bps: int, prizes: Iterable[Prize]) -> Settlement:
    """Split the pot of a decided match. ``stakes`` maps every seat to its stake."""
    prizes = list(prizes)
    _check_input(stakes, prizes)

    total_pot = sum(stakes.values())
    commission = commission_of(total_pot, commission_bps)
    net_pot = total_pot - commission

    payouts = dict.fromkeys(stakes, 0)
    for prize in prizes:
        prize_amount = net_pot * prize.percent // PERCENT_DENOMINATOR
        per_winner = prize_amount // len(prize.seats)
        for seat in prize.seats:
            payouts[seat] += per_winner

    remainder = net_pot - sum(payouts.values())
    first_winner = min(seat for prize in prizes for seat in prize.seats)
    payouts[first_winner] += remainder

    settlement = Settlement(total_pot, commission_bps, commission, net_pot, payouts)
    # Belt and braces: never return something that breaks the invariant.
    if settlement.paid_out + commission != total_pot or remainder < 0:
        raise AssertionError("pot invariant broken")  # pragma: no cover
    return settlement


@dataclass(frozen=True, slots=True)
class Ticket:
    """Confirmation ticket shown before a match (§7): all amounts in Ariary."""

    stake: int
    players: int
    total_pot: int
    commission_bps: int
    commission: int
    net_win: int  # what the player receives if they take the whole pot
    profit: int  # net_win - stake


def ticket(stake: int, players: int, commission_bps: int) -> Ticket:
    """Ticket for a winner-takes-all match with equal stakes."""
    if players < 2:
        raise PotError("a match needs at least 2 players")
    if stake < 0:
        raise PotError("stake must be >= 0")
    total_pot = stake * players
    commission = commission_of(total_pot, commission_bps)
    net_win = total_pot - commission
    return Ticket(
        stake=stake,
        players=players,
        total_pot=total_pot,
        commission_bps=commission_bps,
        commission=commission,
        net_win=net_win,
        profit=net_win - stake,
    )


def _check_bps(commission_bps: int) -> None:
    if not 0 <= commission_bps <= BPS_DENOMINATOR:
        raise PotError("commission_bps must be between 0 and 10000")


def _check_input(stakes: Mapping[int, int], prizes: list[Prize]) -> None:
    if len(stakes) < 2:
        raise PotError("a match needs at least 2 seats")
    if any(stake < 0 for stake in stakes.values()):
        raise PotError("stakes must be >= 0")
    if not prizes:
        raise PotError("a decided match needs at least one prize")
    if sum(p.percent for p in prizes) != PERCENT_DENOMINATOR:
        raise PotError("prize percents must add up to 100")
    for prize in prizes:
        if prize.percent <= 0:
            raise PotError("each prize percent must be > 0")
        if not prize.seats:
            raise PotError("each prize needs at least one winning seat")
        if len(set(prize.seats)) != len(prize.seats):
            raise PotError("a seat appears twice in the same prize")
        unknown = set(prize.seats) - set(stakes)
        if unknown:
            raise PotError(f"winning seats not in the match: {sorted(unknown)}")
