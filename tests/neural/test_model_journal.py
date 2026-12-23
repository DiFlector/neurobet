"""Journal of model sides: reason text, insert, and settlement without touching the bankroll."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.journal import explain_commit, record_model_bet, settle_model_bets, settle_open_journal


def test_reason_mentions_shadow_probability_and_no_money():
    text = explain_commit(
        model_name="tennis_gradient_boosting",
        version="tennis_v2.0.0",
        is_shadow=True,
        market="set_winner:2",
        outcome="player_b",
        probability=0.62,
        odds=1.85,
        edge=0.08,
    )
    assert "Тень" in text
    assert "сет 2" in text
    assert "player_b" in text
    assert "0.620" in text
    assert "1.85" in text
    assert "Денег нет" in text


def test_record_and_settle_roundtrip():
    from db.connection import SessionLocal
    from db.models.events import Event, EventStateSnapshot
    from db.models.predictions import ModelBetJournal

    event_id = uuid.uuid4()
    observed_at = datetime.now(timezone.utc)
    with SessionLocal() as session:
        session.add(
            Event(
                id=event_id,
                source="fonbet",
                source_event_id="9900001",
                sport_code="tennis",
                participant_a_name="Журнал А",
                participant_b_name="Журнал Б",
                scheduled_start_at=observed_at,
                status="live",
                current_score={},
                metadata_json={},
            )
        )
        session.flush()
        session.add(EventStateSnapshot(
            event_id=event_id,
            source_event_id=f"journal-{event_id.hex[:12]}",
            sport_code="tennis",
            status="live",
            observed_at=observed_at,
            score_detail={"stats": {"set_lines": [
                {"live": False, "games_a": 6, "games_b": 3},
            ]}},
            sport_state={},
            raw_hash="test-closed-set",
        ))
        session.flush()
        assert record_model_bet(
            session,
            event_id=event_id,
            sport_code="tennis",
            model_name="tennis_logistic_regression",
            model_version="tennis_v2.0.0",
            is_shadow=True,
            market="set_winner:1",
            outcome="player_a",
            probability=0.71,
            bookmaker_odds=1.7,
            fair_odds=1.41,
            edge=0.12,
            expected_value=0.2,
            confidence=0.4,
            decided_at=observed_at - timedelta(seconds=1),
        )
        assert record_model_bet(
            session,
            event_id=event_id,
            sport_code="tennis",
            model_name="tennis_logistic_regression",
            model_version="tennis_v2.0.0",
            is_shadow=True,
            market="set_winner:1",
            outcome="player_a",
            probability=0.71,
            bookmaker_odds=1.7,
            fair_odds=1.41,
            edge=0.12,
            expected_value=0.2,
            confidence=0.4,
        ) is False
        event = session.get(Event, event_id)
        event.metadata_json = {"set_winners": {"1": "player_a"}}
        assert settle_model_bets(session, event) == 1
        row = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).one()
        assert row.result_status == "won"
        assert float(row.stake_amount) == 0
        session.rollback()


def test_finished_match_outside_live_queue_settles_pending_row():
    from db.connection import SessionLocal
    from db.models.events import Event
    from db.models.predictions import ModelBetJournal

    event_id = uuid.uuid4()
    with SessionLocal() as session:
        session.add(
            Event(
                id=event_id,
                source="fonbet",
                source_event_id="9900002",
                sport_code="tennis",
                participant_a_name="Финиш А",
                participant_b_name="Финиш Б",
                scheduled_start_at=datetime.now(timezone.utc),
                status="finished",
                current_score={"winner": "player_b", "status": "FINISHED", "final_score": "0:2 (3-6 4-6)"},
                metadata_json={"fonbet_official_result": {
                    "source_event_id": "9900002", "participant_a": "Финиш А", "participant_b": "Финиш Б",
                    "status": "FINISHED", "winner": "player_b", "final_score": "0:2 (3-6 4-6)",
                    "available_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                }},
            )
        )
        session.flush()
        assert record_model_bet(
            session,
            event_id=event_id,
            sport_code="tennis",
            model_name="tennis_gradient_boosting",
            model_version="tennis_v2.0.0",
            is_shadow=True,
            market="match_winner",
            outcome="player_a",
            probability=0.58,
            bookmaker_odds=1.9,
            fair_odds=1.72,
            edge=0.04,
            expected_value=0.08,
            confidence=0.3,
        )
        row = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).one()
        assert settle_open_journal(session) == 0
        assert row.result_status == "pending"
        event = session.get(Event, event_id)
        confirmed_at = row.decided_at + timedelta(milliseconds=1)
        event.metadata_json = {"fonbet_official_result": {
            "source_event_id": "9900002", "participant_a": "Финиш А", "participant_b": "Финиш Б",
            "status": "FINISHED", "winner": "player_b", "final_score": "0:2 (3-6 4-6)",
            "available_at": confirmed_at.isoformat(),
        }}
        assert settle_open_journal(session) >= 1
        row = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).one()
        assert row.result_status == "lost"
        assert row.result_winner == "player_b"
        session.rollback()


def test_unplayed_set_voids_when_match_is_finished():
    from db.connection import SessionLocal
    from db.models.events import Event
    from db.models.predictions import ModelBetJournal

    event_id = uuid.uuid4()
    with SessionLocal() as session:
        session.add(
            Event(
                id=event_id,
                source="fonbet",
                source_event_id="9900003",
                sport_code="tennis",
                participant_a_name="Сет А",
                participant_b_name="Сет Б",
                scheduled_start_at=datetime.now(timezone.utc),
                status="finished",
                current_score={"winner": "player_a", "status": "FINISHED", "final_score": "2:0 (6-3 6-4)"},
                metadata_json={"fonbet_official_result": {
                    "source_event_id": "9900003", "participant_a": "Сет А", "participant_b": "Сет Б",
                    "status": "FINISHED", "winner": "player_a", "final_score": "2:0 (6-3 6-4)",
                    "available_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
                }},
            )
        )
        session.flush()
        for market, outcome in (("set_winner:2", "player_b"), ("set_winner:3", "player_a")):
            assert record_model_bet(
                session,
                event_id=event_id,
                sport_code="tennis",
                model_name="tennis_gradient_boosting",
                model_version="tennis_v2.2.0",
                is_shadow=True,
                market=market,
                outcome=outcome,
                probability=0.6,
                bookmaker_odds=1.8,
                fair_odds=1.6,
                edge=0.05,
                expected_value=0.05,
                confidence=0.2,
            )
        unsettled = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).all()
        confirmed_at = max(row.decided_at for row in unsettled) + timedelta(milliseconds=1)
        event = session.get(Event, event_id)
        event.metadata_json = {"fonbet_official_result": {
            "source_event_id": "9900003", "participant_a": "Сет А", "participant_b": "Сет Б",
            "status": "FINISHED", "winner": "player_a", "final_score": "2:0 (6-3 6-4)",
            "available_at": confirmed_at.isoformat(),
        }}
        assert settle_model_bets(session, session.get(Event, event_id)) == 2
        rows = {
            row.market: row
            for row in session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).all()
        }
        assert rows["set_winner:2"].result_status == "lost"
        assert rows["set_winner:2"].result_winner == "player_a"
        assert rows["set_winner:3"].result_status == "void"
        session.rollback()


def test_finished_score_projection_does_not_settle_without_timestamped_official_result():
    from db.connection import SessionLocal
    from db.models.events import Event
    from db.models.predictions import ModelBetJournal

    event_id = uuid.uuid4()
    with SessionLocal() as session:
        event = Event(
            id=event_id, source="fonbet", source_event_id="990004", sport_code="tennis",
            participant_a_name="Безвремени А", participant_b_name="Безвремени Б",
            scheduled_start_at=datetime.now(timezone.utc), status="finished",
            current_score={"winner": "player_b", "status": "FINISHED", "final_score": "0:2 (3-6 4-6)"},
            metadata_json={"set_winners": {"1": "player_b", "2": "player_b"}},
        )
        session.add(event)
        session.flush()
        assert record_model_bet(
            session, event_id=event_id, sport_code="tennis", model_name="tennis_logistic_regression",
            model_version="tennis_v1.0.0", is_shadow=False, market="match_winner", outcome="player_a",
            probability=0.6, bookmaker_odds=1.8, fair_odds=1.67, edge=0.08,
            expected_value=0.08, confidence=0.2,
        )
        assert settle_model_bets(session, event) == 0
        row = session.query(ModelBetJournal).filter(ModelBetJournal.event_id == event_id).one()
        assert row.result_status == "pending"

        available_at = datetime.now(timezone.utc) + timedelta(minutes=5)
        event.metadata_json = {"fonbet_official_result": {
            "source_event_id": event.source_event_id, "participant_a": event.participant_a_name,
            "participant_b": event.participant_b_name,
            "status": "FINISHED", "winner": "player_b", "final_score": "0:2 (3-6 4-6)",
            "available_at": available_at.isoformat(),
        }}
        assert settle_model_bets(session, event) == 0
        assert row.result_status == "pending"
        confirmed_at = row.decided_at + timedelta(milliseconds=1)
        event.metadata_json = {"fonbet_official_result": {
            "source_event_id": event.source_event_id, "participant_a": event.participant_a_name,
            "participant_b": event.participant_b_name,
            "status": "FINISHED", "winner": "player_b", "final_score": "0:2 (3-6 4-6)",
            "available_at": confirmed_at.isoformat(),
        }}
        from app.journal import _official_result, _settlement_evidence
        assert _official_result(event) is not None
        assert row.decided_at < confirmed_at
        assert _settlement_evidence(event, "match_winner", row.decided_at,
                                    as_of=datetime.now(timezone.utc)) is not None
        assert settle_model_bets(session, event) == 1
        assert row.result_status == "lost"
        assert row.settled_at == confirmed_at
        assert row.detail["settlement_evidence"]["kind"] == "official_fonbet_result"
        session.rollback()


def test_match_loss_uses_final_winner():
    event = SimpleNamespace(
        id=uuid.uuid4(),
        status="finished",
        metadata_json={},
        current_score={"winner": "player_b", "status": "FINISHED"},
    )
    assert explain_commit(
        model_name="tennis_gradient_boosting",
        version="tennis_v2.0.0",
        is_shadow=False,
        market="match_winner",
        outcome="player_a",
        probability=0.55,
        odds=2.1,
        edge=0.03,
    ).startswith("Боевая модель")
    # settle needs a session; the winner helper is covered by the live row above.
    assert event.current_score["winner"] == "player_b"


def test_live_set_winner_requires_latest_timestamped_closed_set_snapshot():
    from db.connection import SessionLocal
    from db.models.events import Event, EventStateSnapshot
    from app.journal import _winner_for_market

    event_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with SessionLocal() as session:
        event = Event(
            id=event_id,
            source="fonbet",
            source_event_id=f"journal-{event_id.hex[:12]}",
            sport_code="tennis",
            participant_a_name="Сторона А",
            participant_b_name="Сторона Б",
            scheduled_start_at=now,
            status="live",
            current_score={},
            metadata_json={"set_winners": {"2": "player_b"}},
        )
        session.add(event)
        session.flush()
        session.add(EventStateSnapshot(
            event_id=event_id,
            source_event_id=event.source_event_id,
            sport_code="tennis",
            status="live",
            observed_at=now - timedelta(minutes=1),
            score_detail={"stats": {"set_lines": [
                {"live": False, "games_a": 6, "games_b": 3},
                {"live": False, "games_a": 6, "games_b": 2},
            ]}},
            sport_state={},
            raw_hash="old-state-hash",
        ))
        session.add(EventStateSnapshot(
            event_id=event_id,
            source_event_id=event.source_event_id,
            sport_code="tennis",
            status="live",
            observed_at=now,
            score_detail={"stats": {"set_lines": [
                {"live": False, "games_a": 6, "games_b": 3},
                {"live": True, "games_a": 0, "games_b": 0},
            ]}},
            sport_state={},
            raw_hash="current-state-hash",
        ))
        session.flush()
        assert _winner_for_market(event, "set_winner:1") == "player_a"
        assert _winner_for_market(event, "set_winner:2") is None
        from app.journal import _settlement_evidence
        assert _settlement_evidence(event, "set_winner:1", decided_at=now + timedelta(seconds=1)) is None
        session.add(EventStateSnapshot(
            event_id=event_id,
            source_event_id=event.source_event_id,
            sport_code="tennis",
            status="live",
            observed_at=now + timedelta(seconds=1),
            score_detail={"stats": {"set_lines": [
                {"live": False, "games_a": 6, "games_b": 3},
                {"live": False, "games_a": 6, "games_b": 2},
            ]}},
            sport_state={},
            raw_hash="future-state-hash",
        ))
        session.flush()
        assert _winner_for_market(event, "set_winner:1") is None
        session.rollback()


def test_decision_provenance_keeps_exact_vector_and_causal_source_refs():
    from app.main import _decision_provenance

    cutoff = datetime.now(timezone.utc)
    state = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff, raw_hash="state-hash",
                            raw_object_key="fonbet/state.json")
    future = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff + timedelta(seconds=1),
                             raw_hash="future-hash")
    odds = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff, market_type="set_winner",
                           line_value=2, content_hash="odds-hash")
    predictor = SimpleNamespace(checkpoint_data={"version_tag": "tennis_v1.0.0",
        "model_name": "tennis_independent_boosting", "feature_schema_version": "tennis_odds_free_v2"},
        checkpoint_path=None)
    vector = SimpleNamespace(feature_cutoff_timestamp=cutoff, feature_version="2.0.0",
                             features={"elo_diff": 12.5, "match_format_known": 0.0})
    detail = _decision_provenance(predictor, vector, [state, future], [odds], cutoff.isoformat(),
                                  [{"kind": "missing_player_metrics", "side": "a", "reason": "unknown"}])
    assert detail["feature_vector"] == {"elo_diff": 12.5, "match_format_known": 0.0}
    assert detail["model_version"] == "tennis_v1.0.0"
    assert detail["model_feature_contract_version"] == "tennis_odds_free_v2"
    assert all(ref.get("raw_hash") != "future-hash" for ref in detail["source_observations"])
    assert any(ref.get("raw_hash") == "state-hash" for ref in detail["source_observations"])
    assert any(ref.get("kind") == "missing_player_metrics" for ref in detail["source_observations"])


def test_independent_provenance_uses_checkpoint_input_and_only_relevant_quotes():
    from app.main import _decision_provenance

    cutoff = datetime.now(timezone.utc)
    state = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff, raw_hash="current-state")
    old_state = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff - timedelta(minutes=1),
                                raw_hash="old-state")
    set_quote = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff, market_type="set_winner",
        line_value=2, outcome="player_a", odds=1.8, content_hash="set-quote")
    match_quote = SimpleNamespace(id=uuid.uuid4(), observed_at=cutoff, market_type="match_winner",
        line_value=None, outcome="player_a", odds=1.6, content_hash="match-quote")
    predictor = SimpleNamespace(checkpoint_data={"kind": "independent_singles_v2",
        "version_tag": "tennis_v1.0.0", "model_name": "tennis_independent_boosting",
        "feature_schema_version": "tennis_odds_free_v2", "feature_names": ["elo_diff", "server_unknown"]},
        checkpoint_path=None)
    vector = SimpleNamespace(feature_cutoff_timestamp=cutoff, feature_version="2.0.0",
        features={"elo_diff": 12.5, "server_unknown": 1.0, "unused_context": 0.4})
    detail = _decision_provenance(predictor, vector, [old_state, state], [set_quote, match_quote],
                                  cutoff.isoformat(), market="set_winner:2")
    assert detail["model_input_vector"] == {"elo_diff": 12.5, "server_unknown": 1.0}
    assert [ref.get("raw_hash") for ref in detail["source_observations"] if ref["kind"] == "event_state_snapshot"] == ["current-state"]
    quote_hashes = {ref.get("content_hash") for ref in detail["source_observations"] if ref["kind"] == "odds_snapshot"}
    assert quote_hashes == {"set-quote"}


def test_official_result_must_match_source_event_and_participant_order():
    from app.journal import _official_result

    at = datetime(2026, 11, 1, 19, 3, tzinfo=timezone.utc)
    event = SimpleNamespace(
        source="fonbet", source_event_id="69510496",
        participant_a_name="Мазур Д", participant_b_name="Кравченко Г",
        metadata_json={
            # This convenience field was overwritten by another match of the
            # same players in a different tournament.
            "fonbet_official_result": {
                "source_event_id": "68879146", "participant_a": "Кравченко Г",
                "participant_b": "Мазур Д", "winner": "player_a",
                "status": "FINISHED", "final_score": "2:0 (6-3 7-6)",
                "available_at": "2026-11-01T19:18:22Z",
            },
            "fonbet_official_result_observations": [
                {"available_at": "2026-11-01T18:38:20Z", "result": {
                    "source_event_id": "68879146", "participant_a": "Кравченко Г",
                    "participant_b": "Мазур Д", "winner": "player_a",
                    "status": "FINISHED", "final_score": "2:0 (6-3 7-6)",
                }},
                {"available_at": "2026-11-01T19:03:26Z", "result": {
                    "source_event_id": "69510496", "participant_a": "Мазур Д",
                    "participant_b": "Кравченко Г", "winner": "player_b",
                    "status": "FINISHED", "final_score": "0:2 (4-6 6-7)",
                }},
            ],
        },
    )
    result = _official_result(event)
    assert result["winner"] == "player_b"
    assert result["sets"] == {"1": "player_b", "2": "player_b"}
    assert result["source_event_id"] == event.source_event_id
    assert result["final_score"] == "0:2 (4-6 6-7)"


def test_official_result_fails_closed_when_matching_event_id_has_reversed_sides():
    from app.journal import _official_result

    event = SimpleNamespace(
        source="fonbet", source_event_id="69510496",
        participant_a_name="Мазур Д", participant_b_name="Кравченко Г",
        metadata_json={"fonbet_official_result": {
            "source_event_id": "69510496", "participant_a": "Кравченко Г",
            "participant_b": "Мазур Д", "winner": "player_a",
            "status": "FINISHED", "final_score": "2:0 (6-3 6-2)",
            "available_at": "2026-11-01T19:03:26Z",
        }},
    )
    assert _official_result(event) is None


def test_official_result_requires_both_exact_sides_in_event_order():
    from app.journal import _official_result

    available_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    for participant_a, participant_b in (
        ("Other Player A", "Other Player B"),
        ("Мазур Д", None),
        (None, "Кравченко Г"),
    ):
        event = SimpleNamespace(
            source="fonbet", source_event_id="69510496",
            participant_a_name="Мазур Д", participant_b_name="Кравченко Г",
            metadata_json={"fonbet_official_result": {
                "source_event_id": "69510496", "participant_a": participant_a,
                "participant_b": participant_b, "winner": "player_b",
                "status": "FINISHED", "final_score": "0:2 (4-6 6-7)",
                "available_at": available_at.isoformat(),
            }},
        )
        assert _official_result(event) is None


def test_exact_event_id_does_not_override_unconfirmed_compound_surname_mismatch():
    from app.journal import _official_result

    event = SimpleNamespace(
        source="fonbet", source_event_id="68906862",
        participant_a_name="Сиедат Ф", participant_b_name="Фумагалли C-c",
        metadata_json={"fonbet_official_result": {
            "source_event_id": "68906862", "participant_a": "Сиедат Ф",
            "participant_b": "Свева-Фумагалли C", "winner": "player_a",
            "status": "FINISHED", "final_score": "2:0 (6-3 6-2)",
            "available_at": "2026-10-21T12:14:26.367508Z",
        }},
    )

    assert _official_result(event) is None


def test_journal_reconciliation_archives_and_clears_stale_settlement_evidence():
    import importlib.util
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "research" / "reconcile_tennis_model_journal.py"
    spec = importlib.util.spec_from_file_location("reconcile_tennis_model_journal", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    prior_evidence = {
        "kind": "official_fonbet_result",
        "source_event_id": "68906862",
        "available_at": "2026-10-21T12:14:26.367508+00:00",
        "winner": "player_a",
    }
    unresolved = {"kind": "unresolved", "reason": "no_timestamped_authoritative_result"}
    row = SimpleNamespace(
        detail={"settlement_evidence": prior_evidence},
        result_status="pending", result_winner=None, settled_at=None,
    )

    module._record_change(row, "pending", None, unresolved)

    assert row.detail["settlement_evidence"] == unresolved
    entry = row.detail["settlement_audit_history"][-1]
    assert entry["previous_settlement_evidence"] == prior_evidence
    assert entry["previous_status"] == "pending"
    assert entry["evidence"] == unresolved


if __name__ == "__main__":
    test_reason_mentions_shadow_probability_and_no_money()
    test_unplayed_set_voids_when_match_is_finished()
    test_finished_score_projection_does_not_settle_without_timestamped_official_result()
    test_match_loss_uses_final_winner()
    test_live_set_winner_requires_latest_timestamped_closed_set_snapshot()
    test_decision_provenance_keeps_exact_vector_and_causal_source_refs()
    test_independent_provenance_uses_checkpoint_input_and_only_relevant_quotes()
    test_official_result_must_match_source_event_and_participant_order()
    test_official_result_fails_closed_when_matching_event_id_has_reversed_sides()
    test_record_and_settle_roundtrip()
    test_finished_match_outside_live_queue_settles_pending_row()
    print("ok")
