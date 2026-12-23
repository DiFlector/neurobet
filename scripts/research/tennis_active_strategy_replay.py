#!/usr/bin/env python3
"""Read-only policy replay and unit-stake ROI for the active tennis checkpoint."""
from __future__ import annotations

import argparse
import json
import math
import random
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from sqlalchemy import text

from db.connection import SessionLocal
from db.models import Event, ModelBetJournal, ModelVersion, OddsSnapshot
from tennis_adapter.odds_free_replay import replay_odds_free_forecasts
from tennis_adapter.policy import load_tennis_policy, model_commits_market


def _timestamp(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def _forecast_cutoff(row: Mapping[str, Any]) -> datetime | None:
    detail = row.get("data_quality_detail")
    if not isinstance(detail, Mapping):
        return None
    return _timestamp(detail.get("feature_cutoff_timestamp"))


def _pit_reason(row: Mapping[str, Any]) -> str | None:
    cutoff = _forecast_cutoff(row)
    if cutoff is None:
        return "feature_cutoff_missing_or_invalid"
    detail = row.get("data_quality_detail")
    sources = detail.get("source_observations") if isinstance(detail, Mapping) else None
    if not isinstance(sources, list):
        return "source_observations_missing"
    for item in sources:
        if not isinstance(item, Mapping):
            return "source_observation_invalid"
        available_at = item.get("available_at")
        if available_at is None:
            kind = str(item.get("kind") or "")
            if kind.startswith(("missing_", "unknown_")) and item.get("reason"):
                continue
            return "source_availability_missing"
        available = _timestamp(available_at)
        if available is None:
            return "source_availability_invalid"
        if available > cutoff:
            return "source_available_after_feature_cutoff"
    return None


def _settlement_index(rows, cutoff: datetime) -> tuple[dict, dict]:
    settled: dict[tuple[str, str], dict] = {}
    excluded: Counter[str] = Counter()
    for row in rows:
        key = (str(row["event_id"]), str(row["market"]))
        status = str(row["result_status"] or "").lower()
        evidence = row.get("detail") if isinstance(row.get("detail"), Mapping) else {}
        evidence = evidence.get("settlement_evidence") if isinstance(evidence, Mapping) else None
        evidence = evidence if isinstance(evidence, Mapping) else {}
        available = _timestamp(evidence.get("available_at"))
        winner = str(row["result_winner"] or "").lower()
        if status not in {"won", "lost"} or winner not in {"player_a", "player_b"}:
            excluded["settlement_status_or_winner_invalid"] += 1
            continue
        expected_status = "won" if str(row.get("outcome") or "").lower() == winner else "lost"
        if status != expected_status:
            excluded["settlement_status_disagrees_with_winner"] += 1
            continue
        if available is None:
            excluded["settlement_evidence_time_missing"] += 1
            continue
        if available > cutoff:
            excluded["settlement_evidence_after_cutoff"] += 1
            continue
        if key in settled:
            excluded["duplicate_event_market_settlement"] += 1
            continue
        settled[key] = {"winner": winner, "available_at": available.isoformat(), "kind": evidence.get("kind")}
    return settled, dict(excluded)


def _market_number(state: Mapping[str, Any]) -> int | None:
    try:
        return int(state.get("sets_a", 0)) + int(state.get("sets_b", 0)) + 1
    except (TypeError, ValueError):
        return None


def _hide_outcomes_after_result(forecasts: list[dict], results: Mapping[tuple[str, str], Mapping[str, Any]]) -> list[dict]:
    """Do not allow an already-observed result to seed a later simulated signal."""
    output = []
    for row in forecasts:
        as_of = _timestamp(row.get("calculated_at") or row.get("observed_at"))
        if as_of is None:
            continue
        event_id = str(row.get("event_id") or "")
        state = row.get("state") if isinstance(row.get("state"), Mapping) else {}
        probabilities = dict(row.get("probabilities") or {})
        match_result = results.get((event_id, "match_winner"))
        if match_result and as_of >= _timestamp(match_result["available_at"]):
            probabilities.pop("match_a", None)
        set_number = _market_number(state)
        set_result = results.get((event_id, f"set_winner:{set_number}")) if set_number else None
        if set_result and as_of >= _timestamp(set_result["available_at"]):
            probabilities.pop("current_set_a", None)
        row = {**row, "probabilities": probabilities}
        output.append(row)
    return output


def _profit_rows(signals: list[Mapping[str, Any]], results: Mapping[tuple[str, str], Mapping[str, Any]]) -> tuple[list[dict], dict]:
    scored, counts = [], Counter()
    for signal in signals:
        key = (str(signal.get("event_id") or ""), str(signal.get("market") or ""))
        result = results.get(key)
        if not result:
            counts["unlabelled_or_pending_signals"] += 1
            continue
        decision_at = _timestamp(signal.get("forecast_as_of"))
        available_at = _timestamp(result.get("available_at"))
        if decision_at is None or available_at is None or decision_at >= available_at:
            counts["signal_not_before_result"] += 1
            continue
        if str(signal.get("outcome")) == result["winner"]:
            profit = float(signal["odds"]) - 1.0
            counts["wins"] += 1
        else:
            profit = -1.0
            counts["losses"] += 1
        scored.append({**dict(signal), "actual_winner": result["winner"], "unit_stake_profit": profit,
                       "result_available_at": result["available_at"],
                       "stake_sizing": "flat_one_unit_for_comparable_policy_replay"})
    return scored, dict(counts)


def _unit_roi(rows: list[Mapping[str, Any]]) -> float | None:
    if not rows:
        return None
    return sum(float(row["unit_stake_profit"]) for row in rows) / len(rows)


def _whole_match_roi_ci(rows: list[Mapping[str, Any]], *, repetitions: int = 2000, seed: int = 20261101) -> dict:
    grouped: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row["event_id"])].append(row)
    event_ids = sorted(grouped)
    if not event_ids:
        return {"method": "whole_match_cluster_bootstrap", "matches": 0, "repetitions": 0, "roi_per_unit_interval": None}
    rng = random.Random(seed)
    values = []
    for _ in range(repetitions):
        sampled = [rng.choice(event_ids) for _ in event_ids]
        profits = [float(row["unit_stake_profit"]) for event_id in sampled for row in grouped[event_id]]
        values.append(sum(profits) / len(profits))
    values.sort()
    def quantile(p: float) -> float:
        position = (len(values) - 1) * p
        lower, upper = math.floor(position), math.ceil(position)
        if lower == upper:
            return values[lower]
        return values[lower] * (upper - position) + values[upper] * (position - lower)
    return {"method": "whole_match_cluster_bootstrap", "matches": len(event_ids),
            "repetitions": repetitions, "seed": seed,
            "roi_per_unit_interval": [round(quantile(0.025), 6), round(quantile(0.975), 6)]}


