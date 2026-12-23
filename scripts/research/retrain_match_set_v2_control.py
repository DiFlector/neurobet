#!/usr/bin/env python3
"""Retrain a PIT v2 historical control on the frozen match/set development windows."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np

from contracts.tennis_odds_free import MATCH_SET_FEATURE_NAMES, MATCH_SET_FEATURE_VERSION, ODDS_FREE_FEATURE_NAMES
from train_independent_singles import coverage, fit_tabular, load, predict_tabular


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def paired_units(rows: list[dict], target: int) -> list[dict]:
    grouped = defaultdict(list)
    for row in rows:
        state = row["candidate_x"]
        unit = row["event"] if target == 0 else f'{row["event"]}:{int(state[0] + state[1] + 1)}'
        grouped[(row["event"], unit)].append(row)
    units = []
    for (event, unit), snapshots in grouped.items():
        labels = {int(row["label"]) for row in snapshots}
        if len(labels) != 1:
            raise ValueError("paired_validation_label_conflict")
        units.append({
            "event": event, "unit": unit, "y": labels.pop(),
            "p_candidate": float(np.mean([row["p_candidate"] for row in snapshots])),
            "p_v2": float(np.mean([row["p_v2"] for row in snapshots])),
            "snapshots": len(snapshots),
        })
    return units


def score(units: list[dict], probability_key: str) -> dict:
    by_event = defaultdict(list)
    for unit in units:
        p = min(1 - 1e-12, max(1e-12, float(unit[probability_key])))
        y = int(unit["y"])
        by_event[unit["event"]].append({
            "accuracy": float((p >= .5) == bool(y)),
            "brier": (p - y) ** 2,
            "log_loss": -(y * math.log(p) + (1 - y) * math.log(1 - p)),
        })
    per_match = [{metric: sum(row[metric] for row in values) / len(values)
                  for metric in ("accuracy", "brier", "log_loss")}
                 for values in by_event.values()]
    if not per_match:
        return {"matches": 0, "units": 0, "accuracy": None, "brier": None, "log_loss": None}
    return {metric: sum(row[metric] for row in per_match) / len(per_match)
            for metric in ("accuracy", "brier", "log_loss")} | {
                "matches": len(per_match), "units": len(units)}


def bootstrap_brier(units: list[dict], repeats: int = 10_000, seed: int = 42) -> list[float]:
    by_event = defaultdict(list)
    for unit in units:
        by_event[unit["event"]].append(unit)
    events = sorted(by_event)
    if not events:
        return []
    rng = random.Random(seed)
    result = []
    for _ in range(repeats):
        draw = [events[rng.randrange(len(events))] for _ in events]
        candidate, control = [], []
        for event in draw:
            event_units = by_event[event]
            for key, destination in (("p_candidate", candidate), ("p_v2", control)):
                losses = []
                for unit in event_units:
                    p = min(1 - 1e-12, max(1e-12, float(unit[key])))
                    losses.append((p - int(unit["y"])) ** 2)
                destination.append(sum(losses) / len(losses))
        result.append(sum(candidate) / len(candidate) - sum(control) / len(control))
    return sorted(result)


def run(args) -> dict:
    candidate_dir = args.candidate_checkpoint.parent
    payload = joblib.load(args.candidate_checkpoint)
    if tuple(payload.get("feature_names", ())) != tuple(MATCH_SET_FEATURE_NAMES):
        raise ValueError("candidate_checkpoint_contract_mismatch")
    with args.candidate_manifest.open() as stream:
        manifest = json.load(stream)
    candidate_rows, _times, candidate_counts, candidate_data_sha = load(
        args.candidate_examples, 12, tuple(MATCH_SET_FEATURE_NAMES), MATCH_SET_FEATURE_VERSION
    )
    cache = joblib.load(args.v2_cache)
    cache_meta = cache.get("identity") or {}
    cache_rows = (cache.get("data") or ([],))[0]
    if not isinstance(cache_rows, list):
        raise ValueError("v2_dataset_cache_rows_invalid")
    if any(np.asarray(row.get("x")).shape != (len(ODDS_FREE_FEATURE_NAMES),) for row in cache_rows):
        raise ValueError("v2_dataset_cache_feature_width_mismatch")

    candidate_by_key = {(row["event"], row["snapshot"]): row for row in candidate_rows}
    v2_by_key = {(row["event"], row["snapshot"]): row for row in cache_rows}
    common_keys = set(candidate_by_key) & set(v2_by_key)
    integrity = {"matched_snapshot_time_mismatches": 0, "matched_state_vector_mismatches": 0,
                 "label_conflicts": {"match": 0, "set": 0},
                 "one_sided_labels": {"match": 0, "set": 0},
                 "label_availability_gaps": {"match": 0, "set": 0},
                 "max_label_availability_gap_seconds": {"match": 0.0, "set": 0.0}}
    for key in list(common_keys):
        candidate_original, v2_original = candidate_by_key[key], v2_by_key[key]
        if abs(float(candidate_original["at"]) - float(v2_original["at"])) > 1e-6:
            integrity["matched_snapshot_time_mismatches"] += 1
            common_keys.remove(key)
            continue
        if not np.array_equal(np.asarray(candidate_original["x"][:12], dtype=np.float32),
                              np.asarray(v2_original["x"][14:], dtype=np.float32)):
            integrity["matched_state_vector_mismatches"] += 1
            common_keys.remove(key)
            continue
        candidate_row, v2_row = copy.copy(candidate_original), copy.copy(v2_original)
        candidate_row["labels"], v2_row["labels"] = list(candidate_original["labels"]), list(v2_original["labels"])
        candidate_row["available"], v2_row["available"] = list(candidate_original["available"]), list(v2_original["available"])
        for j, target in enumerate(("match", "set")):
            cy, vy = candidate_row["labels"][j], v2_row["labels"][j]
            ca, va = candidate_row["available"][j], v2_row["available"][j]
            c_valid, v_valid = np.isfinite(cy), np.isfinite(vy)
            if c_valid and v_valid and cy == vy:
                gap = abs(float(ca) - float(va))
                if gap > 1e-6:
                    integrity["label_availability_gaps"][target] += 1
                    integrity["max_label_availability_gap_seconds"][target] = max(
                        integrity["max_label_availability_gap_seconds"][target], gap
                    )
                # Use the later of the two source-availability times for both
                # fits; neither historical control can see the label early.
                shared_available = max(float(ca), float(va))
                candidate_row["available"][j] = v2_row["available"][j] = shared_available
            else:
                if c_valid and v_valid:
                    integrity["label_conflicts"][target] += 1
                elif c_valid != v_valid:
                    integrity["one_sided_labels"][target] += 1
                candidate_row["labels"][j] = v2_row["labels"][j] = np.nan
                candidate_row["available"][j] = v2_row["available"][j] = float("inf")
        candidate_by_key[key], v2_by_key[key] = candidate_row, v2_row
    common_events = {event for event, _ in common_keys}
    common_events = {event for event, _ in common_keys}
    selected_names = tuple(payload.get("selected_feature_names") or ())
    if not selected_names or any(name not in MATCH_SET_FEATURE_NAMES for name in selected_names):
        raise ValueError("candidate_selected_feature_contract_invalid")
    candidate_feature_indices = [MATCH_SET_FEATURE_NAMES.index(name) for name in selected_names]
    winner = str((json.loads((candidate_dir / "report.json").read_text())).get("winner") or "")
    method = winner.rsplit(":", 1)[-1]
    if method not in {"lr", "gb"}:
        raise ValueError("candidate_winner_algorithm_unavailable")

    report = {
        "status": "running", "kind": "same_window_historical_v2_control",
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "candidate_winner": winner, "candidate_feature_contract": MATCH_SET_FEATURE_VERSION,
        "v2_feature_contract": "tennis_odds_free_v2", "target_names": ["match", "set"],
        "seed": 42, "algorithm": method,
        "candidate_examples": str(args.candidate_examples),
        "candidate_examples_sha256": candidate_data_sha,
        "candidate_checkpoint_sha256": sha256_file(args.candidate_checkpoint),
        "candidate_manifest_sha256": sha256_file(args.candidate_manifest),
        "v2_dataset_cache": str(args.v2_cache), "v2_dataset_cache_sha256": sha256_file(args.v2_cache),
        "v2_cache_identity": cache_meta, "candidate_counts": candidate_counts,
        "candidate_cache_rows": len(candidate_rows), "v2_cache_rows": len(cache_rows),
        "common_exact_event_snapshots": len(common_keys), "common_exact_event_matches": len(common_events),
        "pairing_integrity": integrity,
        "windows": [],
        "methodology": "For each frozen candidate fold, retrain the v2 contract and the frozen candidate algorithm on matching train event IDs, PIT label cutoffs, and exact common snapshot IDs; pair validation predictions at those same snapshots. No calibration, old holdout, or future cohort is used for model selection.",
    }

    paired_all = {"match": [], "set": []}
    for fold in manifest.get("folds", []):
        train_ids = set(map(str, fold["train_event_ids"])) & common_events
        valid_ids = set(map(str, fold["validation_event_ids"])) & common_events
        train_common_keys = {key for key in common_keys if key[0] in train_ids}
        valid_common_keys = {key for key in common_keys if key[0] in valid_ids}
        train_candidate = [candidate_by_key[key] for key in train_common_keys]
        train_v2 = [v2_by_key[key] for key in train_common_keys]
        valid_candidate = [candidate_by_key[key] for key in valid_common_keys]
        valid_v2 = [v2_by_key[key] for key in valid_common_keys]
        cutoff = min((row["at"] for row in valid_candidate), default=float("inf"))
        train_cov = {"candidate": {}, "v2": {}}
        for j, target in enumerate(("match", "set")):
            train_cov["candidate"][target] = coverage(train_candidate, j, cutoff)
            train_cov["v2"][target] = coverage(train_v2, j, cutoff)
        minimums_pass = all(
            train_cov[contract][target]["matches"] >= 500
            and train_cov[contract][target]["class_a_win_rows"] > 0
            and train_cov[contract][target]["class_a_win_rows"] < train_cov[contract][target]["rows"]
            for contract in ("candidate", "v2") for target in ("match", "set")
        )
        fold_report = {"fold": fold["fold"], "train_event_ids": len(train_ids),
            "validation_event_ids": len(valid_ids), "common_train_snapshots": len(train_common_keys),
            "common_validation_snapshots": len(valid_common_keys), "train": train_cov,
            "validation": {}, "status": "blocked_minimum_or_class_missing"}
        if not minimums_pass:
            report["windows"].append(fold_report)
            continue
        candidate_model = fit_tabular(method, train_candidate, cutoff, 42, candidate_feature_indices)
        v2_model = fit_tabular(method, train_v2, cutoff, 42)
        if any(model is None for model in candidate_model + v2_model):
            fold_report["status"] = "blocked_model_target_unavailable"
            report["windows"].append(fold_report)
            continue
        candidate_probabilities = predict_tabular(candidate_model, valid_candidate, candidate_feature_indices)
        v2_probabilities = predict_tabular(v2_model, valid_v2)
        candidate_index = {key: index for index, key in enumerate(valid_common_keys)}
        v2_index = {key: index for index, key in enumerate(valid_common_keys)}
        paired = {target: [] for target in ("match", "set")}
        label_conflicts = {target: 0 for target in paired}
        for key in valid_common_keys:
            candidate_row = candidate_by_key[key]
            v2_row = v2_by_key[key]
            for j, target in enumerate(("match", "set")):
                cy, vy = candidate_row["labels"][j], v2_row["labels"][j]
                ca, va = candidate_row["available"][j], v2_row["available"][j]
                if not (np.isfinite(cy) and np.isfinite(vy) and cy == vy
                        and ca <= float("inf") and va <= float("inf")):
                    if np.isfinite(cy) and np.isfinite(vy) and cy != vy:
                        label_conflicts[target] += 1
                    continue
                index = candidate_index[key]
                paired[target].append({"event": key[0], "candidate_x": candidate_row["x"],
                    "label": int(cy), "p_candidate": float(candidate_probabilities[index, j]),
                    "p_v2": float(v2_probabilities[index, j]), "set": j})
        for target, j in (("match", 0), ("set", 1)):
            units = paired_units(paired[target], j)
            candidate_validation = score(units, "p_candidate")
            v2_validation = score(units, "p_v2")
            both_classes = {unit["y"] for unit in units} == {0, 1}
            fold_report["validation"][target] = {
                "paired_snapshots": sum(unit["snapshots"] for unit in units),
                "label_conflicts": label_conflicts[target], "both_classes": both_classes,
                "candidate": candidate_validation, "v2_control": v2_validation,
                "accuracy_delta_candidate_minus_v2": candidate_validation["accuracy"] - v2_validation["accuracy"] if units else None,
                "brier_delta_candidate_minus_v2": candidate_validation["brier"] - v2_validation["brier"] if units else None,
                "log_loss_delta_candidate_minus_v2": candidate_validation["log_loss"] - v2_validation["log_loss"] if units else None,
            }
            paired_all[target].extend(paired[target])
        validation_pass = all(
            fold_report["validation"][target]["candidate"]["matches"] >= 100
            and fold_report["validation"][target]["both_classes"]
            for target in ("match", "set")
        )
        fold_report["status"] = "passed" if validation_pass else "insufficient_paired_validation"
        report["windows"].append(fold_report)

    report["overall"] = {}
    for j, target in enumerate(("match", "set")):
        units = paired_units(paired_all[target], j)
        candidate_metrics, v2_metrics = score(units, "p_candidate"), score(units, "p_v2")
        deltas = bootstrap_brier(units)
        report["overall"][target] = {
            "candidate": candidate_metrics, "v2_control": v2_metrics,
            "accuracy_delta_candidate_minus_v2": candidate_metrics["accuracy"] - v2_metrics["accuracy"] if units else None,
            "brier_delta_candidate_minus_v2": candidate_metrics["brier"] - v2_metrics["brier"] if units else None,
            "brier_delta_95_ci": [deltas[249], deltas[9749]] if len(deltas) == 10000 else None,
            "log_loss_delta_candidate_minus_v2": candidate_metrics["log_loss"] - v2_metrics["log_loss"] if units else None,
            "both_classes": {unit["y"] for unit in units} == {0, 1},
        }
    report["status"] = "development_control_complete" if len(report["windows"]) == 4 and all(
        fold["status"] == "passed" for fold in report["windows"]
    ) else "blocked_insufficient_v2_control_overlap"
    report["scope_limit"] = "Previously inspected development folds only; this is not future holdout, active-vs-candidate release evidence, or a new independent confirmation."
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-examples", required=True, type=Path)
    parser.add_argument("--candidate-checkpoint", required=True, type=Path)
    parser.add_argument("--candidate-manifest", required=True, type=Path)
    parser.add_argument("--v2-cache", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    result = run(parser.parse_args())
    print(json.dumps({"status": result["status"], "overall": result["overall"],
                      "windows": [{"fold": row["fold"], "status": row["status"],
                                   "validation": row.get("validation")} for row in result["windows"]]},
                     ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
