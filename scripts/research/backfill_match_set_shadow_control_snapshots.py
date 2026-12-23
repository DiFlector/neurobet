#!/usr/bin/env python3
"""Recover missing frozen-candidate forecasts at exact active control stages.

This narrowly scoped PIT replay does not read labels, odds, or strategy results.
It only writes the frozen SHADOW candidate's forecast snapshots for active
control timestamps that were missed by a transient live feature serialization
bug. Default mode is a dry run; --apply is required to write snapshots.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def choose_stage_snapshots(forecast_rows):
    """Match the release report's first-per-set start/4-game/8-game rule."""
    grouped = {}
    for row in forecast_rows:
        state = (row.forecast_json or {}).get("state") or {}
        try:
            set_number = int(state.get("sets_a", 0)) + int(state.get("sets_b", 0)) + 1
            games_a, games_b = int(state.get("games_a", 0)), int(state.get("games_b", 0))
        except (TypeError, ValueError):
            continue
        completed_set = ((max(games_a, games_b) >= 6 and abs(games_a - games_b) >= 2)
                         or sorted((games_a, games_b)) == [6, 7])
        if completed_set:
            continue
        grouped.setdefault((row.event_id, set_number), []).append((row, games_a + games_b))

    chosen = {}
    for snapshots in grouped.values():
        snapshots.sort(key=lambda item: item[0].observed_at)
        for minimum_games in (0, 4, 8):
            selected = next((row for row, games in snapshots if games >= minimum_games), None)
            if selected is not None:
                chosen[(selected.event_id, selected.observed_at)] = selected
    return chosen


def _cohort_is_future(states, checkpoint_data) -> bool:
    live_times = [row.observed_at for row in states if str(row.status or "").lower() == "live"]
    if not live_times:
        return False
    frozen = datetime.fromisoformat(str(checkpoint_data["checkpoint_frozen_at"]).replace("Z", "+00:00"))
    registered = datetime.fromisoformat(str(checkpoint_data["shadow_registered_at"]).replace("Z", "+00:00"))
    return min(map(_utc, live_times)) > max(_utc(frozen), _utc(registered))


