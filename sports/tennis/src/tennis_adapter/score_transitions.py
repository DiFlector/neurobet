"""Fail-closed labels inferred from consecutive, observed tennis score states.

These helpers classify only transitions whose outcome is uniquely determined
by the two snapshots. Callers must also enforce event identity, source
availability, and strictly increasing observation timestamps.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoreState:
    """A normalized, side-oriented score state from one observed snapshot."""

    set_number: int
    games_a: int
    games_b: int
    points_a: int
    points_b: int
    is_tiebreak: bool
    server: int | None = None


def _valid_common_state(state: ScoreState) -> bool:
    return (
        type(state.set_number) is int and state.set_number > 0
        and type(state.games_a) is int and state.games_a >= 0
        and type(state.games_b) is int and state.games_b >= 0
        and state.server in (None, 0, 1)
        and type(state.is_tiebreak) is bool
    )


def _valid_regular_points(a: int, b: int) -> bool:
    if a < 0 or b < 0 or a > 4 or b > 4:
        return False
    return not (a == 4 and b != 3) and not (b == 4 and a != 3)


def _regular_point_winner(before: tuple[int, int], after: tuple[int, int]) -> int | None:
    """Return 0/1 only for one legal in-game point transition."""
    a, b = before
    na, nb = after
    if not (_valid_regular_points(a, b) and _valid_regular_points(na, nb)):
        return None
    if a < 3 and (na, nb) == (a + 1, b):
        return 0
    if b < 3 and (na, nb) == (a, b + 1):
        return 1
    if (a, b) == (3, 3):
        if (na, nb) == (4, 3):
            return 0
        if (na, nb) == (3, 4):
            return 1
    if (a, b) == (4, 3) and (na, nb) == (3, 3):
        return 1
    if (a, b) == (3, 4) and (na, nb) == (3, 3):
        return 0
    return None


def next_point_winner(before: ScoreState, after: ScoreState) -> int | None:
    """Infer a point winner from one exact score transition; return A=0/B=1.

    A point is emitted only while the set, game count, and tiebreak mode stay
    unchanged. Thus a score reset, set change, skipped point, or correction
    cannot be mistaken for a point result. Repeated polls return ``None``.
    """
    if (not _valid_common_state(before) or not _valid_common_state(after)
            or type(before.points_a) is not int or type(before.points_b) is not int
            or type(after.points_a) is not int or type(after.points_b) is not int
            or before.set_number != after.set_number
            or (before.games_a, before.games_b) != (after.games_a, after.games_b)
            or before.is_tiebreak != after.is_tiebreak):
        return None
    if not before.is_tiebreak and (
        before.server is not None and after.server is not None
        and before.server != after.server
    ):
        return None

    prior = (before.points_a, before.points_b)
    current = (after.points_a, after.points_b)
    if prior == current:
        return None
    if before.is_tiebreak:
        if min(before.points_a, before.points_b, after.points_a, after.points_b) < 0:
            return None
        da = current[0] - prior[0]
        db = current[1] - prior[1]
        if (da, db) == (1, 0):
            return 0
        if (da, db) == (0, 1):
            return 1
        return None
    return _regular_point_winner(prior, current)


def completed_game_winner(before: ScoreState, after: ScoreState) -> int | None:
    """Infer a completed ordinary-game winner from a one-game score change."""
    if (not _valid_common_state(before) or not _valid_common_state(after)
            or before.set_number != after.set_number
            or before.is_tiebreak or after.is_tiebreak):
        return None
    da = after.games_a - before.games_a
    db = after.games_b - before.games_b
    # A 6-6 -> 7-6 set-line change is normally the settlement of a set
    # tiebreak, not an ordinary game. The two aggregate snapshots alone do
    # not identify a separate game-market label for that segment.
    if (before.games_a, before.games_b) == (6, 6) and max(after.games_a, after.games_b) == 7:
        return None
    if (da, db) == (1, 0):
        return 0
    if (da, db) == (0, 1):
        return 1
    return None
