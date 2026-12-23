from datetime import datetime, timedelta, timezone
import numpy as np
import pytest

from app.independent_singles_inference import enforce_score_consistency, sequence_from_history
from app.tennis_forecast import ODDS_FREE_FEATURE_NAMES
from contracts.tennis_odds_free import MATCH_SET_FEATURE_NAMES, MATCH_SET_STATE_FEATURE_NAMES


def state(games, elo=1500):
    value = np.zeros(len(ODDS_FREE_FEATURE_NAMES), dtype=np.float32)
    value[0] = elo
    value[16] = games
    return value


def test_sequence_keeps_only_observed_prefix_and_collapses_adjacent_polls():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    first = state(0)
    second = state(1)
    sequence = sequence_from_history([
        (start, first), (start + timedelta(seconds=1), state(0, 1510)),
        (start + timedelta(seconds=4), second),
        (start + timedelta(seconds=5), first),
    ])
    assert sequence.shape == (3, 12)
    assert list(sequence[:, 2]) == [0, 1, 0]
    assert sequence[1, 10] == pytest.approx(np.log1p(4))


def test_sequence_rejects_out_of_order_duplicate_poll():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with pytest.raises(ValueError, match='history_not_chronological'):
        sequence_from_history([(start, state(0)), (start + timedelta(seconds=4), state(0)),
                               (start + timedelta(seconds=3), state(1))])


def test_predictor_ignores_states_after_requested_time(tmp_path):
    import joblib
    from sklearn.linear_model import LogisticRegression
    from app.independent_singles_inference import IndependentSinglesPredictor, TARGETS

    x = np.zeros((4, len(ODDS_FREE_FEATURE_NAMES)), dtype=np.float32)
    x[:, 16] = [0, 1, 2, 3]
    model = LogisticRegression().fit(x, [0, 0, 1, 1])
    joblib.dump({'models': [model, model], 'calibrators': [None, None],
                 'feature_names': ODDS_FREE_FEATURE_NAMES, 'targets': TARGETS}, tmp_path / 'winner.joblib')
    predictor = IndependentSinglesPredictor(tmp_path)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = predictor.predict([(now, x[0]), (now + timedelta(seconds=1), x[3])], as_of=now)
    assert result['match_a'] == pytest.approx(model.predict_proba(x[:1])[0, 1])
    assert result['current_set_a'] == pytest.approx(result['match_a'])


def test_deciding_set_probabilities_obey_match_rules():
    x = state(2)
    x[24:26] = [2, 1]
    x[14:16] = [1, 0]
    assert enforce_score_consistency(.3, .7, x) == (.7, .7)
    x[14:16] = [0, 1]
    assert enforce_score_consistency(.7, .3, x) == (.3, .3)
    x[14:16] = [1, 1]
    assert enforce_score_consistency(.8, .4, x) == (.4, .4)
    x[25] = 0
    assert enforce_score_consistency(.8, .4, x) == (.8, .4)


def test_match_set_contract_sequence_uses_state_prefix_and_preserves_v2_width():
    from app.independent_singles_inference import _state_indices

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    candidate = np.zeros(len(MATCH_SET_FEATURE_NAMES), dtype=np.float32)
    candidate[2] = 3
    sequence = sequence_from_history([(start, candidate)], MATCH_SET_FEATURE_NAMES)
    assert len(MATCH_SET_STATE_FEATURE_NAMES) == 12
    assert sequence.shape == (1, 14)
    assert list(_state_indices(ODDS_FREE_FEATURE_NAMES)) == list(range(14, 24))


def test_match_set_score_consistency_uses_new_contract_indexes():
    candidate = np.zeros(len(MATCH_SET_FEATURE_NAMES), dtype=np.float32)
    candidate[0] = 1  # sets_a
    candidate[10] = 2  # sets_to_win
    candidate[11] = 1  # match_format_known
    assert enforce_score_consistency(.2, .8, candidate, MATCH_SET_FEATURE_NAMES) == (.8, .8)
