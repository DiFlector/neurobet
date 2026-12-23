from services.backend.app.main import (
    _match_set_collection_status,
    _match_set_future_holdout_ready,
    _match_set_result_is_eligible,
    _match_set_shadow_runtime_age_days,
    _ml_prediction_counts,
    _public_model_metrics,
    _unreleased_match_set_version_tags,
)
from types import SimpleNamespace
from sqlalchemy import Boolean, Column, Integer, MetaData, Table, create_engine
from sqlalchemy.orm import Session


def _complete_evidence(**overrides):
    values = {
        "target_match_counts": {"match": 200, "set": 200},
        "classes_ok": {"match": True, "set": True},
        "shadow_days": 7.0,
        "paired_snapshot_count": 100,
        "settled_decision_count": 1,
        "control_snapshot_coverage_pass": True,
        "runtime_load_confirmed": True,
    }
    values.update(overrides)
    return values


def test_future_holdout_results_require_every_gate():
    assert _match_set_future_holdout_ready(**_complete_evidence()) is True

    for change in (
        {"target_match_counts": {"match": 199, "set": 200}},
        {"target_match_counts": {"match": 200, "set": 199}},
        {"classes_ok": {"match": True, "set": False}},
        {"shadow_days": 6.999},
        {"paired_snapshot_count": 99},
        {"settled_decision_count": 0},
        {"control_snapshot_coverage_pass": False},
        {"runtime_load_confirmed": False, "shadow_days": 10.0},
    ):
        assert _match_set_future_holdout_ready(**_complete_evidence(**change)) is False


def test_shadow_age_uses_first_successful_runtime_load_and_fails_closed():
    from datetime import datetime, timezone

    now = datetime(2026, 11, 10, 12, 0, tzinfo=timezone.utc)
    assert _match_set_shadow_runtime_age_days(
        "2026-11-03T12:00:00Z", now
    ) == 7.0
    assert _match_set_shadow_runtime_age_days(
        "2026-11-10T13:00:00Z", now
    ) == 0.0
    assert _match_set_shadow_runtime_age_days(None, now) is None
    assert _match_set_shadow_runtime_age_days("invalid", now) is None


def test_future_holdout_labels_require_clean_nonretired_official_finish():
    assert _match_set_result_is_eligible({
        "status": "FINISHED", "winner": "player_a",
        "is_retired": False, "is_walkover": False,
    })
    for result in (
        {"status": "RETIRED", "winner": "player_a"},
        {"status": "VOID", "winner": "player_b"},
        {"status": "CANCELLED", "winner": "player_a"},
        {"status": "FINISHED", "winner": "player_a", "is_retired": True},
        {"status": "FINISHED", "winner": "player_b", "is_walkover": True},
        {"status": "FINISHED", "winner": "draw"},
        {"status": "FINISHED", "winner": "player_a", "is_retired": "yes"},
    ):
        assert not _match_set_result_is_eligible(result)


def test_model_listing_counts_active_and_shadow_predictions_in_one_query(monkeypatch):
    from services.backend.app import main

    engine = create_engine("sqlite:///:memory:")
    metadata = MetaData()
    rows = Table("ml_predictions", metadata,
        Column("id", Integer, primary_key=True),
        Column("is_shadow", Boolean, nullable=False),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(rows.insert(), [
            {"is_shadow": False}, {"is_shadow": False}, {"is_shadow": False},
            {"is_shadow": True}, {"is_shadow": True},
        ])
    monkeypatch.setattr(main, "MLPrediction", SimpleNamespace(id=rows.c.id, is_shadow=rows.c.is_shadow))

    with Session(engine) as session:
        counts = _ml_prediction_counts(session)

    assert counts == (3, 2)


def test_collecting_response_contains_only_technical_counts():
    report = _match_set_collection_status(
        candidate_version_tag="tennis_v1.0.0",
        eligible_events=12,
        target_match_counts={"match": 4, "set": 3},
        classes_ok={"match": True, "set": True},
        paired_snapshots=18,
        paired_matches=9,
        control_snapshot_coverage={
            "expected_active_control_snapshots": 0,
            "candidate_snapshots_at_same_stages_and_times": 0,
            "missing_candidate_snapshots": 0,
            "coverage": None,
            "tracking_overflow": False,
        },
        candidate_snapshots=18,
        collection_errors=0,
        settled_decisions=0,
        shadow_days=2.25,
        first_forecast_at="2026-11-02T10:00:00+00:00",
        eligible_event_tracking_overflow=False,
        control_snapshot_coverage_pass=False,
        runtime_load_confirmed=True,
    )

    assert report["status"] == "collecting"
    assert report["results_opened"] is False
    assert report["future_holdout_unique_matches"] == 12
    assert report["future_holdout_labeled_matches"] == {"match": 4, "set": 3}
    assert "metrics" not in report
    assert "candidate_probabilities" not in report
    assert report["release_readiness"].startswith("blocked_until_200_matches")


def test_collecting_response_requires_verified_runtime_load_before_age_gate():
    report = _match_set_collection_status(
        candidate_version_tag="tennis_v1.0.0",
        eligible_events=0,
        target_match_counts={"match": 0, "set": 0},
        classes_ok={"match": False, "set": False},
        paired_snapshots=0,
        paired_matches=0,
        control_snapshot_coverage={
            "expected_active_control_snapshots": 0,
            "candidate_snapshots_at_same_stages_and_times": 0,
            "missing_candidate_snapshots": 0,
            "coverage": None,
            "tracking_overflow": False,
        },
        candidate_snapshots=0,
        collection_errors=0,
        settled_decisions=0,
        shadow_days=0,
        first_forecast_at=None,
        eligible_event_tracking_overflow=False,
        control_snapshot_coverage_pass=False,
        runtime_load_confirmed=False,
        runtime_loaded_at=None,
    )

    assert report["release_readiness"] == "blocked_until_shadow_runtime_load_confirmed"
    assert report["shadow_observation_days"] == 0
    assert report["shadow_runtime_loaded_at"] is None


def test_shadow_model_listing_does_not_expose_candidate_holdout_metrics():
    model = SimpleNamespace(
        model_name="tennis_independent_match_set",
        status="SHADOW",
        metrics={
            "training_admission": "passed",
            "future_holdout_status": "collecting",
            "release_readiness": "blocked",
            "match_set_release": {"status": "passed", "metrics": {"match": {"accuracy": 0.99}}},
            "match_set_collection": {"eligible_event_count": 500},
        },
    )

    public = _public_model_metrics(model)

    assert public == {
        "training_admission": "passed",
        "future_holdout_status": "collecting",
        "release_readiness": "blocked",
    }
    assert "match_set_release" not in public
    assert "match_set_collection" not in public


def test_only_unopened_shadow_holdout_versions_are_hidden(monkeypatch):
    from services.backend.app import main

    candidates = [
        SimpleNamespace(version_tag="collecting", metrics={"match_set_release": {"status": "collecting"}}),
        SimpleNamespace(version_tag="passed", metrics={"match_set_release": {"status": "passed"}}),
        SimpleNamespace(version_tag="failed", metrics={"match_set_release": {"status": "failed"}}),
    ]

    class Query:
        def filter(self, *_args):
            return self

        def all(self):
            return candidates

    class Session:
        def query(self, _model):
            return Query()

    monkeypatch.setattr(
        main,
        "ModelVersion",
        SimpleNamespace(model_name="tennis_independent_match_set", status="SHADOW"),
    )

    assert _unreleased_match_set_version_tags(Session()) == ["collecting"]
