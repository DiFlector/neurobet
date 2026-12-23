"""Statistical journal of model sides. Shadows and zero-stake decisions are kept here."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.exc import IntegrityError


def explain_commit(
    *,
    model_name: str,
    version: str,
    is_shadow: bool,
    market: str,
    outcome: str,
    probability: float,
    odds: float,
    edge: float,
) -> str:
    """Short reason stored with the decision. Money is mentioned only to mark that none was staked."""
    role = "Тень" if is_shadow else "Боевая модель"
    if market == "match_winner":
        market_label = "матч"
    elif str(market).startswith("set_winner:"):
        market_label = f"сет {str(market).split(':', 1)[1]}"
    else:
        market_label = str(market)
    money = (
        "Денег нет: тень на баланс не ставит."
        if is_shadow
        else "Ставка на баланс появляется только если bet-manager пропустит решение."
    )
    return (
        f"{role} {model_name} {version} выбрала {outcome} на рынке «{market_label}». "
        f"Вероятность {float(probability):.3f}, коэффициент {float(odds):.2f}, перевес {float(edge):.3f}. "
        f"Та же сторона подтвердилась следующим срезом. {money}"
    )


def record_model_bet(
    session,
    *,
    event_id,
    sport_code: str,
    model_name: str,
    model_version: str,
    is_shadow: bool,
    market: str,
    outcome: str,
    probability: float,
    bookmaker_odds: float,
    fair_odds: float,
    edge: float,
    expected_value: float,
    confidence: float,
    decided_at: Optional[datetime] = None,
    detail: Optional[dict] = None,
) -> bool:
    """Insert one committed side. A repeated decision for the same line and market is ignored."""
    from db.models.predictions import ModelBetJournal

    existing = (
        session.query(ModelBetJournal.id)
        .filter(
            ModelBetJournal.event_id == event_id,
            ModelBetJournal.model_name == model_name,
            ModelBetJournal.model_version == model_version,
            ModelBetJournal.is_shadow.is_(is_shadow),
            ModelBetJournal.market == market,
        )
        .first()
    )
    if existing:
        return False
    row = ModelBetJournal(
        event_id=event_id,
        sport_code=sport_code,
        model_name=model_name,
        model_version=model_version,
        is_shadow=is_shadow,
        market=market,
        outcome=outcome,
        model_probability=probability,
        bookmaker_odds=bookmaker_odds,
        fair_odds=fair_odds,
        edge=edge,
        expected_value=expected_value,
        confidence=confidence,
        stake_amount=0,
        reason=explain_commit(
            model_name=model_name,
            version=model_version,
            is_shadow=is_shadow,
            market=market,
            outcome=outcome,
            probability=probability,
            odds=bookmaker_odds,
            edge=edge,
        ),
        detail=detail or {},
        decided_at=decided_at or datetime.now(timezone.utc),
        result_status="pending",
    )
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        return False
    return True


def _set_score_winner(games_a, games_b) -> Optional[str]:
    try:
        left = int(games_a)
        right = int(games_b)
    except (TypeError, ValueError):
        return None
    if left == right:
        return None
    high, low = max(left, right), min(left, right)
    if high < 6 or high > 7 or (high == 6 and high - low < 2) or (high == 7 and low < 5):
        return None
    return "player_a" if left > right else "player_b"


def winners_from_score_text(text: Any) -> dict:
    """Set winners parsed from a final score like ``0:2 (3-6 4-6)``."""
    import re

    raw = str(text or "")
    start, end = raw.find("("), raw.rfind(")")
    if start < 0 or end <= start:
        return {}
    winners = {}
    for index, pair in enumerate(re.finditer(r"(\d+)\s*[-:]\s*(\d+)", raw[start + 1:end]), start=1):
        winner = _set_score_winner(pair.group(1), pair.group(2))
        if winner is None:
            break
        winners[str(index)] = winner
    return winners


def _official_set_winners(text: Any) -> dict:
    """Parse official set scores, including deciding match tiebreak scores."""
    import re

    raw = str(text or "")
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


def _score_text(event) -> str:
    score = event.current_score or {}
    if isinstance(score, dict):
        return str(score.get("final_score") or score.get("score") or "")
    return str(score or "")


def _match_is_finished(event) -> bool:
    status = str(getattr(event, "status", "") or "").lower()
    score = event.current_score or {}
    score_status = str(score.get("status") or "").upper() if isinstance(score, dict) else ""
    return status in ("finished", "completed", "ended", "cancelled") or score_status in (
        "FINISHED",
        "COMPLETED",
        "CANCELLED",
        "VOID",
        "RETIRED",
    ) or getattr(event, "finished_at", None) is not None


def _parse_available_at(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _official_result(event, as_of: Optional[datetime] = None):
    """Return a result only when it has Fonbet identity and an availability time."""
    meta = dict(event.metadata_json or {})
    source_event_id = str(event.source_event_id or "")
    if event.source != "fonbet" or not source_event_id.isdigit():
        return None
    cutoff = _parse_available_at(as_of) if as_of else datetime.now(timezone.utc)

    # The results feed can contain multiple matches for the same players. Name
    # matching once attached an unrelated result (and reversed A/B sides) to a
    # live event, so journal settlement only accepts observations carrying this
    # exact Fonbet event ID. The convenience "current" metadata field is not
    # authoritative when its identity differs from the event.
    candidates = []
    for row in meta.get("fonbet_official_result_observations") or []:
        if not isinstance(row, dict):
            continue
        result = row.get("result")
        if isinstance(result, dict) and str(result.get("source_event_id") or "") == source_event_id:
            candidates.append((result, row.get("available_at") or result.get("available_at")))
    current = meta.get("fonbet_official_result")
    if isinstance(current, dict) and str(current.get("source_event_id") or "") == source_event_id:
        candidates.append((current, current.get("available_at")))

    event_a = _normalize_result_name(getattr(event, "participant_a_name", None))
    event_b = _normalize_result_name(getattr(event, "participant_b_name", None))
    identified = []
    for result, available_value in candidates:
        result_a = _normalize_result_name(result.get("participant_a"))
        result_b = _normalize_result_name(result.get("participant_b"))
        # Winner tokens are expressed in the result's A/B orientation. The
        # source event ID alone cannot prove that orientation, so missing,
        # swapped, or unrelated participant names must fail closed.
        if not (event_a and event_b and result_a and result_b):
            continue
        direct = (_same_result_person(event_a, result_a)
                  and _same_result_person(event_b, result_b))
        if not direct:
            continue
        available_at = _parse_available_at(available_value)
        if available_at is not None and available_at <= cutoff:
            identified.append((available_at, result))
    if not identified:
        return None
    latest_at = max(item[0] for item in identified)
    latest = [result for available_at, result in identified if available_at == latest_at]
    semantics = {(str(item.get("status") or "").upper(), item.get("winner"),
                  item.get("final_score") or item.get("score")) for item in latest}
    if len(semantics) != 1:
        return None
    available_at, result = latest_at, latest[0]
    status = str(result.get("status") or "").upper()
    winner = result.get("winner")
    if status in {"VOID", "CANCELLED", "RETIRED", "WALKOVER"} and winner not in {"player_a", "player_b"}:
        return {"winner": "", "sets": _official_set_winners(result.get("final_score") or result.get("score")),
                "available_at": available_at, "kind": "official_fonbet_result",
                "source_event_id": source_event_id,
                "final_score": result.get("final_score") or result.get("score")}
    if winner not in {"player_a", "player_b"}:
        return None
    sets = _official_set_winners(result.get("final_score") or result.get("score"))
    return {"winner": winner, "sets": sets, "available_at": available_at,
            "kind": "official_fonbet_result", "source_event_id": source_event_id,
            "final_score": result.get("final_score") or result.get("score")}


def _normalize_result_name(value):
    import re
    return " ".join(re.findall(r"\w+", str(value or "").casefold()))


def _same_result_person(left, right):
    def key(value):
        parts = _normalize_result_name(value).split()
        if len(parts) != 2:
            return None
        if len(parts[-1]) <= 2:
            return parts[0], parts[-1][0]
        return parts[-1], parts[0][0]
    left_normalized, right_normalized = _normalize_result_name(left), _normalize_result_name(right)
    if left_normalized == right_normalized:
        return True
    left_key, right_key = key(left), key(right)
    return left_key is not None and left_key == right_key


_SNAPSHOT_NOT_LOADED = object()


def _latest_timestamped_snapshot(event):
    try:
        from sqlalchemy import desc
        from sqlalchemy.orm import object_session
        from db.models.events import EventStateSnapshot

        session = object_session(event)
        if session is None:
            return None
        return (session.query(EventStateSnapshot).filter(
            EventStateSnapshot.event_id == event.id,
            EventStateSnapshot.sport_code == "tennis",
        ).order_by(desc(EventStateSnapshot.observed_at), desc(EventStateSnapshot.id)).first())
    except (ImportError, AttributeError):
        return None


def _timestamped_set_result(event, number: int, decided_at: Optional[datetime] = None,
                            snapshot=_SNAPSHOT_NOT_LOADED, as_of: Optional[datetime] = None):
    if snapshot is _SNAPSHOT_NOT_LOADED:
        snapshot = _latest_timestamped_snapshot(event)
    try:
        from sqlalchemy.orm import object_session

        if object_session(event) is None:
            return None
        if snapshot is None or not snapshot.raw_hash:
            return None
        cutoff = _parse_available_at(decided_at) if decided_at else None
        available_at = _parse_available_at(snapshot.observed_at)
        now_cutoff = _parse_available_at(as_of) if as_of else datetime.now(timezone.utc)
        if (available_at is None or available_at > now_cutoff
                or (cutoff and available_at < cutoff)):
            return None
        detail = snapshot.score_detail if isinstance(snapshot.score_detail, dict) else {}
        stats = detail.get("stats") if isinstance(detail.get("stats"), dict) else {}
        lines = stats.get("set_lines") if isinstance(stats.get("set_lines"), list) else []
        if number < 1 or number > len(lines):
            return None
        line = lines[number - 1]
        if not isinstance(line, dict) or line.get("live"):
            return None
        winner = _set_score_winner(line.get("games_a"), line.get("games_b"))
        if not winner:
            return None
        return {"winner": winner, "available_at": available_at,
                "kind": "fonbet_closed_set_snapshot", "snapshot_id": str(snapshot.id),
                "raw_hash": snapshot.raw_hash}
    except (ImportError, AttributeError):
        return None


def _settlement_evidence(event, market: str, decided_at: Optional[datetime] = None,
                         snapshot=_SNAPSHOT_NOT_LOADED, as_of: Optional[datetime] = None):
    if str(market).startswith("set_winner:"):
        try:
            number = int(str(market).split(":", 1)[1])
        except ValueError:
            return None
        official = _official_result(event, as_of)
        if official is not None:
            decided = _parse_available_at(decided_at) if decided_at else None
            if decided and official["available_at"] < decided:
                return None
            winner = official["sets"].get(str(number), "")
            return {**official, "winner": winner}
        from sqlalchemy.orm import object_session
        if object_session(event) is not None:
            return _timestamped_set_result(event, number, decided_at, snapshot, as_of)
        if _match_is_finished(event):
            parsed = _official_set_winners(_score_text(event))
            if str(number) in parsed:
                return {"winner": parsed[str(number)], "available_at": None, "kind": "detached_replay_score"}
            if number > max((int(key) for key in parsed if str(key).isdigit()), default=0):
                return {"winner": "", "available_at": None, "kind": "detached_replay_score"}
        return None
    if market != "match_winner":
        return None
    official = _official_result(event, as_of)
    if official is not None:
        decided = _parse_available_at(decided_at) if decided_at else None
        if decided and official["available_at"] < decided:
            return None
        return official
    from sqlalchemy.orm import object_session
    if object_session(event) is not None:
        return None
    score = event.current_score or {}
    winner = str(score.get("winner") or "")
    if winner in ("player_a", "player_b", "team_a", "team_b"):
        return {"winner": winner, "available_at": None, "kind": "detached_replay_score"}
    return None


def _winner_for_market(event, market: str) -> Optional[str]:
    evidence = _settlement_evidence(event, market)
    return evidence.get("winner") if evidence is not None else None


def settle_model_bets(session, event) -> int:
    """Fill won/lost once the set or the match winner is known. Pending rows stay pending."""
    from db.models.predictions import ModelBetJournal

    rows = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event.id).all()
    changed = 0
    now = datetime.now(timezone.utc)
    timestamped_snapshot = _SNAPSHOT_NOT_LOADED
    if any(row.result_status == "pending" and str(row.market).startswith("set_winner:") for row in rows):
        if _official_result(event) is None:
            timestamped_snapshot = _latest_timestamped_snapshot(event)
    for row in rows:
        if row.result_status != "pending":
            continue
        evidence = _settlement_evidence(event, row.market, row.decided_at,
                                        timestamped_snapshot, as_of=now)
        if evidence is None:
            continue
        winner = evidence["winner"]
        if winner == "":
            row.result_status = "void"
            row.result_winner = None
        else:
            row.result_winner = winner
            row.result_status = "won" if row.outcome == winner else "lost"
        detail = dict(row.detail or {})
        detail["settlement_evidence"] = {key: value.isoformat() if isinstance(value, datetime) else value
                                         for key, value in evidence.items()}
        row.detail = detail
        row.settled_at = evidence.get("available_at") or now
        changed += 1
    if changed:
        session.flush()
    return changed


def journal_market_counts(session) -> dict:
    """Pending, void, won and lost counts by market. This is the settlement monitor."""
    from db.models.predictions import ModelBetJournal

    counts = {}
    rows = session.query(ModelBetJournal.market, ModelBetJournal.result_status).all()
    for market, status in rows:
        slot = counts.setdefault(str(market), {"pending": 0, "void": 0, "won": 0, "lost": 0})
        key = str(status or "pending")
        if key not in slot:
            slot[key] = 0
        slot[key] += 1
    return counts


def settle_open_journal(session) -> int:
    """Close pending rows once the set or match winner is known, including finished events."""
    from db.models.events import Event
    from db.models.predictions import ModelBetJournal
    from types import SimpleNamespace
    from sqlalchemy import text

    joined = (session.query(ModelBetJournal, Event)
        .join(Event, Event.id == ModelBetJournal.event_id)
        .filter(ModelBetJournal.result_status == "pending")
        .all())
    if not joined:
        return 0
    grouped = {}
    for row, event in joined:
        grouped.setdefault(event.id, {"event": event, "rows": []})["rows"].append(row)

    needs_snapshots = [event_id for event_id, item in grouped.items()
        if any(str(row.market).startswith("set_winner:") for row in item["rows"])
        and _official_result(item["event"]) is None]
    snapshots = {}
    if needs_snapshots:
        snapshot_rows = session.execute(text("""
            SELECT DISTINCT ON (event_id) event_id, id, observed_at, score_detail, raw_hash
            FROM event_state_snapshots
            WHERE sport_code = 'tennis' AND event_id = ANY(:event_ids)
            ORDER BY event_id, observed_at DESC, id DESC
        """), {"event_ids": needs_snapshots}).mappings().all()
        snapshots = {str(row["event_id"]): SimpleNamespace(**dict(row)) for row in snapshot_rows}

    changed = 0
    now = datetime.now(timezone.utc)
    for event_id, item in grouped.items():
        event = item["event"]
        snapshot = snapshots.get(str(event_id))
        for row in item["rows"]:
            evidence = _settlement_evidence(event, row.market, row.decided_at,
                                            snapshot, as_of=now)
            if evidence is None:
                continue
            winner = evidence["winner"]
            row.result_winner = None if winner == "" else winner
            row.result_status = "void" if winner == "" else ("won" if row.outcome == winner else "lost")
            detail = dict(row.detail or {})
            detail["settlement_evidence"] = {key: value.isoformat() if isinstance(value, datetime) else value
                                             for key, value in evidence.items()}
            row.detail = detail
            row.settled_at = evidence.get("available_at") or now
            changed += 1
    if changed:
        session.flush()
    return changed


def backfill_from_predictions(session) -> int:
    """Copy already committed predictions into the journal. Watches without a side are skipped."""
    from db.models.predictions import MLPrediction

    rows = (
        session.query(MLPrediction)
        .filter(MLPrediction.has_positive_edge.is_(True))
        .order_by(MLPrediction.created_at.asc())
        .all()
    )
    added = 0
    for row in rows:
        detail: dict[str, Any] = dict(row.outcomes_detail or {})
        model_name = str(detail.get("model_name") or row.model_version)
        if record_model_bet(
            session,
            event_id=row.event_id,
            sport_code=row.sport_code,
            model_name=model_name,
            model_version=row.model_version,
            is_shadow=bool(row.is_shadow),
            market=row.market or "match_winner",
            outcome=row.predicted_outcome,
            probability=float(row.model_probability),
            bookmaker_odds=float(row.bookmaker_odds),
            fair_odds=float(row.fair_odds),
            edge=float(row.edge),
            expected_value=float(row.expected_value or 0),
            confidence=float(row.confidence or 0),
            decided_at=row.created_at,
            detail={"source": "ml_predictions", "outcomes": detail.get("outcomes") or []},
        ):
            added += 1
    return added