def _drawdown(rows: list[Mapping[str, Any]], *, initial_bankroll_units: float = 100.0) -> dict:
    equity = peak = float(initial_bankroll_units)
    max_drawdown = max_drawdown_pct = 0.0
    for row in sorted(rows, key=lambda item: (str(item.get("execution_at") or ""),
                                               str(item.get("event_id") or ""),
                                               str(item.get("market") or ""))):
        equity += float(row["unit_stake_profit"])
        peak = max(peak, equity)
        drawdown = peak - equity
        max_drawdown = max(max_drawdown, drawdown)
        if peak > 0:
            max_drawdown_pct = max(max_drawdown_pct, drawdown / peak)
    return {"initial_bankroll_units": initial_bankroll_units,
            "max_drawdown_units": round(max_drawdown, 6),
            "max_drawdown_pct_of_peak": round(max_drawdown_pct, 6),
            "final_bankroll_units": round(equity, 6)}


def audit(cutoff: datetime | None = None, *, query_timeout_seconds: int = 20) -> dict:
    cutoff = cutoff or datetime.now(timezone.utc)
    cutoff = _timestamp(cutoff)
    if cutoff is None:
        raise ValueError("cutoff_must_be_timezone_aware")
    if not 1 <= int(query_timeout_seconds) <= 30:
        raise ValueError("query_timeout_seconds_out_of_bounds")
    policy = load_tennis_policy()
    with SessionLocal() as session:
        session.execute(text(f"SET LOCAL statement_timeout='{int(query_timeout_seconds)}s'"))
        active = session.query(ModelVersion).filter_by(sport_code="tennis", status="ACTIVE").order_by(
            ModelVersion.created_at.desc()).first()
        if not active:
            return {"generated_at": datetime.now(timezone.utc).isoformat(), "error": "no_active_tennis_model"}
        raw_forecasts = session.execute(text("""
            SELECT id,event_id,model_name,model_version,feature_version,sequence_no,observed_at,
                   jsonb_build_object(
                     'calculated_at',forecast_json->'calculated_at',
                     'forecast_available',forecast_json->'forecast_available',
                     'probabilities',forecast_json->'probabilities',
                     'state',forecast_json->'state',
                     'data_quality',forecast_json->'data_quality',
                     'data_quality_detail',jsonb_build_object(
                       'feature_cutoff_timestamp',forecast_json->'data_quality_detail'->'feature_cutoff_timestamp',
                       'feature_vector',forecast_json->'data_quality_detail'->'feature_vector',
                       'source_observations',forecast_json->'data_quality_detail'->'source_observations'
                     )
                   ) AS replay_payload
            FROM tennis_forecast_snapshots
            WHERE model_name=:model_name AND model_version=:model_version AND observed_at<=:cutoff
        """), {"model_name": active.model_name, "model_version": active.version_tag,
               "cutoff": cutoff}).yield_per(500)
        forecasts, excluded_pit = [], Counter()
        forecast_count = 0
        for snapshot in raw_forecasts:
            forecast_count += 1
            row = dict(snapshot.replay_payload or {})
            row.update({"forecast_id": str(snapshot.id), "event_id": str(snapshot.event_id),
                        "model_name": snapshot.model_name, "model_version": snapshot.model_version,
                        "feature_version": snapshot.feature_version,
                        "observed_at": snapshot.observed_at.isoformat()})
            calculated_at = _timestamp(row.get("calculated_at") or row.get("observed_at"))
            if calculated_at is None or calculated_at + timedelta(seconds=policy.execution_latency_sec) > cutoff:
                excluded_pit["execution_window_not_closed_by_cutoff"] += 1
                continue
            reason = _pit_reason(row)
            if reason:
                excluded_pit[reason] += 1
                continue
            forecasts.append(row)

        if not forecasts:
            return {"generated_at": datetime.now(timezone.utc).isoformat(),
                    "active_model": {"model_name": active.model_name, "version_tag": active.version_tag},
                    "cutoff": cutoff.isoformat(), "forecast_count": forecast_count,
                    "pit_eligible_forecast_count": 0, "excluded_forecasts": dict(excluded_pit),
                    "signals": 0, "settled_signals": 0, "roi_per_unit": None}

        event_ids = sorted({row["event_id"] for row in forecasts})
        first_as_of = min(_timestamp(row.get("calculated_at") or row.get("observed_at")) for row in forecasts)
        last_as_of = max(_timestamp(row.get("calculated_at") or row.get("observed_at")) for row in forecasts)
        odds_rows = session.query(OddsSnapshot).filter(
            OddsSnapshot.event_id.in_(event_ids),
            OddsSnapshot.market_type.in_(("match_winner", "set_winner")),
            OddsSnapshot.observed_at >= first_as_of - timedelta(seconds=policy.max_odds_staleness_sec),
            OddsSnapshot.observed_at <= min(cutoff, last_as_of + timedelta(seconds=policy.execution_latency_sec)),
        ).order_by(OddsSnapshot.event_id, OddsSnapshot.observed_at, OddsSnapshot.id).all()
        odds = [{"event_id": str(row.event_id), "market_type": row.market_type,
                 "line_value": float(row.line_value) if row.line_value is not None else None,
                 "outcome": row.outcome, "odds": float(row.odds), "status": row.status,
                 "observed_at": row.observed_at.isoformat(), "id": str(row.id)} for row in odds_rows]
        settled_rows = session.query(ModelBetJournal, Event).join(
            Event, Event.id == ModelBetJournal.event_id).filter(
                ModelBetJournal.sport_code == "tennis", ModelBetJournal.model_name == active.model_name,
                ModelBetJournal.model_version == active.version_tag, ModelBetJournal.is_shadow.is_(False),
                ModelBetJournal.result_status.in_(("won", "lost")),
                ModelBetJournal.decided_at <= cutoff,
            ).all()

    # Reuse Neural's exact Fonbet event-id, ordered-participant and availability
    # validation. Fall back to the timestamped evidence preserved in journal
    # detail when no matching official result is available.
    from app.journal import _official_result
    settlement_rows = []
    settlement_source_conflicts = 0
    for journal, event in settled_rows:
        evidence = None
        official = _official_result(event, as_of=cutoff)
        expected = None
        if official:
            if journal.market == "match_winner":
                expected = official["winner"]
            elif journal.market.startswith("set_winner:"):
                expected = official["sets"].get(journal.market.split(":", 1)[1])
            if expected in {"player_a", "player_b"}:
                if expected != journal.result_winner:
                    settlement_source_conflicts += 1
                    continue
                evidence = {"kind": official["kind"], "available_at": official["available_at"].isoformat(),
                            "winner": expected, "source_event_id": official["source_event_id"],
                            "final_score": official["final_score"]}
        if evidence is None:
            detail = journal.detail if isinstance(journal.detail, Mapping) else {}
            evidence = detail.get("settlement_evidence") if isinstance(detail, Mapping) else None
        settlement_rows.append({"event_id": str(journal.event_id), "market": journal.market,
            "result_status": journal.result_status, "result_winner": journal.result_winner,
            "outcome": journal.outcome, "settled_at": journal.settled_at,
            "detail": {"settlement_evidence": evidence} if evidence else {}})
    results, excluded_labels = _settlement_index(settlement_rows, cutoff)
    if settlement_source_conflicts:
        excluded_labels["official_result_disagrees_with_journal"] = settlement_source_conflicts
    forecasts = _hide_outcomes_after_result(forecasts, results)
    replay = replay_odds_free_forecasts(forecasts, odds, policy=policy)
    signals = [signal for signal in replay["signals"]
               if model_commits_market(active.model_name, active.version_tag, signal["market"])]
    rejected_by_model_routing = len(replay["signals"]) - len(signals)
    scored, label_counts = _profit_rows(signals, results)
    net_units = sum(row["unit_stake_profit"] for row in scored)
    roi = _unit_roi(scored)
    return {
        "schema_version": "1.0.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cutoff": cutoff.isoformat(),
        "mode": "read_only_counterfactual_active_policy_replay",
        "active_model": {"model_name": active.model_name, "version_tag": active.version_tag,
                         "match_policy_model": policy.match_model, "set_policy_model": policy.set_model},
        "scope": "saved active-version forecasts with PIT-checked features and observed two-sided odds",
        "policy": policy.as_dict(), "policy_digest": replay["policy_digest"],
        "execution_latency_seconds": policy.execution_latency_sec,
        "max_odds_age_seconds": policy.max_odds_staleness_sec,
        "forecast_count": forecast_count, "pit_eligible_forecast_count": len(forecasts),
        "excluded_forecasts": dict(excluded_pit), "event_count": len(event_ids),
        "odds_snapshot_count": len(odds), "settled_market_labels": len(results),
        "excluded_settlement_labels": excluded_labels,
        "policy_signal_count": len(signals), "signals_rejected_by_model_market_routing": rejected_by_model_routing,
        "settled_signal_count": len(scored), "pending_or_unlabelled_signal_count": label_counts.get("unlabelled_or_pending_signals", 0),
        "signals_not_before_result": label_counts.get("signal_not_before_result", 0),
        "wins": label_counts.get("wins", 0), "losses": label_counts.get("losses", 0),
        "stake_model": "flat one-unit per policy signal; no paper balance or bet-manager rows written",
        "turnover_units": len(scored), "net_profit_units": round(net_units, 6),
        "roi_per_unit": round(roi, 6) if roi is not None else None,
        "roi_percent": round(roi * 100, 4) if roi is not None else None,
        "roi_whole_match_bootstrap_ci_95": _whole_match_roi_ci(scored),
        "drawdown": _drawdown(scored),
        "replay_counts": replay["counts"],
        "signal_rows": scored,
        "writes_bets": False, "writes_bankroll": False, "writes_proposals": False,
        "limitations": [
            "Counterfactual policy replay is descriptive and is not a new future holdout.",
            "Unit stake isolates decision selection; it does not claim the production bankroll stake sizing was executed.",
            "Signals without a source-timestamped settled model-market result are excluded from realized ROI.",
            "Bet-manager validation is not invoked and no stake, proposal, bet, or ledger state is written.",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", help="Timezone-aware ISO timestamp; defaults to current UTC")
    parser.add_argument("--output", required=True)
    parser.add_argument("--query-timeout-seconds", type=int, default=20)
    args = parser.parse_args()
    cutoff = _timestamp(args.cutoff) if args.cutoff else datetime.now(timezone.utc)
    result = audit(cutoff, query_timeout_seconds=args.query_timeout_seconds)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({key: result.get(key) for key in (
        "mode", "active_model", "cutoff", "forecast_count", "pit_eligible_forecast_count",
        "event_count", "policy_signal_count", "settled_signal_count", "roi_percent", "drawdown",
    )}, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
