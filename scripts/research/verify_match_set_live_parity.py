#!/usr/bin/env python3
"""Read-only live-vs-checkpoint parity audit for the frozen match/set SHADOW.

The report contains only technical counts and mismatch reasons. It deliberately
does not emit probabilities, labels, or quality metrics while the future cohort
is sealed.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import numpy as np


def utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp_requires_timezone")
    return value.astimezone(timezone.utc)


def parse_time(value: Any) -> datetime:
    if isinstance(value, datetime):
        return utc(value)
    if not isinstance(value, str) or not value:
        raise ValueError("timestamp_missing")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return utc(parsed)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_future_cohort_start(
    first_live_at: datetime,
    frozen_at: datetime,
    registered_at: datetime,
    runtime_loaded_at: datetime,
) -> bool:
    return utc(first_live_at) > max(
        utc(frozen_at), utc(registered_at), utc(runtime_loaded_at),
    )


def stored_vector(detail: dict, feature_names: tuple[str, ...]) -> np.ndarray:
    names = tuple(detail.get("feature_names") or ())
    raw = detail.get("feature_vector")
    if names != feature_names:
        raise ValueError("feature_names_or_order_mismatch")
    if isinstance(raw, dict):
        if set(raw) != set(feature_names):
            raise ValueError("feature_vector_keys_mismatch")
        values = [raw[name] for name in feature_names]
    elif isinstance(raw, list) and len(raw) == len(feature_names):
        values = raw
    else:
        raise ValueError("feature_vector_shape_mismatch")
    vector = np.asarray(values, dtype=np.float32)
    if vector.shape != (len(feature_names),) or not np.isfinite(vector).all():
        raise ValueError("feature_vector_invalid")
    return vector


def future_source_violations(value: Any, cutoff: datetime, path: str = "source_observations") -> list[str]:
    violations = []
    if isinstance(value, dict):
        available_at = value.get("available_at")
        if available_at:
            try:
                if parse_time(available_at) > cutoff:
                    violations.append(path + ".available_at_after_cutoff")
            except (TypeError, ValueError):
                violations.append(path + ".available_at_invalid")
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                violations.extend(future_source_violations(item, cutoff, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            if isinstance(item, (dict, list)):
                violations.extend(future_source_violations(item, cutoff, f"{path}[{index}]"))
    return violations


def verify_saved_forecast(row, predictor, checkpoint_sha: str, feature_names: tuple[str, ...]) -> dict:
    packet = row.forecast_json or {}
    detail = packet.get("data_quality_detail") or {}
    errors = []
    try:
        vector = stored_vector(detail, feature_names)
    except (TypeError, ValueError, OverflowError) as exc:
        return {"errors": [str(exc)], "inference_abs_delta": None, "vector": None}

    try:
        observed_at = utc(row.observed_at)
        cutoff = parse_time(detail.get("feature_cutoff_timestamp"))
        if cutoff != observed_at:
            errors.append("feature_cutoff_differs_from_forecast_time")
        if detail.get("checkpoint_sha256") != checkpoint_sha:
            errors.append("checkpoint_hash_mismatch")
        if detail.get("feature_contract_version") != predictor.payload.get("feature_schema_version"):
            errors.append("feature_contract_mismatch")
        if packet.get("model_name") != "tennis_independent_match_set":
            errors.append("forecast_model_identity_mismatch")
        if packet.get("model_version") != predictor.payload.get("version_tag"):
            errors.append("forecast_version_mismatch")
        if detail.get("model_name") != "tennis_independent_match_set" \
                or detail.get("model_version") != predictor.payload.get("version_tag"):
            errors.append("provenance_model_identity_mismatch")
        state_source = next((item for item in detail.get("source_observations", [])
                             if item.get("kind") == "event_state_snapshot"), None)
        if state_source is None:
            errors.append("event_state_provenance_missing")
        errors.extend(future_source_violations(detail.get("source_observations") or [], cutoff))
        state = packet.get("state") or {}
        by_name = dict(zip(feature_names, vector.tolist()))
        for key in ("sets_a", "sets_b", "games_a", "games_b", "points_a", "points_b"):
            if key in state and float(state[key]) != float(by_name[key]):
                errors.append("forecast_state_mismatch:" + key)
        expected_server = "a" if by_name.get("server_a") else "b" if by_name.get("server_b") else None
        if state.get("server") != expected_server:
            errors.append("forecast_state_mismatch:server")
        if bool(state.get("tiebreak")) != bool(by_name.get("is_tiebreak")):
            errors.append("forecast_state_mismatch:tiebreak")
        actual = predictor.predict([(observed_at, vector)], as_of=observed_at)
        saved = packet.get("probabilities") or {}
        deltas = [abs(float(saved.get(name, float("nan"))) - float(actual[name]))
                  for name in ("match_a", "current_set_a")]
        if not np.isfinite(deltas).all():
            errors.append("forecast_probability_missing_or_invalid")
            delta = None
        else:
            delta = max(deltas)
            if delta > 1e-12:
                errors.append("checkpoint_inference_mismatch")
        return {"errors": errors, "inference_abs_delta": delta, "vector": vector}
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        errors.append(str(exc))
        return {"errors": errors, "inference_abs_delta": None, "vector": vector}


def _control_stages(rows):
    """Use the same first-per-set start/4-game/8-game control rule as release."""
    selected = {}
    by_set = {}
    for row in rows:
        state = (row.forecast_json or {}).get("state") or {}
        try:
            set_no = int(state.get("sets_a", 0)) + int(state.get("sets_b", 0)) + 1
            ga, gb = int(state.get("games_a", 0)), int(state.get("games_b", 0))
        except (TypeError, ValueError):
            continue
        completed = ((max(ga, gb) >= 6 and abs(ga - gb) >= 2)
                     or sorted((ga, gb)) == [6, 7])
        if not completed:
            by_set.setdefault((row.event_id, set_no), []).append((row, ga + gb))
    for group in by_set.values():
        group.sort(key=lambda item: item[0].observed_at)
        for min_games in (0, 4, 8):
            row = next((row for row, games in group if games >= min_games), None)
            if row is not None:
                selected[(row.event_id, utc(row.observed_at))] = row
    return selected


def verify_live(session, candidate_version_id: str) -> dict:
    from db.models.events import Event, EventStateSnapshot
    from db.models.ml_registry import ModelVersion
    from db.models.predictions import TennisForecastSnapshot
    from app.independent_singles_inference import IndependentSinglesPredictor
    from app.independent_singles_features import build_live_match_set_features, match_set_feature_vector
    from contracts.tennis_odds_free import MATCH_SET_FEATURE_NAMES

    candidate_id = UUID(candidate_version_id)
    candidate_row = session.query(ModelVersion).filter(ModelVersion.id == candidate_id).one_or_none()
    if candidate_row is None or candidate_row.model_name != "tennis_independent_match_set" \
            or candidate_row.status != "SHADOW":
        raise ValueError("candidate_uuid_must_select_match_set_shadow")
    registration = (candidate_row.metrics or {}).get("candidate_registration") or {}
    frozen_control = registration.get("active_control") or {}
    try:
        active_id = UUID(str(frozen_control["active_model_version_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("frozen_active_control_identity_missing") from exc
    active_row = session.query(ModelVersion).filter(ModelVersion.id == active_id).one_or_none()
    if (active_row is None or active_row.status != "ACTIVE"
            or active_row.model_name != frozen_control.get("active_model_name")
            or active_row.version_tag != frozen_control.get("active_version_tag")):
        raise ValueError("frozen_active_control_changed")
    active_sha = sha256_file(active_row.artifact_path)
    if active_sha != frozen_control.get("active_checkpoint_sha256"):
        raise ValueError("frozen_active_control_checkpoint_changed")

    checkpoint = Path(candidate_row.artifact_path)
    candidate_sha = sha256_file(checkpoint)
    expected_sha = (candidate_row.metrics or {}).get("checkpoint_sha256")
    if not expected_sha or candidate_sha != expected_sha:
        raise ValueError("candidate_checkpoint_hash_mismatch")
    predictor = IndependentSinglesPredictor(checkpoint.parent)
    feature_names = tuple(predictor.feature_names)
    if feature_names != tuple(MATCH_SET_FEATURE_NAMES):
        raise ValueError("candidate_feature_contract_mismatch")
    if predictor.payload.get("model_name") != candidate_row.model_name \
            or predictor.payload.get("version_tag") != candidate_row.version_tag:
        raise ValueError("candidate_checkpoint_identity_mismatch")

    collection = (candidate_row.metrics or {}).get("match_set_collection") or {}
    runtime_loaded_at_value = collection.get("runtime_loaded_at")
    if not runtime_loaded_at_value:
        raise ValueError("persisted_runtime_load_timestamp_missing")
    runtime_loaded_at = parse_time(runtime_loaded_at_value)
    eligible = set(map(str, collection.get("eligible_event_keys") or []))
    ids = [UUID(value) for value in eligible if re.fullmatch(r"[0-9a-fA-F-]{36}", value)]
    if not ids:
        raise ValueError("future_cohort_event_ids_missing")
    registered_at = utc(candidate_row.created_at)
    frozen_at = parse_time(predictor.payload.get("checkpoint_frozen_at"))
    live_state_rows = session.query(EventStateSnapshot).filter(
        EventStateSnapshot.event_id.in_(ids),
        EventStateSnapshot.status.ilike("live"),
    ).order_by(
        EventStateSnapshot.event_id, EventStateSnapshot.observed_at.asc(), EventStateSnapshot.id.asc(),
    ).all()
    cohort_live_starts = {}
    for row in live_state_rows:
        cohort_live_starts.setdefault(row.event_id, row)
    if len(cohort_live_starts) != len(ids) or any(
            not is_future_cohort_start(row.observed_at, frozen_at, registered_at, runtime_loaded_at)
            for row in cohort_live_starts.values()):
        raise ValueError("future_cohort_first_live_boundary_mismatch")
    candidate_rows = session.query(TennisForecastSnapshot).filter(
        TennisForecastSnapshot.event_id.in_(ids),
        TennisForecastSnapshot.model_name == candidate_row.model_name,
        TennisForecastSnapshot.model_version == candidate_row.version_tag,
        TennisForecastSnapshot.observed_at > registered_at,
    ).order_by(TennisForecastSnapshot.event_id, TennisForecastSnapshot.observed_at).all()
    active_rows = session.query(TennisForecastSnapshot).filter(
        TennisForecastSnapshot.event_id.in_(ids),
        TennisForecastSnapshot.model_name == active_row.model_name,
        TennisForecastSnapshot.model_version == active_row.version_tag,
        TennisForecastSnapshot.observed_at > registered_at,
    ).order_by(TennisForecastSnapshot.event_id, TennisForecastSnapshot.observed_at).all()
    candidate_by_key = {(row.event_id, utc(row.observed_at)): row for row in candidate_rows}
    stages = _control_stages(active_rows)
    stage_missing = [key for key in stages if key not in candidate_by_key]

    errors = Counter()
    checked = 0
    inference_parity_rows = 0
    max_delta = 0.0
    vectors = {}
    source_state = {}
    for row in candidate_rows:
        result = verify_saved_forecast(row, predictor, candidate_sha, feature_names)
        checked += 1
        for error in result["errors"]:
            errors[error] += 1
        if result["inference_abs_delta"] is not None:
            max_delta = max(max_delta, result["inference_abs_delta"])
            if result["inference_abs_delta"] <= 1e-12:
                inference_parity_rows += 1
        if result["vector"] is not None:
            key = (row.event_id, utc(row.observed_at))
            vectors[key] = result["vector"]
            detail = (row.forecast_json or {}).get("data_quality_detail") or {}
            source_state[key] = next((item for item in detail.get("source_observations", [])
                if item.get("kind") == "event_state_snapshot"), None)

    stage_feature_rebuilt = 0
    stage_feature_exact = 0
    event_ids = {key[0] for key in stages}
    events = {row.id: row for row in session.query(Event).filter(Event.id.in_(event_ids)).all()}
    for key, control_row in stages.items():
        event_id, observed_at = key
        candidate_vector = vectors.get(key)
        saved_source = source_state.get(key)
        if candidate_vector is None or saved_source is None:
            errors["stage_candidate_input_missing"] += 1
            continue
        history = session.query(EventStateSnapshot).filter(
            EventStateSnapshot.event_id == event_id,
            EventStateSnapshot.observed_at <= observed_at,
        ).order_by(EventStateSnapshot.observed_at.asc()).all()
        exact_state = next((row for row in reversed(history) if utc(row.observed_at) == observed_at), None)
        if exact_state is None or str(exact_state.status or "").lower() != "live":
            errors["exact_live_control_state_missing"] += 1
            continue
        if str(saved_source.get("id")) != str(exact_state.id):
            errors["candidate_state_snapshot_identity_mismatch"] += 1
            continue
        event = events.get(event_id)
        if event is None:
            errors["cohort_event_missing"] += 1
            continue
        historical_event = SimpleNamespace(
            id=event.id, source=event.source, source_event_id=event.source_event_id,
            status="live", participant_a_id=event.participant_a_id,
            participant_b_id=event.participant_b_id,
            participant_a_name=event.participant_a_name,
            participant_b_name=event.participant_b_name,
            metadata_json=event.metadata_json, quality_score=event.quality_score,
        )
        try:
            state_values, candidate_values, cutoff, _sources = build_live_match_set_features(
                session, historical_event, history, observed_at,
            )
            rebuilt = match_set_feature_vector(event_id, state_values, candidate_values, cutoff)
            rebuilt_vector = np.asarray([rebuilt.features[name] for name in feature_names], dtype=np.float32)
            stage_feature_rebuilt += 1
            if np.array_equal(rebuilt_vector, candidate_vector):
                stage_feature_exact += 1
            else:
                errors["live_materializer_vector_mismatch"] += 1
        except Exception as exc:
            errors["live_materializer_rebuild:" + type(exc).__name__ + ":" + str(exc)[:100]] += 1

    return {
        "status": "passed" if not errors and not stage_missing and checked == len(candidate_rows)
        and stage_feature_rebuilt == len(stages) and stage_feature_exact == len(stages) else "failed",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "candidate_model_version_id": str(candidate_id),
        "candidate_checkpoint_sha256": candidate_sha,
        "active_control_model_version_id": str(active_id),
        "active_control_checkpoint_sha256": active_sha,
        "future_cohort_matches": len(ids),
        "candidate_forecast_rows_checked": checked,
        "candidate_rows_with_checkpoint_inference_parity": inference_parity_rows,
        "active_control_stage_snapshots": len(stages),
        "matching_candidate_stage_snapshots": len(stages) - len(stage_missing),
        "missing_candidate_stage_snapshots": len(stage_missing),
        "live_materializer_stage_vectors_rebuilt": stage_feature_rebuilt,
        "live_materializer_stage_vectors_exact": stage_feature_exact,
        "maximum_checkpoint_replay_absolute_delta": max_delta,
        "technical_errors": dict(errors),
        "results_opened": False,
        "labels_read": False,
        "odds_read": False,
        "bankroll_operations_created": 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate-version-id", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from db.connection import SessionLocal

    with SessionLocal() as session:
        report = verify_live(session, args.candidate_version_id)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
