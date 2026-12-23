#!/usr/bin/env python3
"""Audit and repair convenience result fields attached to the wrong Fonbet event.

Default mode is read-only. Exact source event ID and ordered participant names
are required to restore a result from immutable observation history. Invalid
current fields are quarantined with their full previous value preserved.
"""
from __future__ import annotations

import argparse
import json
import re
from datetime import datetime, timezone

from db.connection import SessionLocal
from db.models.events import Event


def _time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _name(value):
    return " ".join(re.findall(r"\w+", str(value or "").casefold()))


def _same_person(left, right):
    def key(value):
        parts = _name(value).split()
        if len(parts) != 2:
            return None
        return (parts[0], parts[-1][0]) if len(parts[-1]) <= 2 else (parts[-1], parts[0][0])
    if _name(left) == _name(right):
        return True
    return key(left) is not None and key(left) == key(right)


def _is_exact(event, result):
    if not isinstance(result, dict) or str(result.get("source_event_id") or "") != str(event.source_event_id or ""):
        return False
    direct = (_same_person(result.get("participant_a"), event.participant_a_name)
              and _same_person(result.get("participant_b"), event.participant_b_name))
    swapped = (_same_person(result.get("participant_a"), event.participant_b_name)
               and _same_person(result.get("participant_b"), event.participant_a_name))
    return direct or not swapped


def _latest_exact_observation(event, meta):
    matches = []
    for row in meta.get("fonbet_official_result_observations") or []:
        if not isinstance(row, dict):
            continue
        result = row.get("result")
        if not _is_exact(event, result):
            continue
        available_at = _time(row.get("available_at") or result.get("available_at"))
        if available_at:
            matches.append((available_at, result))
    if not matches:
        return None, "no_exact_source_observation"
    latest_at = max(item[0] for item in matches)
    latest = [row for at, row in matches if at == latest_at]
    semantic = {(r.get("winner"), r.get("status"), r.get("final_score") or r.get("score")) for r in latest}
    if len(semantic) != 1:
        return None, "conflicting_latest_exact_observations"
    selected = dict(latest[0])
    selected["available_at"] = latest_at.isoformat()
    return selected, "matched_exact_source_id_and_ordered_participants"


def audit(apply=False):
    report = {"mode": "apply" if apply else "dry_run", "scanned": 0,
              "actions": [], "replaced": 0, "quarantined": 0, "unchanged": 0}
    with SessionLocal() as session:
        rows = (session.query(Event).filter(
            Event.source == "fonbet", Event.sport_code == "tennis"
        ).order_by(Event.id).all())
        for event in rows:
            report["scanned"] += 1
            meta = dict(event.metadata_json or {})
            current = meta.get("fonbet_official_result")
            if not isinstance(current, dict):
                continue
            if _is_exact(event, current):
                report["unchanged"] += 1
                continue
            replacement, reason = _latest_exact_observation(event, meta)
            action = "replace" if replacement else "quarantine"
            item = {
                "event_id": str(event.id), "source_event_id": str(event.source_event_id),
                "participants": [event.participant_a_name, event.participant_b_name],
                "action": action, "reason": reason,
                "previous_result": current,
                "replacement": replacement,
            }
            report["actions"].append(item)
            report["replaced" if replacement else "quarantined"] += 1
            if apply:
                history = list(meta.get("fonbet_official_result_identity_audit") or [])
                history.append({"audited_at": datetime.now(timezone.utc).isoformat(),
                                "action": action, "reason": reason,
                                "previous_result": current,
                                "replacement": replacement})
                meta["fonbet_official_result_identity_audit"] = history
                if replacement:
                    meta["fonbet_official_result"] = replacement
                else:
                    meta.pop("fonbet_official_result", None)
                event.metadata_json = meta
        if apply:
            session.commit()
    report["changed"] = len(report["actions"]) if apply else 0
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(audit(parser.parse_args().apply), ensure_ascii=False, indent=2, default=str))
