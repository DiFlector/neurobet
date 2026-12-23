import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / "scripts" / "research"))

from tennis_replay_audit_contract import replay_assessment, source_time_audit, stored_input_vector  # noqa: E402
from contracts.tennis_odds_free import ODDS_FREE_FEATURE_NAMES  # noqa: E402


def test_stored_vector_requires_complete_finite_numeric_contract():
    values = {name: 0.0 for name in ODDS_FREE_FEATURE_NAMES}
    assert stored_input_vector({"model_input_vector": values}, ODDS_FREE_FEATURE_NAMES) == values
    assert stored_input_vector({"model_input_vector": {**values, "elo_a": float("nan")}},
                               ODDS_FREE_FEATURE_NAMES) is None
    assert stored_input_vector({"model_input_vector": {"elo_a": 1500.0}},
                               ODDS_FREE_FEATURE_NAMES) is None


def test_exact_replay_requires_both_original_vector_and_checkpoint_hash():
    exact = replay_assessment(
        replay_probability=0.75,
        predicted_side="player_a",
        recorded_probability=0.75,
        recorded_side="player_a",
        stored_vector_available=True,
        stored_checkpoint_sha="abc",
        current_checkpoint_sha="abc",
    )
    reconstructed = replay_assessment(
        replay_probability=0.75,
        predicted_side="player_a",
        recorded_probability=0.75,
        recorded_side="player_a",
        stored_vector_available=False,
        stored_checkpoint_sha=None,
        current_checkpoint_sha="abc",
    )

    assert exact == {
        "replay_status": "exact_replay_match",
        "replay_matches_recorded_decision": True,
        "exact_checkpoint_and_input": True,
    }
    assert reconstructed["replay_status"] == "reconstructed_current_checkpoint_match"
    assert reconstructed["exact_checkpoint_and_input"] is False


def test_reconstructed_disagreement_is_not_claimed_as_historical_model_mismatch():
    result = replay_assessment(
        replay_probability=0.8533,
        predicted_side="player_a",
        recorded_probability=0.8727,
        recorded_side="player_a",
        stored_vector_available=False,
        stored_checkpoint_sha=None,
        current_checkpoint_sha="abc",
    )

    assert result["replay_status"] == "reconstructed_current_checkpoint_mismatch"
    assert result["replay_matches_recorded_decision"] is False
    assert result["exact_checkpoint_and_input"] is False


def test_exact_historical_checkpoint_with_different_output_remains_exact_mismatch():
    result = replay_assessment(
        replay_probability=0.75,
        predicted_side="player_b",
        recorded_probability=0.75,
        recorded_side="player_a",
        stored_vector_available=True,
        stored_checkpoint_sha="abc",
        current_checkpoint_sha="abc",
    )

    assert result["replay_status"] == "exact_replay_mismatch"
    assert result["exact_checkpoint_and_input"] is True


def test_recursive_source_time_audit_covers_identity_and_candidate_sources():
    result = source_time_audit([
        {"kind": "player_metric_snapshot", "available_at": "2026-11-01T10:00:00Z",
         "identity_available_at": "2026-11-01T10:01:00Z"},
        {"kind": "research_candidate_feature_vector", "available_at": "2026-11-01T10:02:00Z",
         "source_observations": [{"snapshot_id": "future", "available_at": "2026-11-01T10:04:00Z"}]},
    ], "2026-11-01T10:03:00Z")

    assert result["all_causal"] is False
    assert result["checked_timestamps"] == 4
    assert result["issues"] == [{
        "path": "source_observations[1].source_observations[0].available_at",
        "value": "2026-11-01T10:04:00+00:00",
        "reason": "source_available_after_cutoff",
    }]


def test_source_time_audit_rejects_invalid_timestamp_and_naive_cutoff():
    result = source_time_audit([{"available_at": "not-a-date"}], "2026-11-01T10:03:00Z")
    assert result["all_causal"] is False
    assert result["issues"][0]["reason"] == "unparseable_or_timezone_naive_timestamp"

    import pytest
    with pytest.raises(ValueError, match="source_time_cutoff_requires_timezone"):
        source_time_audit([], "2026-11-01T10:03:00")
