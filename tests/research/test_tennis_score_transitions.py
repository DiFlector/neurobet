from tennis_adapter.score_transitions import (
    ScoreState,
    completed_game_winner,
    next_point_winner,
)


def _state(points=(0, 0), games=(0, 0), *, set_number=1, tiebreak=False, server=0):
    return ScoreState(set_number, games[0], games[1], points[0], points[1], tiebreak, server)


def test_regular_point_score_transitions_identify_one_side():
    assert next_point_winner(_state((0, 0)), _state((1, 0))) == 0
    assert next_point_winner(_state((2, 3)), _state((3, 3))) == 0
    assert next_point_winner(_state((3, 3)), _state((3, 4))) == 1
    assert next_point_winner(_state((4, 3)), _state((3, 3))) == 1


def test_tiebreak_transitions_allow_server_change_and_require_one_point():
    before = _state((6, 7), tiebreak=True, server=0)
    after_a = _state((7, 7), tiebreak=True, server=1)
    after_b = _state((6, 8), tiebreak=True, server=1)
    assert next_point_winner(before, after_a) == 0
    assert next_point_winner(before, after_b) == 1
    assert next_point_winner(before, _state((8, 8), tiebreak=True)) is None


def test_repeated_polls_and_multi_point_jumps_are_not_point_labels():
    assert next_point_winner(_state((1, 2)), _state((1, 2))) is None
    assert next_point_winner(_state((0, 0)), _state((2, 0))) is None
    assert next_point_winner(_state((3, 0)), _state((0, 0), games=(1, 0))) is None


def test_score_corrections_server_changes_and_set_changes_are_not_point_labels():
    assert next_point_winner(_state((2, 2)), _state((1, 2))) is None
    assert next_point_winner(_state((0, 0), server=0), _state((1, 0), server=1)) is None
    assert next_point_winner(_state((0, 0)), _state((1, 0), set_number=2)) is None


def test_completed_game_requires_one_game_increment_in_the_same_set():
    assert completed_game_winner(_state((3, 1), games=(5, 4)), _state((0, 0), games=(6, 4))) == 0
    assert completed_game_winner(_state((2, 3), games=(5, 5)), _state((0, 0), games=(5, 6))) == 1
    assert completed_game_winner(_state(games=(5, 5)), _state(games=(7, 5))) is None
    assert completed_game_winner(_state(games=(6, 6)), _state(games=(7, 6))) is None
    assert completed_game_winner(_state(games=(6, 6)), _state(games=(0, 0), set_number=2)) is None
    assert completed_game_winner(_state(games=(6, 6), tiebreak=True), _state(games=(7, 6))) is None


def test_invalid_period_game_or_server_state_is_not_accepted():
    invalid_period = ScoreState(0, 0, 0, 0, 0, False, 0)
    invalid_server = ScoreState(1, 0, 0, 0, 0, False, 2)
    invalid_game_score = ScoreState(1, -1, 0, 0, 0, False, 0)
    assert next_point_winner(invalid_period, _state((1, 0))) is None
    assert next_point_winner(invalid_server, _state((1, 0))) is None
    assert completed_game_winner(invalid_game_score, _state(games=(1, 0))) is None
