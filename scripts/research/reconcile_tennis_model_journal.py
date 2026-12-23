#!/usr/bin/env python3
"""Audit/correct settled tennis model-journal rows from immutable evidence.

Default is read-only. ``--apply`` records the previous value and evidence in
the row's detail before correcting status; it never touches bets or ledger.
Run inside neurobet_neural so it uses the deployed database configuration.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from sqlalchemy import desc, text

from app.journal import _official_result as _event_official_result
from app.journal import _set_score_winner, winners_from_score_text
from db.connection import SessionLocal
from db.models.events import Event
from db.models.predictions import ModelBetJournal


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _official_result(event):
    result = _event_official_result(event)
    if result is None:
        return None
    if result["winner"] != "" and result["winner"] not in {"player_a", "player_b"}:
        return None
    return {"match_winner": result["winner"], "sets": result["sets"],
            "available_at": result["available_at"].isoformat(),
            "source_event_id": result["source_event_id"],
            "final_score": result["final_score"]}


def _official_set_winners(score):
    """Parse ordinary sets and a deciding match tiebreak (10+ points by 2)."""
    import re

    raw = str(score or "")
    start, end = raw.find("("), raw.rfind(")")
    if start < 0 or end <= start:
        return {}
    winners = {}
    for index, pair in enumerate(re.finditer(r"(\d+)\s*[-:]\s*(\d+)", raw[start + 1:end]), start=1):
        left, right = int(pair.group(1)), int(pair.group(2))
        winner = _set_score_winner(left, right)
        if winner is None and max(left, right) >= 10 and abs(left - right) >= 2:
            winner = "player_a" if left > right else "player_b"
        if winner is None:
            break
        winners[str(index)] = winner
    return winners


def _snapshot_evidence(snapshot, market):
    detail = (snapshot.get("score_detail") if isinstance(snapshot, dict)
              else getattr(snapshot, "score_detail", None))
    detail = detail if isinstance(detail, dict) else {}
    stats = detail.get("stats") if isinstance(detail.get("stats"), dict) else {}
    lines = stats.get("set_lines")
    if not isinstance(lines, list):
        return None
    try:
        number = int(str(market).split(":", 1)[1])
    except (IndexError, ValueError):
        return None
    if number < 1 or number > len(lines):
        return {"winner": None, "open": True}
    line = lines[number - 1]
    if not isinstance(line, dict) or line.get("live"):
        return {"winner": None, "open": True}
    winner = _set_score_winner(line.get("games_a"), line.get("games_b"))
    if not winner:
        return {"winner": None, "open": True}
    return {"winner": winner, "open": False}


def audit(apply: bool = False):
    report = {"mode": "apply" if apply else "dry_run", "scanned": 0,
              "unchanged": 0, "corrections": [], "unresolved_count": 0,
              "unresolved_to_pending": 0, "already_pending_unresolved": 0,
              "pending_state_inconsistency_count": 0, "pending_state_cleaned": 0,
              "unresolved_samples": []}
    with SessionLocal() as session:
        session.execute(text("SET LOCAL statement_timeout = '30000ms'"))
        rows = (session.query(ModelBetJournal, Event)
                .join(Event, Event.id == ModelBetJournal.event_id)
                .filter(Event.sport_code == "tennis")
                .order_by(ModelBetJournal.decided_at, ModelBetJournal.id).all())
        snapshot_by_row = {}
        snapshot_rows = session.execute(text("""
            SELECT j.id AS journal_id, s.observed_at, s.score_detail, s.raw_hash
            FROM model_bet_journal AS j
            JOIN events AS e ON e.id = j.event_id
            LEFT JOIN LATERAL (
                SELECT observed_at, score_detail, raw_hash
                FROM event_state_snapshots
                WHERE event_id = j.event_id AND sport_code = 'tennis'
                  AND observed_at >= j.decided_at
                ORDER BY observed_at DESC, id DESC
                LIMIT 1
            ) AS s ON TRUE
            WHERE e.sport_code = 'tennis'
              AND j.market LIKE 'set_winner:%'
              AND e.metadata_json->'fonbet_official_result' IS NULL
        """)).mappings().all()
        snapshot_by_row = {row["journal_id"]: row for row in snapshot_rows}
        for row, event in rows:
            report["scanned"] += 1
            expected = None
            evidence = None
            official = _official_result(event)
            if official and row.decided_at and _parse_time(
                    official["available_at"]) < row.decided_at:
                official = None
            if official:
                if row.market == "match_winner":
                    expected = official["match_winner"]
                elif row.market.startswith("set_winner:"):
                    set_no = row.market.split(":", 1)[1]
                    expected = official["sets"].get(set_no)
                    if expected is None:
                        expected = ""
                evidence = {"kind": "official_fonbet_result",
                            "available_at": official["available_at"],
                            "source_event_id": official["source_event_id"],
                            "final_score": official["final_score"]}
            elif row.market.startswith("set_winner:"):
                snapshot = snapshot_by_row.get(row.id)
                if snapshot and snapshot["observed_at"]:
                    item = _snapshot_evidence({"score_detail": snapshot["score_detail"]}, row.market)
                    if item and not item["open"] and snapshot["raw_hash"]:
                        expected = item["winner"]
                        evidence = {"kind": "fonbet_closed_set_snapshot",
                                    "observed_at": snapshot["observed_at"].isoformat(),
                                    "raw_hash": snapshot["raw_hash"],
                                    "market": row.market}
            if expected is None:
                report["unresolved_count"] += 1
                unresolved_evidence = {"kind": "unresolved",
                                       "reason": "no_timestamped_authoritative_result"}
                if len(report["unresolved_samples"]) < 100:
                    report["unresolved_samples"].append({"journal_id": str(row.id), "event_id": str(event.id),
                    "market": row.market, "status": row.result_status,
                    "reason": "no_timestamped_authoritative_result"})
                if row.result_status == "pending":
                    report["already_pending_unresolved"] += 1
                    current_evidence = (row.detail or {}).get("settlement_evidence")
                    stale_pending_state = (
                        (current_evidence is not None and current_evidence != unresolved_evidence)
                        or row.result_winner is not None
                        or row.settled_at is not None
                    )
                    if stale_pending_state:
                        report["pending_state_inconsistency_count"] += 1
                        if apply:
                            _record_change(row, "pending", None, unresolved_evidence)
                            report["pending_state_cleaned"] += 1
                else:
                    report["unresolved_to_pending"] += 1
                if apply and row.result_status != "pending":
                    _record_change(row, "pending", None, unresolved_evidence)
                continue
            new_status = "void" if expected == "" else ("won" if row.outcome == expected else "lost")
            if row.result_status == new_status and (new_status == "void" or row.result_winner == expected):
                report["unchanged"] += 1
                continue
            item = {"journal_id": str(row.id), "event_id": str(event.id), "market": row.market,
                    "old_status": row.result_status, "old_winner": row.result_winner,
                    "new_status": new_status, "new_winner": expected, "evidence": evidence}
            report["corrections"].append(item)
            if apply:
                _record_change(row, new_status, expected, evidence)
        if apply:
            session.commit()
    report["changed"] = (len(report["corrections"])
                         + (report["unresolved_to_pending"] if apply else 0)
                         + report["pending_state_cleaned"])
    return report


def _record_change(row, status, winner, evidence):
    detail = dict(row.detail or {})
    history = list(detail.get("settlement_audit_history") or [])
    previous_evidence = detail.get("settlement_evidence")
    history.append({"changed_at": datetime.now(timezone.utc).isoformat(),
                    "previous_status": row.result_status,
                    "previous_winner": row.result_winner,
                    "previous_settled_at": row.settled_at.isoformat() if row.settled_at else None,
                    "previous_settlement_evidence": previous_evidence,
                    "new_status": status, "new_winner": winner, "evidence": evidence})
    detail["settlement_audit_history"] = history
    if status == "pending":
        detail["settlement_evidence"] = evidence
    row.detail = detail
    row.result_status = status
    row.result_winner = winner
    confirmed_at = _parse_time((evidence or {}).get("available_at") or
                               (evidence or {}).get("observed_at")) if isinstance(evidence, dict) else None
    row.settled_at = None if status == "pending" else confirmed_at


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="apply audited corrections; default only prints report")
    args = parser.parse_args()
    print(json.dumps(audit(args.apply), ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
