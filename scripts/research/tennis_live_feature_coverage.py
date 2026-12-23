#!/usr/bin/env python3
"""Read-only as-of coverage audit for currently tracked live tennis events."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

from db.connection import SessionLocal
from db.models.events import Event, EventStateSnapshot
from app.independent_singles_features import build_live_features


def audit():
    now = datetime.now(timezone.utc)
    report = {"generated_at": now.isoformat(), "scope": "currently_live_fonbet_singles",
              "events_seen": 0, "events_scored_for_coverage": 0,
              "unavailable_reasons": {}, "coverage": {}, "source_counts": {},
              "events": []}
    coverage = Counter()
    source_counts = Counter()
    reasons = Counter()
    with SessionLocal() as session:
        events = (session.query(Event).filter(Event.sport_code == "tennis", Event.status == "live",
                    Event.source == "fonbet").order_by(Event.last_seen_at.desc()).all())
        report["events_seen"] = len(events)
        for event in events:
            snapshots = (session.query(EventStateSnapshot).filter(
                EventStateSnapshot.event_id == event.id,
                EventStateSnapshot.observed_at <= now,
            ).order_by(EventStateSnapshot.observed_at.asc()).all())
            row = {"event_id": str(event.id), "source_event_id": str(event.source_event_id),
                   "participant_a_id": str(event.participant_a_id) if event.participant_a_id else None,
                   "participant_b_id": str(event.participant_b_id) if event.participant_b_id else None,
                   "latest_state_at": snapshots[-1].observed_at.isoformat() if snapshots else None}
            try:
                values, observed_at, sources = build_live_features(session, event, snapshots, now)
                row.update({"available": True, "decision_cutoff": observed_at.isoformat(),
                            "player_metrics_missing_a": bool(values["player_metrics_missing_a"]),
                            "player_metrics_missing_b": bool(values["player_metrics_missing_b"]),
                            "match_format_known": bool(values["match_format_known"]),
                            "server_known": not bool(values["server_unknown"]),
                            "serve_sample_weight_a": float(values["serve_sample_weight_a"]),
                            "serve_sample_weight_b": float(values["serve_sample_weight_b"]),
                            "match_count_a": int(values["match_count_a"]),
                            "match_count_b": int(values["match_count_b"]),
                            "source_observations": sources})
                report["events_scored_for_coverage"] += 1
                for key in ("player_metrics_missing_a", "player_metrics_missing_b", "match_format_known", "server_known"):
                    coverage[key] += int(row[key])
                coverage["serve_observed_a"] += int(row["serve_sample_weight_a"] > 0)
                coverage["serve_observed_b"] += int(row["serve_sample_weight_b"] > 0)
                coverage["positive_history_matches_a"] += int(row["match_count_a"] > 0)
                coverage["positive_history_matches_b"] += int(row["match_count_b"] > 0)
                source_counts.update(source["kind"] for source in sources)
            except Exception as exc:
                reason = str(exc).split(":", 1)[0][:120]
                row.update({"available": False, "unavailable_reason": reason})
                reasons[reason] += 1
            report["events"].append(row)
    denominator = report["events_scored_for_coverage"]
    report["coverage"] = {key: {"count": value, "denominator": denominator,
                                 "share": round(value / denominator, 6) if denominator else None}
                          for key, value in sorted(coverage.items())}
    report["unavailable_reasons"] = dict(sorted(reasons.items()))
    report["source_counts"] = dict(sorted(source_counts.items()))
    return report


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2, sort_keys=True))
