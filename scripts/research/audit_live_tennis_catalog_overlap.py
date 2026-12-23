#!/usr/bin/env python3
"""Summarize identity-confirmed overlap for the latest live/upcoming tennis catalogs."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from db.connection import SessionLocal


def audit() -> dict:
    now = datetime.now(timezone.utc)
    attribute_cutoff = now - timedelta(hours=24)
    report = {
        "generated_at": now.isoformat(),
        "source": "live_tennis_api",
        "identity_policy": "confirmed canonical pair only; fuzzy name candidates are diagnostic",
        "catalogs": {},
        "materialized_event_attributes_last_24h": {},
    }
    with SessionLocal() as session:
        attributes = session.execute(text("""
            SELECT a.attribute_name,
                   count(*) AS observations,
                   count(DISTINCT a.event_id) AS unique_events,
                   count(*) FILTER (WHERE e.scheduled_start_at > a.available_at) AS observations_before_start,
                   count(DISTINCT a.event_id) FILTER (WHERE e.scheduled_start_at > a.available_at) AS events_before_start,
                   count(*) FILTER (WHERE a.identity_available_at IS NOT NULL
                                     AND a.identity_available_at <= a.available_at) AS identity_time_order_valid,
                   min(a.available_at) AS first_available_at,
                   max(a.available_at) AS last_available_at
            FROM tennis_event_attribute_observations a
            JOIN events e ON e.id=a.event_id
            WHERE a.source=:source AND a.available_at >= :since AND a.available_at <= :now
            GROUP BY a.attribute_name
            ORDER BY a.attribute_name
        """), {"source": "live_tennis_api", "since": attribute_cutoff, "now": now}).mappings().all()
        report["materialized_event_attributes_last_24h"] = {
            str(row["attribute_name"]): {
                "observations": int(row["observations"]),
                "unique_events": int(row["unique_events"]),
                "observations_before_scheduled_start": int(row["observations_before_start"]),
                "unique_events_before_scheduled_start": int(row["events_before_start"]),
                "identity_time_order_valid": int(row["identity_time_order_valid"]),
                "first_available_at": row["first_available_at"].isoformat() if row["first_available_at"] else None,
                "last_available_at": row["last_available_at"].isoformat() if row["last_available_at"] else None,
            }
            for row in attributes
        }
        for status in ("live", "upcoming"):
            state = session.execute(text("""
                SELECT state_json FROM external_tennis_source_state
                WHERE source=:source AND state_key=:state_key
            """), {"source": "live_tennis_api", "state_key": f"latest_{status}_catalog"}).scalar()
            if not isinstance(state, dict):
                report["catalogs"][status] = {"available": False}
                continue
            overlap = state.get("fonbet_overlap") if isinstance(state.get("fonbet_overlap"), dict) else {}
            unresolved = overlap.get("unresolved_matches") if isinstance(overlap.get("unresolved_matches"), list) else []
            score_bands = Counter()
            for item in unresolved:
                candidates = item.get("name_candidates") if isinstance(item, dict) else None
                best = max((float(candidate.get("minimum_side_score") or 0)
                            for candidate in candidates or [] if isinstance(candidate, dict)), default=0.0)
                score_bands["no_name_candidate" if best == 0 else "0.66_to_0.79" if best < .8
                            else "0.80_to_0.94" if best < .95 else "0.95_to_1.00"] += 1
            report["catalogs"][status] = {
                "available": True,
                "observed_at": state.get("observed_at"),
                "complete": bool(state.get("complete")),
                "catalog_valid": bool(state.get("catalog_valid")),
                "match_count": int(state.get("match_count") or 0),
                "content_sha256": state.get("content_sha256"),
                "raw_object_keys": state.get("raw_object_keys") or [],
                "confirmed_fonbet_pair_count": int(overlap.get("confirmed_pair_count") or 0),
                "unresolved_identity_count": int(overlap.get("unresolved_match_count") or 0),
                "ambiguous_identity_count": int(overlap.get("ambiguous_match_count") or 0),
                "unresolved_fuzzy_name_score_bands": dict(sorted(score_bands.items())),
                "fuzzy_candidates_used_as_identity": False,
            }
    return report


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2, sort_keys=True))
