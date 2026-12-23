"""Match-weighted metrics for paired tennis match/set release evidence."""
from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Iterable


def aggregate_units(snapshots: Iterable[dict]) -> list[dict]:
    """Average repeated snapshots within event/target units before scoring."""
    grouped = defaultdict(list)
    for row in snapshots:
        grouped[(row["event_id"], row["unit_id"])].append(row)
    units = []
    for (event_id, unit_id), rows in grouped.items():
        labels = {int(row["y"]) for row in rows}
        if len(labels) != 1:
            raise ValueError("conflicting_labels_within_target_unit")
        units.append({
            "event_id": event_id,
            "unit_id": unit_id,
            "p_candidate": sum(float(row["p_candidate"]) for row in rows) / len(rows),
            "p_active": sum(float(row["p_active"]) for row in rows) / len(rows),
            "y": labels.pop(),
            "snapshots": len(rows),
        })
    return units


def _unit_scores(units: list[dict], model_key: str) -> dict[str, float]:
    if not units:
        raise ValueError("cannot_score_empty_units")
    briers, log_losses, accuracies = [], [], []
    for unit in units:
        probability = min(1 - 1e-12, max(1e-12, float(unit[model_key])))
        label = int(unit["y"])
        briers.append((probability - label) ** 2)
        log_losses.append(-(label * math.log(probability) + (1 - label) * math.log(1 - probability)))
        accuracies.append(float((probability >= .5) == bool(label)))
    return {"accuracy": sum(accuracies) / len(units),
            "brier": sum(briers) / len(units),
            "log_loss": sum(log_losses) / len(units)}


def match_weighted_scores(units: list[dict], model_key: str) -> dict[str, float]:
    """Score target units inside each match, then give each match equal weight."""
    if not units:
        return {"accuracy": None, "brier": None, "log_loss": None, "matches": 0, "units": 0}
    by_match = defaultdict(list)
    for unit in units:
        by_match[unit["event_id"]].append(unit)
    scores = [_unit_scores(rows, model_key) for rows in by_match.values()]
    return {metric: sum(row[metric] for row in scores) / len(scores)
            for metric in ("accuracy", "brier", "log_loss")} | {
                "matches": len(scores), "units": len(units)}


def paired_match_bootstrap(units: list[dict], *, iterations: int = 10_000, seed: int = 42) -> list[float]:
    """Return candidate-minus-active Brier deltas sampled by whole match."""
    by_match = defaultdict(list)
    for unit in units:
        by_match[unit["event_id"]].append(unit)
    events = sorted(by_match)
    if not events:
        return []
    rng = random.Random(seed)
    deltas = []
    for _ in range(iterations):
        sample = [events[rng.randrange(len(events))] for _ in events]
        candidate, active = [], []
        for event in sample:
            candidate.append(_unit_scores(by_match[event], "p_candidate")["brier"])
            active.append(_unit_scores(by_match[event], "p_active")["brier"])
        deltas.append(sum(c - a for c, a in zip(candidate, active)) / len(sample))
    return sorted(deltas)


def calibration_by_match(units: list[dict], bins: int = 10) -> list[dict]:
    by_match = defaultdict(list)
    for unit in units:
        by_match[unit["event_id"]].append(unit)
    grouped = defaultdict(list)
    for rows in by_match.values():
        probability = sum(row["p_candidate"] for row in rows) / len(rows)
        outcome = sum(row["y"] for row in rows) / len(rows)
        grouped[min(bins - 1, int(probability * bins))].append((probability, outcome))
    return [{"bin": index, "matches": len(rows),
             "mean_probability": sum(p for p, _ in rows) / len(rows),
             "observed_rate": sum(y for _, y in rows) / len(rows)}
            for index, rows in sorted(grouped.items())]


def stage_units(snapshots: list[dict], stage: str) -> list[dict]:
    return aggregate_units(row for row in snapshots if row.get("stage") == stage)


def missingness_slices(snapshots: list[dict]) -> dict[str, list[dict]]:
    groups = {
        "history_missing": lambda m: m.get("history_missing", False),
        "history_available": lambda m: not m.get("history_missing", False),
        "serve_return_missing": lambda m: m.get("serve_return_missing", False),
        "serve_return_available": lambda m: not m.get("serve_return_missing", False),
        "surface_unknown": lambda m: m.get("surface_unknown", False),
        "surface_known": lambda m: not m.get("surface_unknown", False),
        "ranking_missing": lambda m: m.get("ranking_missing", False),
        "ranking_available": lambda m: not m.get("ranking_missing", False),
    }
    return {name: aggregate_units(row for row in snapshots
                                  if predicate(row.get("missingness") or {}))
            for name, predicate in groups.items()}


def control_snapshot_coverage(expected_keys, candidate_keys, *, tracking_overflow: bool = False) -> dict:
    expected, candidate = set(expected_keys), set(candidate_keys)
    covered = expected & candidate
    missing = expected - candidate
    return {
        "expected_active_control_snapshots": len(expected),
        "candidate_snapshots_at_same_stages_and_times": len(covered),
        "missing_candidate_snapshots": len(missing),
        "coverage": len(covered) / len(expected) if expected else None,
        "tracking_overflow": bool(tracking_overflow),
    }


def has_complete_control_snapshot_coverage(report: dict) -> bool:
    return (report.get("expected_active_control_snapshots", 0) > 0
            and report.get("missing_candidate_snapshots", 0) == 0
            and not report.get("tracking_overflow", False))
