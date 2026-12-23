#!/usr/bin/env python3
"""Materialize PIT 59-field match/set examples from a frozen census JSONL."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from db.connection import SessionLocal
from db.models import Event, TennisEventAttributeObservation
from contracts.tennis_pit import resolve_event_attribute_observations
from contracts.tennis_odds_free import (
    ODDS_FREE_CANDIDATE_FEATURE_NAMES, ODDS_FREE_FEATURE_NAMES,
    materialize_match_set_features,
)
try:
    from app.player_metrics import load_player_metric
except ModuleNotFoundError:
    from player_metrics import load_player_metric
from tennis_adapter.odds_free_features import materialize_odds_free_candidate_v3

MATCH_SET_FEATURE_VERSION = "tennis_independent_match_set_v1"
MATCH_SET_STATE_FEATURE_NAMES = tuple(ODDS_FREE_FEATURE_NAMES[14:])
MATCH_SET_FEATURE_NAMES = MATCH_SET_STATE_FEATURE_NAMES + tuple(ODDS_FREE_CANDIDATE_FEATURE_NAMES)


def dt(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def choose_indices(count, limit):
    if count <= limit:
        return list(range(count))
    if limit <= 1:
        return [0]
    values = [round(i * (count - 1) / (limit - 1)) for i in range(limit)]
    return list(dict.fromkeys(values))


def refs_are_causal(refs, cutoff):
    for ref in refs:
        if not isinstance(ref, dict):
            return False
        for key in ("available_at", "identity_available_at", "canonical_identity_available_at"):
            source_at = dt(ref.get(key))
            if source_at and source_at > cutoff:
                return False
    return True


def file_sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def export(input_path: Path, output_path: Path, limit_events: int | None = None) -> dict:
    digest = hashlib.sha256()
    counts = defaultdict(int)
    index_path = output_path.with_suffix(output_path.suffix + ".index.sqlite")
    if index_path.exists():
        index_path.unlink()
    index = sqlite3.connect(index_path)
    index.executescript("""
        PRAGMA journal_mode=OFF;
        PRAGMA synchronous=OFF;
        CREATE TABLE states (
            event_id TEXT NOT NULL, source_event_id TEXT NOT NULL,
            observed_at TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            state_values TEXT NOT NULL, conflict INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(event_id, observed_at, snapshot_id)
        );
        CREATE TABLE targets (
            event_id TEXT NOT NULL, observed_at TEXT NOT NULL, snapshot_id TEXT NOT NULL,
            target TEXT NOT NULL, label INTEGER, available_at TEXT, set_number INTEGER,
            conflict INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(event_id, observed_at, snapshot_id, target)
        );
    """)
    with input_path.open("rb") as stream:
        for line in stream:
            digest.update(line)
            row = json.loads(line)
            if row.get("target") not in ("match", "set"):
                continue
            availability = row.get("feature_availability") or {}
            if not availability.get("certified"):
                counts["state_pit_rejected"] += 1
                continue
            observed_at = dt(row.get("snapshot_observed_at"))
            label_at = dt(row.get("label_available_at"))
            values = row.get("feature_values")
            if isinstance(values, dict) and set(values) == set(ODDS_FREE_FEATURE_NAMES):
                values = [values[name] for name in ODDS_FREE_FEATURE_NAMES]
            if (observed_at is None or label_at is None or label_at <= observed_at
                    or not isinstance(values, list) or len(values) != 26
                    or row.get("label") not in (0, 1)
                    or not all(isinstance(value, (int, float)) and math.isfinite(value) for value in values)):
                counts["invalid_or_noncausal_label"] += 1
                continue
            event_id = str(row.get("fonbet_event_id") or "")
            source_event_id = str(row.get("fonbet_source_event_id") or "")
            if not event_id or not source_event_id.isdigit():
                counts["invalid_event_identity"] += 1
                continue
            snapshot_id = str(row.get("snapshot_id") or "")
            if not snapshot_id:
                counts["snapshot_id_missing"] += 1
                continue
            state_values = {name: float(values[14 + i]) for i, name in enumerate(MATCH_SET_STATE_FEATURE_NAMES)}
            state_json = json.dumps(state_values, sort_keys=True, separators=(",", ":"))
            index.execute("""INSERT INTO states(event_id,source_event_id,observed_at,snapshot_id,state_values)
                VALUES(?,?,?,?,?) ON CONFLICT(event_id,observed_at,snapshot_id) DO UPDATE SET
                conflict=1 WHERE states.source_event_id<>excluded.source_event_id
                    OR states.state_values<>excluded.state_values""",
                (event_id, source_event_id, observed_at.isoformat(), snapshot_id, state_json))
            target = row["target"]
            index.execute("""INSERT INTO targets(event_id,observed_at,snapshot_id,target,label,available_at,set_number,conflict)
                VALUES(?,?,?,?,?,?,?,0) ON CONFLICT(event_id,observed_at,snapshot_id,target) DO UPDATE SET
                conflict=CASE WHEN targets.label<>excluded.label THEN 1 ELSE targets.conflict END,
                available_at=MIN(targets.available_at,excluded.available_at)""",
                          (event_id, observed_at.isoformat(), snapshot_id, target, int(row["label"]),
                           label_at.isoformat(), row.get("set_number")))
            counts["candidate_rows_" + target] += 1
        index.commit()
    counts["conflicting_state_identity_or_features"] = index.execute(
        "SELECT COUNT(*) FROM states WHERE conflict=1").fetchone()[0]
    counts["conflicting_target_labels"] = index.execute(
        "SELECT COUNT(*) FROM targets WHERE conflict=1").fetchone()[0]

    event_ids = [row[0] for row in index.execute("SELECT DISTINCT event_id FROM states ORDER BY event_id")]
    if limit_events is not None:
        event_ids = event_ids[:max(0, limit_events)]
    report = {
        "status": "running", "feature_contract": MATCH_SET_FEATURE_VERSION,
        "feature_names": list(MATCH_SET_FEATURE_NAMES), "input": str(input_path),
        "input_sha256": digest.hexdigest(), "event_ids_selected": len(event_ids),
        "sampling": "collapse identical 12-field match-state polls; choose up to 12 evenly spaced states per event",
        "player_metric_as_of": "first retained poll per event; causal profile reused for subsequent states",
        "selected_event_ids": event_ids,
        "counts": dict(counts), "output": str(output_path),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    accepted = 0
    with SessionLocal() as session, output_path.open("w", encoding="utf-8") as out:
        event_rows = session.query(Event).filter(Event.id.in_(event_ids)).all() if event_ids else []
        events = {str(row.id): row for row in event_rows}
        observation_cache = {}
        for event_id in event_ids:
            event_groups = {}
            for source_event_id, observed_raw, snapshot_id, state_raw, state_conflict in index.execute(
                "SELECT source_event_id,observed_at,snapshot_id,state_values,conflict FROM states WHERE event_id=? ORDER BY observed_at,snapshot_id",
                (event_id,),
            ):
                observed_at = dt(observed_raw)
                key = (observed_at.isoformat(), snapshot_id)
                event_groups[key] = {
                    "event_id": event_id, "source_event_id": source_event_id,
                    "snapshot_id": snapshot_id, "observed_at": observed_at,
                    "state_values": json.loads(state_raw), "targets": {},
                    "conflict": bool(state_conflict),
                }
            for observed_raw, snapshot_id, target, label_value, available_raw, set_number, conflict in index.execute(
                "SELECT observed_at,snapshot_id,target,label,available_at,set_number,conflict FROM targets WHERE event_id=?",
                (event_id,),
            ):
                entry = event_groups.get((dt(observed_raw).isoformat(), snapshot_id))
                if entry is not None:
                    entry["targets"][target] = {"value": label_value, "available_at": dt(available_raw),
                                                "set_number": set_number, "conflict": bool(conflict)}
            event = events.get(event_id)
            if event is None:
                counts["event_missing"] += 1
                continue
            event_source_id = str(event.source_event_id or "")
            if str(event.source or "").lower() != "fonbet" or not event_source_id.isdigit():
                counts["event_identity_rejected"] += len(event_groups)
                continue
            expected_source_ids = {state["source_event_id"] for state in event_groups.values()}
            if expected_source_ids != {event_source_id}:
                counts["event_identity_mismatch"] += len(event_groups)
                continue
            states = sorted(event_groups.values(), key=lambda item: (item["observed_at"], item["snapshot_id"]))
            states = [state for state in states if not state["conflict"]]
            distinct_states = []
            previous_signature = None
            for state in states:
                signature = tuple(state["state_values"][name] for name in MATCH_SET_STATE_FEATURE_NAMES)
                if signature == previous_signature:
                    counts["duplicate_state_collapsed"] += 1
                    previous = distinct_states[-1]
                    for target, label in state["targets"].items():
                        old = previous["targets"].get(target)
                        if old is None:
                            previous["targets"][target] = label
                        elif old.get("value") != label.get("value"):
                            previous["targets"][target] = {"conflict": True}
                            counts["conflicting_target_labels"] += 1
                    continue
                distinct_states.append(state)
                previous_signature = signature
            states = [distinct_states[i] for i in choose_indices(len(distinct_states), 12)]
            # This immutable first-poll profile is a conservative PIT input
            # for every later state in the same match. It keeps the export
            # causal while avoiding repeated identity/history resolution.
            event_metric_cache = {}
            event_metric_cutoff = states[0]["observed_at"] if states else None
            materialized = []
            last_signature = None
            last_state = None
            for state in states:
                at = state["observed_at"]
                side_metrics = {}
                for side, participant_id in (("a", event.participant_a_id), ("b", event.participant_b_id)):
                    cache_key = str(participant_id) if participant_id else None
                    if cache_key and cache_key not in event_metric_cache:
                        event_metric_cache[cache_key] = load_player_metric(
                            session, participant_id, event_metric_cutoff
                        ) or {}
                    side_metrics[side] = event_metric_cache.get(cache_key, {}) if cache_key else {}
                obs_key = (event_id, at.isoformat())
                if obs_key not in observation_cache:
                    observations = session.query(TennisEventAttributeObservation).filter(
                        TennisEventAttributeObservation.event_id == event.id,
                        TennisEventAttributeObservation.available_at <= at,
                    ).order_by(TennisEventAttributeObservation.available_at,
                               TennisEventAttributeObservation.id).all()
                    observation_cache[obs_key] = resolve_event_attribute_observations(observations, at)
                surface = observation_cache[obs_key].get("surface")
                candidate = materialize_odds_free_candidate_v3(
                    side_metrics,
                    surface.value_json.get("value") if surface else None,
                    surface.available_at if surface else None,
                    at,
                )
                candidate_values = candidate["feature_vector"]
                vector = materialize_match_set_features(state["state_values"], candidate_values)
                if tuple(vector) != tuple(MATCH_SET_FEATURE_NAMES):
                    counts["feature_order_rejected"] += 1
                    continue
                if not refs_are_causal(candidate.get("source_observations", []), at):
                    counts["future_candidate_source_rejected"] += 1
                    continue
                signature = tuple(vector[name] for name in MATCH_SET_FEATURE_NAMES)
                if signature == last_signature:
                    counts["duplicate_state_collapsed"] += 1
                    for target, label in state["targets"].items():
                        previous = last_state["targets"].get(target)
                        if previous is None:
                            last_state["targets"][target] = label
                        elif previous.get("value") != label.get("value"):
                            last_state["targets"][target] = {"conflict": True}
                            counts["conflicting_target_labels"] += 1
                    continue
                last_signature = signature
                state["feature_vector"] = vector
                state["candidate_sources"] = candidate.get("source_observations", [])
                materialized.append(state)
                last_state = state
            for state in materialized:
                for target, label in state["targets"].items():
                    if label.get("conflict"):
                        counts["conflicting_target_rows_rejected"] += 1
                        continue
                    if label["available_at"] <= state["observed_at"]:
                        counts["label_after_cutoff_rejected"] += 1
                        continue
                    row = {
                        "target": target, "status": "accepted", "feature_pit_certified": True,
                        "feature_contract": MATCH_SET_FEATURE_VERSION,
                        "feature_names": list(MATCH_SET_FEATURE_NAMES),
                        "feature_values": [state["feature_vector"][name] for name in MATCH_SET_FEATURE_NAMES],
                        "label": label["value"],
                        "snapshot_observed_at": state["observed_at"].isoformat(),
                        "label_available_at": label["available_at"].isoformat(),
                        "provenance": {"fonbet_event_id": event_id,
                            "fonbet_source_event_id": state["source_event_id"],
                            "snapshot_id": state["snapshot_id"],
                            "candidate_sources": state["candidate_sources"]},
                    }
                    out.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
                    accepted += 1
                    counts["accepted_" + target] += 1
            out.flush()
    output_digest = file_sha256(output_path)
    report.update(status="complete", counts=dict(counts), accepted_examples=accepted,
                  selected_unique_matches=len(event_ids), output_sha256=output_digest)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--limit-events", type=int)
    parser.add_argument("--report")
    args = parser.parse_args()
    result = export(Path(args.input), Path(args.output), args.limit_events)
    report_path = Path(args.report) if args.report else Path(args.output).with_suffix(".report.json")
    report_path.write_text(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
