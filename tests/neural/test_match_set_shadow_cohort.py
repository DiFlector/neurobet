from datetime import datetime, timezone
from types import SimpleNamespace

from services.neural.app.main import (
    _match_set_collection_error_is_relevant,
    _match_set_shadow_cohort_eligible,
)


def _state(status, observed_at):
    return SimpleNamespace(status=status, observed_at=observed_at)


def test_match_set_shadow_cohort_requires_live_observation_after_freeze_and_registration():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
        "shadow_runtime_loaded_at": "2026-11-02T10:07:00Z",
    }
    states = [
        _state("prematch", datetime(2026, 11, 2, 10, 10, tzinfo=timezone.utc)),
        _state("live", datetime(2026, 11, 2, 10, 4, tzinfo=timezone.utc)),
        _state("live", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc)),
    ]

    eligible, error = _match_set_shadow_cohort_eligible(states, checkpoint)

    assert eligible is False
    assert error is None


def test_match_set_shadow_cohort_accepts_first_live_state_after_runtime_load():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
        "shadow_runtime_loaded_at": "2026-11-02T10:05:30Z",
    }
    states = [_state("live", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc))]

    eligible, error = _match_set_shadow_cohort_eligible(states, checkpoint)

    assert eligible is True
    assert error is None


def test_match_set_shadow_cohort_fails_closed_without_persisted_runtime_load_time():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
    }
    states = [_state("live", datetime(2026, 11, 2, 10, 20, tzinfo=timezone.utc))]

    eligible, error = _match_set_shadow_cohort_eligible(states, checkpoint)

    assert eligible is False
    assert isinstance(error, ValueError)


def test_match_set_shadow_cohort_waits_until_candidate_is_loaded():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
        "shadow_runtime_loaded_at": "2026-11-02T10:07:00Z",
    }
    states = [_state("live", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc))]
    assert _match_set_shadow_cohort_eligible(states, checkpoint) == (False, None)
    states.append(_state("live", datetime(2026, 11, 2, 10, 8, tzinfo=timezone.utc)))
    assert _match_set_shadow_cohort_eligible(states, checkpoint) == (False, None)


def test_match_set_shadow_cohort_accepts_match_first_seen_after_runtime_load():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
        "shadow_runtime_loaded_at": "2026-11-02T10:07:00Z",
    }
    states = [_state("live", datetime(2026, 11, 2, 10, 8, tzinfo=timezone.utc))]
    assert _match_set_shadow_cohort_eligible(states, checkpoint) == (True, None)


def test_active_forecast_errors_for_pre_runtime_matches_do_not_pollute_shadow_metrics():
    checkpoint = {
        "checkpoint_frozen_at": "2026-11-02T10:00:00Z",
        "shadow_registered_at": "2026-11-02T10:05:00Z",
        "shadow_runtime_loaded_at": "2026-11-02T10:07:00Z",
    }
    old_match_states = [_state("live", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc))]
    eligible_match_states = [_state("live", datetime(2026, 11, 2, 10, 8, tzinfo=timezone.utc))]
    assert not _match_set_collection_error_is_relevant(old_match_states, checkpoint)
    assert _match_set_collection_error_is_relevant(eligible_match_states, checkpoint)
    assert _match_set_collection_error_is_relevant(eligible_match_states, {})


def test_match_set_shadow_cohort_fails_closed_without_live_state_or_freeze_metadata():
    assert _match_set_shadow_cohort_eligible([], {}) == (False, None)
    assert _match_set_shadow_cohort_eligible(
        [_state("prematch", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc))], {}
    ) == (False, None)
    eligible, error = _match_set_shadow_cohort_eligible(
        [_state("live", datetime(2026, 11, 2, 10, 6, tzinfo=timezone.utc))], {}
    )
    assert eligible is False
    assert isinstance(error, ValueError)
