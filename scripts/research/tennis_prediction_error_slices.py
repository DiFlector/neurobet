#!/usr/bin/env python3
"""Descriptive, whole-match error slices for an active tennis replay artifact.

The script never trains a model or updates application data. It uses the
recorded journal probability for each settled decision and PIT replay features
only as grouping variables; reconstructed legacy vectors remain diagnostic.
"""
from __future__ import annotations

import argparse
import json
import math
import random
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


def _metrics(rows):
    n = len(rows)
    return {
        "decisions": n,
        "accuracy": sum((probability >= 0.5) == bool(label)
                        for probability, label in rows) / n,
        "mean_predicted_probability": sum(probability for probability, _ in rows) / n,
        "observed_win_rate": sum(label for _, label in rows) / n,
        "brier": sum((probability - label) ** 2 for probability, label in rows) / n,
        "log_loss": sum(-math.log(probability if label else 1 - probability)
                        for probability, label in rows) / n,
    }


def _quantile(values, probability):
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower, upper = math.floor(position), math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] * (upper - position) + ordered[upper] * (position - lower)


def _summarize(events, *, repetitions, seed):
    event_ids = sorted(events)
    rows = [row for event_id in event_ids for row in events[event_id]]
    point = _metrics(rows)
    rng = random.Random(seed)
    samples = {key: [] for key in ("accuracy", "brier", "log_loss")}
    for _ in range(repetitions):
        selected = [rng.choice(event_ids) for _ in event_ids]
        sample_rows = [row for event_id in selected for row in events[event_id]]
        sample_metrics = _metrics(sample_rows)
        for key in samples:
            samples[key].append(sample_metrics[key])
    point["unique_matches"] = len(event_ids)
    point["whole_match_bootstrap_ci_95"] = {
        key: [round(_quantile(values, 0.025), 6), round(_quantile(values, 0.975), 6)]
        for key, values in samples.items()
    }
    return {
        key: round(value, 6) if isinstance(value, float) else value
        for key, value in point.items()
    }


def build_report(replay, *, source_path, baseline_path=None, repetitions=2000, seed=20261103):
    groups = defaultdict(lambda: defaultdict(list))
    settled = 0
    replay_rows = replay.get("decisions") or []
    for row in replay_rows:
        if row.get("result_status") not in {"won", "lost"}:
            continue
        side = row.get("side")
        probability = row.get("journal_probability")
        if side not in {"player_a", "player_b"} or not isinstance(probability, (int, float)):
            continue
        probability = float(probability)
        if not 0 < probability < 1:
            continue
        settled += 1
        vector = row.get("model_input_vector") or {}
        label = int(row["result_status"] == "won")
        event_id = str(row["event_id"])
        market = str(row.get("market") or "unknown")
        sets_a = int(vector.get("sets_a") or 0)
        sets_b = int(vector.get("sets_b") or 0)
        stage = sets_a + sets_b
        missing_a = bool(vector.get("player_metrics_missing_a"))
        missing_b = bool(vector.get("player_metrics_missing_b"))
        selected_missing = missing_a if side == "player_a" else missing_b
        opponent_side = "player_b" if side == "player_a" else "player_a"
        opponent_missing = missing_a if opponent_side == "player_a" else missing_b
        both_missing = missing_a and missing_b
        one_missing = missing_a != missing_b
        provenance = "original_vector" if row.get("original_provenance_available") else "reconstructed"

        dimensions = [
            ("market", market),
            ("format", "known" if vector.get("match_format_known") else "unknown"),
            ("history", "missing_at_least_one_side" if missing_a or missing_b else "both_sides_present"),
            ("history_state", "both_missing" if both_missing else "one_missing" if one_missing else "both_present"),
            ("selected_history", "missing" if selected_missing else "present"),
            ("opponent_history", "missing" if opponent_missing else "present"),
            ("tiebreak", "yes" if vector.get("is_tiebreak") else "no"),
            ("provenance", provenance),
        ]
        if market == "match_winner":
            dimensions.append(("match_stage", "after_first_set" if stage == 1 else "other_stage"))
            if stage == 1:
                first_set_winner = "player_a" if sets_a > sets_b else "player_b"
                relation = "selected_first_set_winner" if side == first_set_winner else "selected_other_side"
                dimensions.append(("after_first_set_relation", relation))
                dimensions.append(("after_first_set_provenance", f"{provenance}_{relation}"))
        if market == "set_winner:2":
            first_set_winner = "player_a" if sets_a > sets_b else "player_b"
            relation = "selected_first_set_winner" if side == first_set_winner else "selected_other_side"
            dimensions.extend([
                ("set2_relation", relation),
                ("set2_provenance", provenance),
            ])
        for dimension, category in dimensions:
            groups[(dimension, category)][event_id].append((probability, label))

    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "source": str(source_path),
        "analysis_script": "scripts/research/tennis_prediction_error_slices.py",
        "baseline_artifact": str(baseline_path) if baseline_path else None,
        "scope": "settled active-checkpoint journal decisions; journal probabilities, PIT replay features as descriptive groups",
        "settled_decisions": settled,
        "baseline_decisions": None,
        "replay_decisions": len(replay_rows),
        "bootstrap": {"method": "whole_match_cluster_bootstrap", "repetitions": repetitions, "seed": seed},
        "limitations": [
            "Groups overlap and small samples produce wide confidence intervals.",
            "For tiny groups with identical outcomes, the nonparametric bootstrap can yield a degenerate interval; such intervals are descriptive only.",
            "Legacy decisions without original provenance use reconstructed feature vectors.",
            "Feature groups are descriptive and do not establish causality or release eligibility.",
        ],
        "groups": {},
    }
    for index, ((dimension, category), events) in enumerate(sorted(groups.items())):
        report["groups"][f"{dimension}:{category}"] = _summarize(
            events, repetitions=repetitions, seed=seed + index
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--bootstrap-repetitions", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=20261103)
    args = parser.parse_args()
    replay = json.loads(args.replay.read_text(encoding="utf-8"))
    report = build_report(
        replay, source_path=args.replay, baseline_path=args.baseline,
        repetitions=args.bootstrap_repetitions, seed=args.seed,
    )
    if args.baseline:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        report["baseline_decisions"] = (baseline.get("overall") or {}).get("decisions")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "output": str(args.output),
        "settled_decisions": report["settled_decisions"],
        "replay_decisions": report["replay_decisions"],
        "groups": len(report["groups"]),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
