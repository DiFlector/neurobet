from datetime import datetime, timezone

from scripts.research.tennis_active_strategy_replay import (
    _hide_outcomes_after_result,
    _profit_rows,
    _settlement_index,
    _whole_match_roi_ci,
)


def test_settlement_index_requires_timestamped_result_available_by_cutoff():
    cutoff = datetime(2026, 11, 1, 22, 0, tzinfo=timezone.utc)
    results, excluded = _settlement_index([
        {"event_id": "e1", "market": "match_winner", "result_status": "won",
         "result_winner": "player_a", "outcome": "player_a", "settled_at": cutoff,
         "detail": {"settlement_evidence": {"available_at": "2026-11-01T21:00:00Z", "kind": "fonbet_official_result"}}},
        {"event_id": "e2", "market": "match_winner", "result_status": "won",
         "result_winner": "player_a", "outcome": "player_a", "settled_at": cutoff,
         "detail": {"settlement_evidence": {"kind": "fonbet_official_result"}}},
        {"event_id": "e3", "market": "match_winner", "result_status": "won",
         "result_winner": "player_a", "outcome": "player_a", "settled_at": cutoff,
         "detail": {"settlement_evidence": {"available_at": "2026-11-01T23:00:00Z", "kind": "fonbet_official_result"}}},
    ], cutoff)

    assert results == {("e1", "match_winner"): {
        "winner": "player_a", "available_at": "2026-11-01T21:00:00+00:00", "kind": "fonbet_official_result"
    }}
    assert excluded == {"settlement_evidence_time_missing": 1, "settlement_evidence_after_cutoff": 1}


def test_forecasts_at_or_after_settlement_are_hidden_per_market():
    results = {
        ("e1", "match_winner"): {"winner": "player_a", "available_at": "2026-11-01T10:00:00+00:00"},
        ("e1", "set_winner:2"): {"winner": "player_b", "available_at": "2026-11-01T09:00:00+00:00"},
    }
    rows = [
        {"event_id": "e1", "calculated_at": "2026-11-01T08:00:00Z",
         "state": {"sets_a": 1, "sets_b": 0},
         "probabilities": {"match_a": 0.7, "current_set_a": 0.6}},
        {"event_id": "e1", "calculated_at": "2026-11-01T09:30:00Z",
         "state": {"sets_a": 1, "sets_b": 0},
         "probabilities": {"match_a": 0.7, "current_set_a": 0.6}},
        {"event_id": "e1", "calculated_at": "2026-11-01T10:30:00Z",
         "state": {"sets_a": 1, "sets_b": 0},
         "probabilities": {"match_a": 0.7, "current_set_a": 0.6}},
    ]

    replay_rows = _hide_outcomes_after_result(rows, results)
    assert replay_rows[0]["probabilities"] == {"match_a": 0.7, "current_set_a": 0.6}
    assert replay_rows[1]["probabilities"] == {"match_a": 0.7}
    assert replay_rows[2]["probabilities"] == {}


def test_unit_stake_roi_scores_only_source_timed_pre_result_signals():
    signals = [
        {"event_id": "e1", "market": "match_winner", "outcome": "player_a", "odds": 2.0,
         "forecast_as_of": "2026-11-01T08:00:00Z", "execution_at": "2026-11-01T08:00:02Z"},
        {"event_id": "e2", "market": "match_winner", "outcome": "player_b", "odds": 1.5,
         "forecast_as_of": "2026-11-01T08:00:00Z", "execution_at": "2026-11-01T08:00:02Z"},
        {"event_id": "e3", "market": "match_winner", "outcome": "player_a", "odds": 1.8,
         "forecast_as_of": "2026-11-01T12:00:00Z", "execution_at": "2026-11-01T12:00:02Z"},
    ]
    results = {
        ("e1", "match_winner"): {"winner": "player_a", "available_at": "2026-11-01T09:00:00+00:00"},
        ("e2", "match_winner"): {"winner": "player_a", "available_at": "2026-11-01T09:00:00+00:00"},
    }

    scored, counts = _profit_rows(signals, results)
    assert [row["unit_stake_profit"] for row in scored] == [1.0, -1.0]
    assert counts == {"losses": 1, "unlabelled_or_pending_signals": 1, "wins": 1}
    assert sum(row["unit_stake_profit"] for row in scored) / len(scored) == 0.0
    assert _whole_match_roi_ci(scored, repetitions=100, seed=7)["roi_per_unit_interval"] == [-1.0, 1.0]
