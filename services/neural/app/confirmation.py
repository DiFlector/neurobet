"""Shared two-snapshot confirmation used by live inference and historical replay."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Optional, Tuple


def input_fingerprint(
    feature_contract_version: Optional[str],
    features: Optional[Dict[str, Any]],
    side: Optional[str],
    probabilities: Optional[Dict[str, Any]],
) -> str:
    """Hash the forecast state while excluding poll timestamps and row IDs."""
    payload = {
        "feature_contract_version": feature_contract_version,
        "features": features or {},
        "side": side,
        "probabilities": probabilities or {},
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def next_watch_action(
    detail: Optional[Dict[str, Any]],
    snapshot_at: str,
    side: Optional[str],
    eligible: bool,
    reason: str,
    required: int = 2,
    fingerprint: Optional[str] = None,
) -> Tuple[str, Dict[str, Any]]:
    """Decide whether this snapshot is unchanged, a watch, or a commit.

    A side is committed only after `required` distinct snapshots name it and the
    current snapshot passes the stake gate. The default of two snapshots is the
    live rule.
    """
    previous = dict(detail or {})
    stored_fingerprint = previous.get("input_fingerprint")
    if not stored_fingerprint and fingerprint:
        # Migrate watches written before the hash was persisted by deriving it
        # from their already stored provenance when possible.
        provenance = previous.get("decision_provenance")
        outcomes = previous.get("outcomes")
        if isinstance(provenance, dict) and isinstance(provenance.get("feature_vector"), dict):
            probabilities = {
                str(item.get("outcome")): item.get("probability")
                for item in outcomes or []
                if isinstance(item, dict) and item.get("outcome") is not None
            }
            stored_fingerprint = input_fingerprint(
                provenance.get("feature_contract_version"),
                provenance["feature_vector"],
                previous.get("side"),
                probabilities,
            )
    if previous.get("snapshot_at") == snapshot_at:
        same_reason = previous.get("decision_reason") == reason
        same_gate = bool(previous.get("decision_eligible", True)) == bool(eligible)
        if same_reason and same_gate and (not fingerprint or stored_fingerprint == fingerprint):
            return "unchanged", previous
        previous["decision_eligible"] = bool(eligible)
        previous["decision_reason"] = reason
        previous["side"] = side
        if fingerprint:
            previous["input_fingerprint"] = fingerprint
        return "refresh", previous

    if fingerprint and stored_fingerprint == fingerprint:
        # Re-polling the same model input can refresh quote/gate metadata, but
        # cannot count as an independent confirmation.
        previous.update({
            "snapshot_at": snapshot_at,
            "side": side,
            "decision_eligible": bool(eligible),
            "decision_reason": reason,
            "input_fingerprint": fingerprint,
        })
        return "refresh", previous

    prior_side = previous.get("side")
    prior_count = int(previous.get("agree_count") or (1 if prior_side else 0))
    if side and prior_side and side == prior_side:
        count = prior_count + 1
    else:
        count = 1 if side else 0
    updated = {
        "watch": True,
        "snapshot_at": snapshot_at,
        "side": side,
        "decision_eligible": bool(eligible),
        "decision_reason": reason,
        "agree_count": count,
    }
    if fingerprint:
        updated["input_fingerprint"] = fingerprint
    if side and prior_side and side == prior_side and eligible and count >= int(required):
        return "commit", updated
    return "watch", updated
