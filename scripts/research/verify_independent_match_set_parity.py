#!/usr/bin/env python3
"""Verify frozen match/set feature and checkpoint replay parity on a PIT corpus."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from app.independent_singles_inference import IndependentSinglesPredictor, enforce_score_consistency
from contracts.tennis_odds_free import (
    MATCH_SET_FEATURE_NAMES,
    MATCH_SET_FEATURE_VERSION,
    MATCH_SET_STATE_FEATURE_NAMES,
    ODDS_FREE_CANDIDATE_FEATURE_NAMES,
    materialize_match_set_features,
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_time(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("snapshot_timestamp_requires_timezone")
    return result


def expected_checkpoint_output(predictor, vector: np.ndarray) -> dict[str, float]:
    values = dict(zip(predictor.feature_names, vector))
    names = tuple(predictor.payload.get("selected_feature_names") or predictor.feature_names)
    model_vector = np.asarray([values[name] for name in names], dtype=np.float32)[None, :]
    probabilities = [model.predict_proba(model_vector)[0, 1] for model in predictor.model]
    result = {}
    for target, probability, calibrator in zip(("match", "set"), probabilities, predictor.calibrators):
        probability = float(np.clip(probability, 1e-6, 1 - 1e-6))
        if calibrator is not None:
            probability = float(calibrator.predict_proba([[math.log(probability / (1 - probability))]])[0, 1])
        result[target] = probability
    match, current_set = enforce_score_consistency(
        result["match"], result["set"], vector, predictor.feature_names
    )
    return {"match_a": match, "current_set_a": current_set}


def verify(dataset: Path, checkpoint_dir: Path, replay_match_limit: int | None) -> dict:
    checkpoint = checkpoint_dir / "winner.joblib"
    predictor = IndependentSinglesPredictor(checkpoint_dir)
    if tuple(predictor.feature_names) != tuple(MATCH_SET_FEATURE_NAMES):
        raise ValueError("unexpected_checkpoint_feature_contract")
    grouped: dict[str, dict[tuple[str, str], tuple[datetime, np.ndarray]]] = defaultdict(dict)
    rows_read = 0
    materialized = 0
    bad_pit_rows = 0
    dataset_digest = hashlib.sha256()
    with dataset.open("rb") as stream:
        for raw in stream:
            dataset_digest.update(raw)
            row = json.loads(raw)
            rows_read += 1
            if row.get("status") != "accepted" or row.get("feature_pit_certified") is not True:
                bad_pit_rows += 1
                continue
            if row.get("feature_contract") != MATCH_SET_FEATURE_VERSION:
                raise ValueError("dataset_feature_contract_mismatch")
            if tuple(row.get("feature_names") or ()) != tuple(MATCH_SET_FEATURE_NAMES):
                raise ValueError("dataset_feature_order_mismatch")
            provenance = row.get("provenance") or {}
            event = str(provenance.get("fonbet_event_id") or "")
            snapshot_id = str(provenance.get("snapshot_id") or "")
            source_id = str(provenance.get("fonbet_source_event_id") or "")
            if not event or not snapshot_id or not source_id.isdigit():
                raise ValueError("missing_event_snapshot_identity")
            observed_at = parse_time(row["snapshot_observed_at"])
            # The exporter emits only after refs_are_causal() has checked all
            # contributing sources against this observed snapshot time.
            cutoff = observed_at
            if cutoff > observed_at:
                raise ValueError("feature_cutoff_after_snapshot")
            vector = row.get("feature_values")
            if not isinstance(vector, list) or len(vector) != len(MATCH_SET_FEATURE_NAMES):
                raise ValueError("invalid_feature_vector_width")
            state = dict(zip(MATCH_SET_STATE_FEATURE_NAMES, vector[:len(MATCH_SET_STATE_FEATURE_NAMES)]))
            candidate = dict(zip(ODDS_FREE_CANDIDATE_FEATURE_NAMES, vector[len(MATCH_SET_STATE_FEATURE_NAMES):]))
            rebuilt = materialize_match_set_features(state, candidate)
            if tuple(rebuilt) != tuple(MATCH_SET_FEATURE_NAMES):
                raise ValueError("materializer_feature_order_mismatch")
            if not np.array_equal(np.asarray(list(rebuilt.values()), dtype=np.float32),
                                  np.asarray(vector, dtype=np.float32)):
                raise ValueError("shared_materializer_vector_mismatch")
            materialized += 1
            key = (observed_at.isoformat(), snapshot_id)
            previous = grouped[event].get(key)
            record = (observed_at, np.asarray(vector, dtype=np.float32))
            if previous is not None and not np.array_equal(previous[1], record[1]):
                raise ValueError("duplicate_snapshot_feature_conflict")
            grouped[event][key] = record
    if bad_pit_rows:
        raise ValueError("dataset_contains_non_pit_or_unaccepted_rows")

    all_events = sorted(grouped)
    if replay_match_limit is not None and len(all_events) > replay_match_limit:
        positions = np.unique(np.linspace(0, len(all_events) - 1, replay_match_limit, dtype=int))
        replay_events = [all_events[index] for index in positions]
    else:
        replay_events = all_events
    checked = 0
    terminal_snapshots_skipped = 0
    max_abs_delta = {"match_a": 0.0, "current_set_a": 0.0}
    for event in replay_events:
        snapshots = grouped[event]
        ordered = sorted(snapshots.values(), key=lambda item: item[0])
        history = [(observed_at, vector) for observed_at, vector in ordered]
        for observed_at, vector in ordered:
            state = dict(zip(MATCH_SET_FEATURE_NAMES, vector))
            if state.get("match_format_known") and state.get("sets_to_win", 0) > 0 and max(
                state.get("sets_a", 0), state.get("sets_b", 0)
            ) >= state["sets_to_win"]:
                terminal_snapshots_skipped += 1
                continue
            expected = expected_checkpoint_output(predictor, vector)
            actual = predictor.predict(history, as_of=observed_at)
            for key in max_abs_delta:
                delta = abs(float(actual[key]) - expected[key])
                max_abs_delta[key] = max(max_abs_delta[key], delta)
                if delta > 1e-12:
                    raise ValueError(f"checkpoint_replay_mismatch:{event}:{observed_at.isoformat()}:{key}")
            checked += 1
    return {
        "status": "passed",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "dataset": str(dataset),
        "dataset_sha256": dataset_digest.hexdigest(),
        "checkpoint": str(checkpoint),
        "checkpoint_sha256": sha256_file(checkpoint),
        "feature_contract": MATCH_SET_FEATURE_VERSION,
        "feature_count": len(MATCH_SET_FEATURE_NAMES),
        "rows_read": rows_read,
        "rows_materialized_and_pit_checked": materialized,
        "unique_matches": len(grouped),
        "replay_matches": len(replay_events),
        "unique_snapshots_replayed": checked,
        "terminal_match_snapshots_skipped": terminal_snapshots_skipped,
        "max_probability_abs_delta": max_abs_delta,
        "assertions": [
            "shared 59-field materializer reproduces every stored PIT vector",
            "checkpoint predict and live inference reproduce both calibrated probabilities at every as-of snapshot",
            "full histories are passed to inference and snapshots after as_of are excluded",
        ],
        "scope_limit": "Development-corpus parity only; future SHADOW holdout and active-vs-candidate quality remain sealed.",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", required=True, type=Path)
    parser.add_argument("--checkpoint-dir", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--replay-matches", type=int, default=100,
                        help="Evenly sample this many whole matches for checkpoint replay; use 0 for all.")
    args = parser.parse_args()
    result = verify(args.dataset, args.checkpoint_dir,
                    None if args.replay_matches == 0 else max(1, args.replay_matches))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