def recover(session, candidate_version_id: str, *, apply: bool = False) -> dict[str, Any]:
    """Preview or write missing candidate rows using exact PIT control states."""
    from db.models.events import Event, EventStateSnapshot
    from db.models.ml_registry import ModelVersion
    from db.models.predictions import TennisForecastSnapshot

    candidate_id = UUID(candidate_version_id)
    candidate_row = session.query(ModelVersion).filter(ModelVersion.id == candidate_id).one_or_none()
    if candidate_row is None or candidate_row.model_name != "tennis_independent_match_set" \
            or candidate_row.status != "SHADOW":
        raise ValueError("candidate_uuid_must_select_match_set_shadow")
    metrics = candidate_row.metrics or {}
    expected_candidate_hash = metrics.get("checkpoint_sha256")
    if not expected_candidate_hash or sha256_file(candidate_row.artifact_path) != expected_candidate_hash:
        raise ValueError("candidate_checkpoint_hash_mismatch")
    registration = metrics.get("candidate_registration") or {}
    control = registration.get("active_control") or {}
    try:
        control_id = UUID(str(control["active_model_version_id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("missing_frozen_active_control_uuid") from exc
    active_row = session.query(ModelVersion).filter(ModelVersion.id == control_id).one_or_none()
    if (active_row is None or active_row.status != "ACTIVE"
            or active_row.model_name != control.get("active_model_name")
            or active_row.version_tag != control.get("active_version_tag")
            or sha256_file(active_row.artifact_path) != control.get("active_checkpoint_sha256")):
        raise ValueError("frozen_active_control_changed")

    eligible_ids = set(map(str, (metrics.get("match_set_collection") or {}).get("eligible_event_keys") or []))
    eligible_uuid_ids = [UUID(value) for value in eligible_ids if re.fullmatch(r"[0-9a-fA-F-]{36}", value)]
    if not eligible_uuid_ids:
        return {"status": "no_eligible_events", "events": 0, "would_backfill": 0, "backfilled": 0}

    registered_at = _utc(candidate_row.created_at)
    active_rows = session.query(TennisForecastSnapshot).filter(
        TennisForecastSnapshot.event_id.in_(eligible_uuid_ids),
        TennisForecastSnapshot.model_name == active_row.model_name,
        TennisForecastSnapshot.model_version == active_row.version_tag,
        TennisForecastSnapshot.observed_at > registered_at,
    ).order_by(TennisForecastSnapshot.event_id, TennisForecastSnapshot.observed_at).all()
    selected_control = choose_stage_snapshots(active_rows)
    candidate_rows = session.query(TennisForecastSnapshot).filter(
        TennisForecastSnapshot.event_id.in_(eligible_uuid_ids),
        TennisForecastSnapshot.model_name == candidate_row.model_name,
        TennisForecastSnapshot.model_version == candidate_row.version_tag,
        TennisForecastSnapshot.observed_at > registered_at,
    ).all()
    candidate_keys = {(row.event_id, row.observed_at) for row in candidate_rows}
    missing = [(key, row) for key, row in selected_control.items() if key not in candidate_keys]

    from app.composite_predictor import load_predictor
    from app.independent_singles_features import build_live_match_set_features, match_set_feature_vector
    from app.independent_singles_combat import persist_independent_forecast

    predictor = load_predictor(candidate_row.artifact_path)
    checkpoint_data = predictor.checkpoint_data or {}
    # The live registry loader binds these runtime identity fields from the
    # ModelVersion row; they are intentionally absent from the frozen artifact.
    checkpoint_data["model_version_id"] = str(candidate_id)
    checkpoint_data["model_name"] = candidate_row.model_name
    checkpoint_data["version_tag"] = candidate_row.version_tag
    checkpoint_data["shadow_registered_at"] = candidate_row.created_at.isoformat()
    if str(checkpoint_data.get("model_version_id")) != str(candidate_id) \
            or checkpoint_data.get("kind") != "independent_singles_match_set_v1":
        raise ValueError("candidate_artifact_identity_mismatch")

    event_rows = session.query(Event).filter(Event.id.in_(eligible_uuid_ids)).all()
    events = {row.id: row for row in event_rows}
    examined = []
    recovered = 0
    for (event_id, observed_at), control_snapshot in missing:
        savepoint = session.begin_nested() if apply else None
        try:
            history = session.query(EventStateSnapshot).filter(
                EventStateSnapshot.event_id == event_id,
                EventStateSnapshot.observed_at <= observed_at,
            ).order_by(EventStateSnapshot.observed_at.asc()).all()
            source_state = next((row for row in reversed(history) if row.observed_at == observed_at), None)
            if source_state is None or str(source_state.status or "").lower() != "live":
                raise ValueError("exact_live_control_state_missing")
            if not _cohort_is_future(history, checkpoint_data):
                raise ValueError("event_first_live_state_not_after_freeze")
            event = events.get(event_id)
            if event is None:
                raise ValueError("cohort_event_missing")
            # The immutable state row, not today's event status, determines
            # whether this exact historical control point was live.
            historical_event = SimpleNamespace(
                id=event.id, source=event.source, source_event_id=event.source_event_id,
                status="live", participant_a_id=event.participant_a_id,
                participant_b_id=event.participant_b_id,
                participant_a_name=event.participant_a_name,
                participant_b_name=event.participant_b_name,
                metadata_json=event.metadata_json,
                quality_score=event.quality_score,
            )
            state_values, player_values, cutoff, sources = build_live_match_set_features(
                session, historical_event, history, _utc(observed_at),
            )
            vector = match_set_feature_vector(event_id, state_values, player_values, cutoff)
            sources.append({
                "kind": "match_set_shadow_control_stage_recovery",
                "reason": "live_candidate_capture_format_bug_repaired",
                "control_snapshot_id": str(control_snapshot.id),
                "control_state_digest": control_snapshot.state_digest,
                "control_model_name": active_row.model_name,
                "control_model_version": active_row.version_tag,
                "available_at": _utc(observed_at).isoformat(),
                "replayed_at": datetime.now(timezone.utc).isoformat(),
            })
            if apply:
                wrote = persist_independent_forecast(
                    session, historical_event, predictor, vector.features, cutoff,
                    sources, source_state,
                )
                if wrote:
                    session.flush()
                    recovered += 1
            if savepoint is not None:
                savepoint.commit()
            examined.append({"event_id": str(event_id), "observed_at": _utc(observed_at).isoformat(),
                             "status": "written" if apply else "ready"})
        except Exception as exc:
            if savepoint is not None:
                savepoint.rollback()
            examined.append({"event_id": str(event_id), "observed_at": _utc(observed_at).isoformat(),
                             "status": "blocked", "reason": f"{type(exc).__name__}:{exc}"})

    if apply:
        session.commit()
    return {
        "status": "applied" if apply else "dry_run",
        "candidate_version_id": str(candidate_id),
        "candidate_version_tag": candidate_row.version_tag,
        "active_control_version_id": str(active_row.id),
        "cohort_events": len(eligible_ids),
        "active_control_stage_snapshots": len(selected_control),
        "candidate_stage_snapshots_before": len(selected_control) - len(missing),
        "missing_control_stage_snapshots": len(missing),
        "ready_or_written": sum(row["status"] in {"ready", "written"} for row in examined),
        "blocked": sum(row["status"] == "blocked" for row in examined),
        "backfilled": recovered,
        "results_opened": False,
        "bankroll_operations_created": 0,
        "snapshots": examined,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate-version-id", required=True)
    parser.add_argument("--apply", action="store_true", help="Persist PIT-replayed candidate forecasts.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    from db.connection import SessionLocal

    with SessionLocal() as session:
        report = recover(session, args.candidate_version_id, apply=args.apply)
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload)
    print(payload, end="")
    return 0 if report.get("blocked", 0) == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
