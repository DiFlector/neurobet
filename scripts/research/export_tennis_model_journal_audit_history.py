#!/usr/bin/env python3
"""Export read-only tennis journal audit history and final ledger counters."""
from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import text
from db.connection import SessionLocal


def export():
    with SessionLocal() as session:
        rows = session.execute(text("""
            SELECT j.id::text AS journal_id, j.event_id::text AS event_id, j.market,
                   j.model_name, j.model_version, j.result_status, j.result_winner,
                   j.detail->'settlement_audit_history' AS audit_history
            FROM model_bet_journal j
            WHERE j.sport_code = 'tennis'
              AND jsonb_typeof(j.detail->'settlement_audit_history') = 'array'
            ORDER BY j.decided_at, j.id
        """)).mappings().all()
        status_counts = dict(session.execute(text("""
            SELECT result_status, count(*) FROM model_bet_journal
            WHERE sport_code = 'tennis' GROUP BY result_status ORDER BY result_status
        """)).all())
        finance = {name: session.execute(text(f"SELECT count(*) FROM {name}")).scalar()
                   for name in ("bets", "ledger_entries")}
        total = session.execute(text("SELECT count(*) FROM model_bet_journal WHERE sport_code='tennis'")).scalar()
    transitions, evidence_counts, changes = Counter(), Counter(), []
    for row in rows:
        history = row["audit_history"] or []
        for item in history:
            transitions[f"{item.get('previous_status')}->{item.get('new_status')}"] += 1
            evidence_counts[(item.get("evidence") or {}).get("kind", "unknown")] += 1
            changes.append({"journal_id": row["journal_id"], "event_id": row["event_id"],
                "market": row["market"], "model_name": row["model_name"],
                "model_version": row["model_version"], "previous_status": item.get("previous_status"),
                "previous_winner": item.get("previous_winner"), "previous_settled_at": item.get("previous_settled_at"),
                "new_status": item.get("new_status"), "new_winner": item.get("new_winner"),
                "changed_at": item.get("changed_at"), "evidence": item.get("evidence")})
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "journal_rows": total,
        "rows_with_audit_history": len(rows), "status_counts": status_counts,
        "bets_count": finance["bets"], "ledger_entries_count": finance["ledger_entries"],
        "audit_transition_counts": dict(sorted(transitions.items())),
        "audit_evidence_counts": dict(sorted(evidence_counts.items())), "changes": changes}


if __name__ == "__main__":
    print(json.dumps(export(), ensure_ascii=False, indent=2, sort_keys=True, default=str))
