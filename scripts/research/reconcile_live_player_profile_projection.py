#!/usr/bin/env python3
"""Align existing live-player profile status with non-running durable refresh jobs.

Read-only by default. ``--apply`` updates only the existing profile sync status
and error for fresh live participants whose refresh job is blocked/backed off,
has no valid lease, and currently leaves the profile misleadingly marked running.
No player identity, profile metrics, job retry, or source state is changed.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_

from db.connection import SessionLocal
from db.models import Event, TennisPlayerProfile, TennisPlayerRefreshJob
from app.main import _player_refresh_profile_projection


def audit(*, apply: bool = False, live_age_seconds: int = 90) -> dict:
    now = datetime.now(timezone.utc)
    report = {
        "generated_at": now.isoformat(),
        "mode": "apply" if apply else "dry_run",
        "scope": "single live tennis participants last seen within the configured freshness window",
        "live_age_seconds": live_age_seconds,
        "changes": [],
    }
    with SessionLocal() as session:
        live_events = session.query(Event).filter(
            Event.sport_code == "tennis",
            Event.is_live.is_(True),
            Event.last_seen_at >= now - timedelta(seconds=live_age_seconds),
            ~Event.participant_a_name.contains("/"),
            ~Event.participant_b_name.contains("/"),
        ).all()
        live_ids = {
            participant_id
            for event in live_events
            for participant_id in (event.participant_a_id, event.participant_b_id)
            if participant_id is not None
        }
        report["fresh_live_events"] = len(live_events)
        report["fresh_live_participants"] = len(live_ids)
        if not live_ids:
            report["summary"] = {"candidates": 0, "applied": 0}
            return report

        query = session.query(TennisPlayerRefreshJob).filter(
            TennisPlayerRefreshJob.participant_id.in_(live_ids),
            TennisPlayerRefreshJob.status.in_(("blocked", "retry", "failed")),
            TennisPlayerRefreshJob.last_error.in_(
                ("SEARCH_CANDIDATES_REJECTED_BY_NAME", "SEARCH_COMPLETED_NO_MATCH", "NO_ALTERNATIVE_PROFILE_DATA")
            ),
            or_(TennisPlayerRefreshJob.lease_until.is_(None), TennisPlayerRefreshJob.lease_until <= now),
        ).order_by(TennisPlayerRefreshJob.participant_id)
        if apply:
            query = query.with_for_update(skip_locked=True)
        jobs = query.all()
        for job in jobs:
            profile = session.query(TennisPlayerProfile).filter_by(
                participant_id=job.participant_id
            ).with_for_update().first() if apply else session.get(TennisPlayerProfile, job.participant_id)
            if profile is None or profile.sync_status != "running":
                continue
            next_status, next_error = _player_refresh_profile_projection(profile, job)
            if (next_status, next_error) == (profile.sync_status, profile.sync_error):
                continue
            item = {
                "participant_id": str(job.participant_id),
                "job_status": job.status,
                "job_error": job.last_error,
                "profile_history_matches": int(profile.history_match_count or 0),
                "before_status": profile.sync_status,
                "after_status": next_status,
            }
            report["changes"].append(item)
            if apply:
                profile.sync_status = next_status
                profile.sync_error = next_error
                profile.updated_at = now
        if apply:
            session.commit()
    report["summary"] = {
        "candidates": len(report["changes"]),
        "applied": len(report["changes"]) if apply else 0,
        "status_changes": {
            status: sum(change["after_status"] == status for change in report["changes"])
            for status in sorted({change["after_status"] for change in report["changes"]})
        },
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="commit the limited profile-status reconciliation")
    parser.add_argument("--live-age-seconds", type=int, default=90)
    args = parser.parse_args()
    print(json.dumps(audit(apply=args.apply, live_age_seconds=args.live_age_seconds), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
