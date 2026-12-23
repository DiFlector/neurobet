#!/usr/bin/env python3
"""Read-only live journal baseline for the currently active tennis checkpoint."""
from __future__ import annotations

import json
import math
import random
from collections import defaultdict
from datetime import datetime, timezone

from sqlalchemy import text
from db.connection import SessionLocal


def _expected_calibration_error(probabilities, labels):
    total = len(probabilities)
    if not total:
        return 0.0
    error = 0.0
    for lower in (i / 10 for i in range(5, 10)):
        rows = [(p, y) for p, y in zip(probabilities, labels) if lower <= p < lower + 0.1]
        if rows:
            error += len(rows) / total * abs(
                sum(p for p, _ in rows) / len(rows) - sum(y for _, y in rows) / len(rows)
            )
    return error


def _stage(detail, market):
    detail = detail if isinstance(detail, dict) else {}
    vector = (detail.get("decision_provenance") or {}).get("feature_vector") or {}
    if str(market).startswith("set_winner:"):
        try:
            set_index = int(str(market).split(":", 1)[1])
        except ValueError:
            set_index = 0
    else:
        set_index = 0
    if not set_index:
        try:
            set_index = int(float(vector.get("current_set")))
        except (TypeError, ValueError):
            pass
    if not set_index and ("sets_a" in vector or "sets_b" in vector):
        try:
            set_index = int(float(vector.get("sets_a", 0)) + float(vector.get("sets_b", 0)) + 1)
        except (TypeError, ValueError):
            pass
    if set_index <= 0:
        return "stage_unknown"
    return "set1" if set_index <= 1 else "set2" if set_index == 2 else "set3plus"


def _metrics(rows):
    if not rows:
        return {"decisions": 0, "unique_matches": 0}
    labels = [int(row["outcome"] == row["result_winner"]) for row in rows]
    probabilities = [min(1 - 1e-12, max(1e-12, float(row["model_probability"]))) for row in rows]
    result = {
        "decisions": len(rows),
        "unique_matches": len({row["event_id"] for row in rows}),
        "correct": sum(labels),
        "accuracy": round(sum(labels) / len(rows), 6),
        "brier_selected_side": round(sum((p - y) ** 2 for p, y in zip(probabilities, labels)) / len(rows), 6),
        "log_loss_selected_side": round(-sum(y * math.log(p) + (1-y) * math.log(1-p)
                                               for p, y in zip(probabilities, labels)) / len(rows), 6),
        "expected_calibration_error_0.1_bins": round(_expected_calibration_error(probabilities, labels), 6),
        "calibration_bins": [
            {"predicted_probability_range": f"{lower:.1f}-{lower+0.1:.1f}",
             "decisions": sum(lower <= p < lower + 0.1 for p in probabilities),
             "mean_probability": round(sum(p for p in probabilities if lower <= p < lower + 0.1) /
                                        max(1, sum(lower <= p < lower + 0.1 for p in probabilities)), 6),
             "observed_win_rate": round(sum(y for p, y in zip(probabilities, labels)
                                            if lower <= p < lower + 0.1) /
                                         max(1, sum(lower <= p < lower + 0.1 for p in probabilities)), 6)}
            for lower in (i / 10 for i in range(5, 10))
            if any(lower <= p < lower + 0.1 for p in probabilities)
        ],
    }
    result["whole_match_bootstrap_ci_95"] = _whole_match_bootstrap_ci(rows)
    return result


def _whole_match_bootstrap_ci(rows, *, repetitions=2000, seed=20261101):
    """Cluster-bootstrap committed-side metrics by whole event/match."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[str(row["event_id"])].append(row)
    event_ids = sorted(grouped)
    if not event_ids:
        return {"method": "whole_match_cluster_bootstrap", "matches": 0, "repetitions": 0}

    rng = random.Random(seed)
    samples = {"accuracy": [], "brier_selected_side": [], "log_loss_selected_side": [],
               "expected_calibration_error_0.1_bins": []}
    for _ in range(repetitions):
        selected_events = [rng.choice(event_ids) for _ in event_ids]
        sample_rows = [row for event_id in selected_events for row in grouped[event_id]]
        labels = [int(row["outcome"] == row["result_winner"]) for row in sample_rows]
        probabilities = [min(1 - 1e-12, max(1e-12, float(row["model_probability"])))
                         for row in sample_rows]
        n = len(sample_rows)
        samples["accuracy"].append(sum(labels) / n)
        samples["brier_selected_side"].append(
            sum((p - y) ** 2 for p, y in zip(probabilities, labels)) / n
        )
        samples["log_loss_selected_side"].append(
            -sum(y * math.log(p) + (1-y) * math.log(1-p)
                 for p, y in zip(probabilities, labels)) / n
        )
        samples["expected_calibration_error_0.1_bins"].append(
            _expected_calibration_error(probabilities, labels)
        )

    def quantile(values, probability):
        ordered = sorted(values)
        position = (len(ordered) - 1) * probability
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return ordered[lower]
        return ordered[lower] * (upper - position) + ordered[upper] * (position - lower)

    return {
        "method": "whole_match_cluster_bootstrap",
        "matches": len(event_ids),
        "repetitions": repetitions,
        "seed": seed,
        "intervals": {
            metric: [round(quantile(values, 0.025), 6), round(quantile(values, 0.975), 6)]
            for metric, values in samples.items()
        },
    }


def audit():
    with SessionLocal() as session:
        active = session.execute(text("""
            SELECT sport_code, model_name, version_tag
            FROM model_versions
            WHERE sport_code = 'tennis' AND status = 'ACTIVE'
            ORDER BY created_at DESC LIMIT 1
        """)).mappings().first()
        if not active:
            return {"generated_at": datetime.now(timezone.utc).isoformat(), "error": "no_active_tennis_model"}
        rows = session.execute(text("""
            SELECT j.event_id::text AS event_id, j.market, j.outcome,
                   j.model_probability::float AS model_probability,
                   j.result_winner, j.model_name, j.model_version,
                   j.decided_at, j.detail
            FROM model_bet_journal j
            WHERE j.sport_code = 'tennis'
              AND j.model_name = :model_name AND j.model_version = :version_tag
              AND j.is_shadow = false AND j.result_status IN ('won','lost')
            ORDER BY j.decided_at, j.id
        """), {"model_name": active["model_name"], "version_tag": active["version_tag"]}).mappings().all()
    grouped = defaultdict(list)
    for row in rows:
        item = dict(row)
        item["stage"] = _stage(item.pop("detail"), item["market"])
        grouped[(item["market"], item["stage"])].append(item)
    by_market, by_market_stage = defaultdict(list), {}
    for (market, stage), values in sorted(grouped.items()):
        by_market[market].extend(values)
        by_market_stage.setdefault(market, {})[stage] = _metrics(values)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "active_model": dict(active),
        "scope": "settled live model journal; pending/void excluded; each model-market-event row counted once",
        "overall": _metrics(rows),
        "by_market": {key: _metrics(value) for key, value in sorted(by_market.items())},
        "by_market_and_game_stage": by_market_stage,
        "limitations": [
            "This is live committed-side accuracy, not an all-snapshot probability score.",
            "Brier and log loss are computed for the selected side only.",
            "Historical feature vectors are not available for pre-provenance rows; those stages are reported as unknown unless the set market names its set.",
            "Bootstrap intervals are descriptive and wide at this sample size; they do not establish model quality or release eligibility.",
        ],
    }


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2, sort_keys=True))
