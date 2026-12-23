#!/usr/bin/env python3
"""Read-only PIT readiness for identity-confirmed upcoming tennis matches."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.independent_singles_features import build_live_features
from app.player_metrics import load_player_metric
from app.tennis_forecast import ODDS_FREE_FEATURE_NAMES
from contracts.tennis_pit import resolve_event_attribute_observations
from db.connection import SessionLocal
from db.models.events import Event, EventStateSnapshot
from db.models.external_tennis import TennisEventAttributeObservation


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def audit():
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "scope": "latest identity-confirmed Live Tennis API upcoming catalog",
        "read_only": True,
        "identity_policy": "only pairs already confirmed by the source resolver; no fuzzy matching",
        "events": [],
    }
    with SessionLocal() as session:
        state = session.execute(text("""
            SELECT state_json FROM external_tennis_source_state
            WHERE source='live_tennis_api' AND state_key='latest_upcoming_catalog'
        """)).scalar()
        if not isinstance(state, dict):
            report["error"] = "upcoming_catalog_missing"
            return report
        report["catalog_observed_at"] = state.get("observed_at")
        report["catalog_complete"] = bool(state.get("complete"))
        report["catalog_match_count"] = int(state.get("match_count") or 0)
        report["catalog_content_sha256"] = state.get("content_sha256")
        pairs = ((state.get("fonbet_overlap") or {}).get("confirmed_pairs") or [])
        report["confirmed_pair_count"] = len(pairs)
        summary = Counter()
        for pair in pairs:
            event_id = pair.get("fonbet_event_id") if isinstance(pair, dict) else None
            event = session.get(Event, event_id) if event_id else None
            if event is None:
                continue
            cutoff = event.scheduled_start_at
            if cutoff is None:
                continue
            observations = session.query(TennisEventAttributeObservation).filter(
                TennisEventAttributeObservation.event_id == event.id,
                TennisEventAttributeObservation.available_at <= cutoff,
            ).order_by(TennisEventAttributeObservation.available_at,
                       TennisEventAttributeObservation.id).all()
            selected = resolve_event_attribute_observations(observations, cutoff)
            attrs = {}
            for name, row in selected.items():
                identity_at = row.identity_available_at
                effective_at = max(row.available_at, identity_at) if identity_at else row.available_at
                attrs[name] = {
                    "value": (row.value_json or {}).get("value"),
                    "source": row.source,
                    "source_record_id": row.source_record_id,
                    "available_at": _iso(row.available_at),
                    "identity_available_at": _iso(identity_at),
                    "effective_available_at": _iso(effective_at),
                    "source_content_hash": row.source_content_hash,
                    "raw_object_key": row.raw_object_key,
                }
            participants = []
            for side, participant_id, name in (
                ("a", event.participant_a_id, event.participant_a_name),
                ("b", event.participant_b_id, event.participant_b_name),
            ):
                metric = load_player_metric(session, participant_id, cutoff) if participant_id else None
                v2 = (metric or {}).get("metrics") or {}
                overall = v2.get("overall") or {}
                recent = v2.get("recent") or {}
                serve = v2.get("serve") or {}
                active_available = (metric or {}).get("available_at")
                active_available_dt = None
                if isinstance(active_available, str):
                    active_available_dt = datetime.fromisoformat(active_available.replace("Z", "+00:00"))
                elif isinstance(active_available, datetime):
                    active_available_dt = active_available
                if active_available_dt is not None and active_available_dt.tzinfo is None:
                    active_available_dt = active_available_dt.replace(tzinfo=timezone.utc)
                missingness_reasons = []
                if metric is None:
                    missingness_reasons.append("no_eligible_profile_or_confirmed_identity")
                elif not v2 and active_available_dt is not None and cutoff - active_available_dt > timedelta(days=7):
                    missingness_reasons.append("active_v2_snapshot_stale")
                elif int(overall.get("matches") or 0) == 0:
                    missingness_reasons.append("no_observed_active_v2_history")
                if metric is not None and float(serve.get("points") or 0) <= 0:
                    missingness_reasons.append("serve_volume_unobserved")
                participants.append({
                    "side": side,
                    "participant_id": str(participant_id) if participant_id else None,
                    "name": name,
                    "confirmed_flashscore_id": (metric or {}).get("source_player_id"),
                    "identity_available_at": (metric or {}).get("identity_available_at"),
                    "active_v2_snapshot_id": (metric or {}).get("metric_snapshot_id"),
                    "active_v2_available_at": (metric or {}).get("available_at"),
                    "source_watermark": (metric or {}).get("source_watermark"),
                    "history_matches": int(overall.get("matches") or 0),
                    "recent_90d_matches": int((recent.get("days_90") or {}).get("matches") or 0),
                    "serve_points": float(serve.get("points") or 0),
                    "history_present": bool(metric and int(overall.get("matches") or 0) > 0),
                    "serve_observed": bool(float(serve.get("points") or 0) > 0),
                    "canonical_snapshot_id": (metric or {}).get("canonical_metric_snapshot_id"),
                    "canonical_available_at": (metric or {}).get("canonical_metrics_available_at"),
                    "ranking": (metric or {}).get("ranking"),
                    "missingness_reasons": missingness_reasons,
                })
            item = {
                "fonbet_event_id": str(event.id),
                "fonbet_source_event_id": str(event.source_event_id),
                "live_tennis_api_match_id": str(pair.get("source_match_id")),
                "scheduled_start_at": _iso(cutoff),
                "fonbet_participant_ids": [str(event.participant_a_id), str(event.participant_b_id)],
                "confirmed_source_player_names": pair.get("source_player_names"),
                "fonbet_status_at_audit": event.status,
                "event_attributes": attrs,
                "participants": participants,
            }
            if str(event.status or "").lower() == "live":
                snapshot = session.query(EventStateSnapshot).filter(
                    EventStateSnapshot.event_id == event.id,
                    EventStateSnapshot.observed_at <= datetime.now(timezone.utc),
                ).order_by(EventStateSnapshot.observed_at.desc(), EventStateSnapshot.id.desc()).first()
                if snapshot is None:
                    item["live_feature_build"] = {"available": False, "reason": "no_observed_live_state"}
                else:
                    try:
                        values, observed_at, sources = build_live_features(
                            session, event, [snapshot], datetime.now(timezone.utc)
                        )
                        item["live_feature_build"] = {
                            "available": True,
                            "decision_cutoff": _iso(observed_at),
                            "feature_contract": "tennis_odds_free_v2",
                            "feature_vector": {name: float(values[name]) for name in ODDS_FREE_FEATURE_NAMES},
                            "source_observations": sources,
                        }
                    except Exception as exc:
                        item["live_feature_build"] = {
                            "available": False,
                            "reason": str(exc).split(":", 1)[0][:120],
                        }
            report["events"].append(item)
            summary["events"] += 1
            summary["format_known"] += int("best_of" in attrs)
            summary["surface_known"] += int("surface" in attrs)
            summary["players_with_active_v2_history"] += sum(int(p["history_present"]) for p in participants)
            summary["players_with_observed_serve"] += sum(int(p["serve_observed"]) for p in participants)
            summary["players_with_confirmed_flashscore_identity"] += sum(
                int(bool(p["confirmed_flashscore_id"])) for p in participants
            )
    report["summary"] = dict(summary)
    report["summary"]["participant_denominator"] = report["summary"].get("events", 0) * 2
    return report


if __name__ == "__main__":
    print(json.dumps(audit(), ensure_ascii=False, indent=2, sort_keys=True))
