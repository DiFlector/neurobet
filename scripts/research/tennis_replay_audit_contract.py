"""Classification helpers for exact and reconstructed tennis decision replays."""
from __future__ import annotations

import math
from datetime import datetime, timezone


def stored_input_vector(provenance, feature_names):
    """Return an original, complete model vector; reject partial or invalid data."""
    raw = provenance.get("model_input_vector") if isinstance(provenance, dict) else None
    if not isinstance(raw, dict) or any(name not in raw for name in feature_names):
        return None
    vector = {}
    for name in feature_names:
        value = raw[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
        vector[name] = float(value)
    return vector


def replay_assessment(*, replay_probability, predicted_side, recorded_probability,
                      recorded_side, stored_vector_available, stored_checkpoint_sha,
                      current_checkpoint_sha):
    """Distinguish exact historical replay from a reconstruction using current state."""
    decision_matches = (float(replay_probability) == float(recorded_probability)
                        and predicted_side == recorded_side)
    exact_inputs = (stored_vector_available is True
                    and stored_checkpoint_sha == current_checkpoint_sha)
    if exact_inputs:
        status = "exact_replay_match" if decision_matches else "exact_replay_mismatch"
    else:
        status = ("reconstructed_current_checkpoint_match" if decision_matches
                  else "reconstructed_current_checkpoint_mismatch")
    return {"replay_status": status, "replay_matches_recorded_decision": decision_matches,
            "exact_checkpoint_and_input": exact_inputs}


def source_time_audit(source_observations, cutoff):
    """Recursively verify retained source availability timestamps against a decision cutoff."""
    if isinstance(cutoff, str):
        cutoff = datetime.fromisoformat(cutoff.replace("Z", "+00:00"))
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("source_time_cutoff_requires_timezone")
    cutoff = cutoff.astimezone(timezone.utc)
    checked = 0
    issues = []

    def visit(records, path):
        nonlocal checked
        if not isinstance(records, list):
            return
        for index, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            record_path = f"{path}[{index}]"
            for key, raw in record.items():
                if raw is None or not (key == "available_at" or key.endswith("_available_at")):
                    continue
                checked += 1
                try:
                    value = datetime.fromisoformat(raw.replace("Z", "+00:00")) if isinstance(raw, str) else raw
                    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                        raise ValueError("timestamp_not_timezone_aware")
                    value = value.astimezone(timezone.utc)
                except (TypeError, ValueError, AttributeError):
                    issues.append({"path": f"{record_path}.{key}", "value": str(raw),
                                   "reason": "unparseable_or_timezone_naive_timestamp"})
                    continue
                if value > cutoff:
                    issues.append({"path": f"{record_path}.{key}", "value": value.isoformat(),
                                   "reason": "source_available_after_cutoff"})
            visit(record.get("source_observations"), f"{record_path}.source_observations")

    visit(source_observations, "source_observations")
    return {"all_causal": not issues, "checked_timestamps": checked, "issues": issues}
