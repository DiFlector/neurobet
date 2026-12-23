#!/usr/bin/env python3
"""Read-only replay of active independent-singles journal decisions."""
from __future__ import annotations

import hashlib
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from sqlalchemy import text

from db.connection import SessionLocal
from db.models.events import Event, EventStateSnapshot
from db.models.ml_registry import ModelVersion
from db.models.predictions import ModelBetJournal, TennisForecastSnapshot
from app.independent_singles_features import build_live_features
from app.independent_singles_inference import IndependentSinglesPredictor
from app.tennis_forecast import ODDS_FREE_FEATURE_NAMES
from tennis_replay_audit_contract import replay_assessment, source_time_audit, stored_input_vector


def _as_datetime(value):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, str) and value:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    else:
        return None
    return result.replace(tzinfo=timezone.utc) if result.tzinfo is None else result.astimezone(timezone.utc)


def _checkpoint_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def audit():
    generated_at = datetime.now(timezone.utc)
    report = {
        "generated_at": generated_at.isoformat(),
        "scope": "all non-shadow journal decisions for the active independent_singles_v2 tennis checkpoint",
        "read_only": True,
        "decisions": [],
    }
    with SessionLocal() as session:
        session.execute(text("SET LOCAL statement_timeout = '30s'"))
        active = (session.query(ModelVersion).filter(
            ModelVersion.sport_code == "tennis", ModelVersion.status == "ACTIVE"
        ).order_by(ModelVersion.created_at.desc()).first())
        if active is None:
            report["error"] = "no_active_tennis_model"
            return report
        path = Path(active.artifact_path)
        if not path.is_file():
            report["error"] = "active_checkpoint_missing"
            report["checkpoint_path"] = str(path)
            return report
        try:
            predictor = IndependentSinglesPredictor(path.parent)
        except Exception as exc:
            report["error"] = "active_checkpoint_load_failed"
            report["error_detail"] = type(exc).__name__
            return report
        checkpoint_sha = _checkpoint_sha256(path)
        report["active_model"] = {
            "model_name": active.model_name,
            "version_tag": active.version_tag,
            "artifact_path": str(path),
            "checkpoint_sha256_current": checkpoint_sha,
            "checkpoint_mtime_utc": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
        }
        rows = (session.query(ModelBetJournal).filter(
            ModelBetJournal.sport_code == "tennis",
            ModelBetJournal.model_name == active.model_name,
            ModelBetJournal.model_version == active.version_tag,
            ModelBetJournal.is_shadow.is_(False),
        ).order_by(ModelBetJournal.decided_at, ModelBetJournal.id).all())
        for row in rows:
            detail = row.detail if isinstance(row.detail, dict) else {}
            provenance = detail.get("decision_provenance") if isinstance(detail.get("decision_provenance"), dict) else {}
            entry = {
                "journal_id": str(row.id),
                "event_id": str(row.event_id),
                "market": row.market,
                "side": row.outcome,
                "journal_probability": float(row.model_probability),
                "decided_at": row.decided_at.isoformat() if row.decided_at else None,
                "result_status": row.result_status,
                "original_provenance_available": bool(provenance),
                "current_checkpoint_sha256": checkpoint_sha,
            }
            snapshot_at = _as_datetime(provenance.get("decision_snapshot_at") or detail.get("snapshot_at"))
            entry["replay_snapshot_at"] = snapshot_at.isoformat() if snapshot_at else None
            if snapshot_at is None:
                entry["replay_status"] = "missing_decision_snapshot_time"
                report["decisions"].append(entry)
                continue
            historical_forecast = (session.query(TennisForecastSnapshot).filter(
                TennisForecastSnapshot.event_id == row.event_id,
                TennisForecastSnapshot.model_name == active.model_name,
                TennisForecastSnapshot.model_version == active.version_tag,
                TennisForecastSnapshot.observed_at == snapshot_at,
            ).order_by(TennisForecastSnapshot.sequence_no.desc()).first())
            if historical_forecast is not None:
                forecast_json = historical_forecast.forecast_json if isinstance(historical_forecast.forecast_json, dict) else {}
                forecast_detail = forecast_json.get("data_quality_detail") if isinstance(forecast_json.get("data_quality_detail"), dict) else {}
                forecast_probabilities = forecast_json.get("probabilities") if isinstance(forecast_json.get("probabilities"), dict) else {}
                entry["historical_forecast_snapshot"] = {
                    "id": str(historical_forecast.id),
                    "observed_at": historical_forecast.observed_at.isoformat() if historical_forecast.observed_at else None,
                    "state_digest": historical_forecast.state_digest,
                    "probability_a": forecast_probabilities.get("match_a" if row.market == "match_winner" else "current_set_a"),
                    "checkpoint_sha256": forecast_detail.get("checkpoint_sha256"),
                    "model_input_vector_available": isinstance(forecast_detail.get("feature_vector"), dict),
                }
            else:
                entry["historical_forecast_snapshot"] = None
            if row.decided_at and snapshot_at > row.decided_at.astimezone(timezone.utc):
                entry["replay_status"] = "snapshot_after_decision"
                report["decisions"].append(entry)
                continue
            event = session.get(Event, row.event_id)
            if event is None:
                entry["replay_status"] = "event_missing"
                report["decisions"].append(entry)
                continue
            event_view = SimpleNamespace(
                id=event.id,
                source=event.source,
                source_event_id=event.source_event_id,
                status="live",
                participant_a_id=event.participant_a_id,
                participant_b_id=event.participant_b_id,
                participant_a_name=event.participant_a_name,
                participant_b_name=event.participant_b_name,
                metadata_json=event.metadata_json,
            )
            states = (session.query(EventStateSnapshot).filter(
                EventStateSnapshot.event_id == row.event_id,
                EventStateSnapshot.observed_at <= snapshot_at,
            ).order_by(EventStateSnapshot.observed_at.desc(), EventStateSnapshot.id.desc()).limit(1).all())
            states.reverse()
            try:
                values, feature_cutoff, sources = build_live_features(session, event_view, states, snapshot_at)
                reconstructed_vector = {name: float(values[name]) for name in ODDS_FREE_FEATURE_NAMES}
                stored_vector = stored_input_vector(provenance, ODDS_FREE_FEATURE_NAMES)
                vector_values = stored_vector or reconstructed_vector
                vector = [vector_values[name] for name in ODDS_FREE_FEATURE_NAMES]
                stored_sha = provenance.get("checkpoint_sha256")
                replay_cutoff = _as_datetime(provenance.get("feature_cutoff_timestamp")) or feature_cutoff
                cutoff_matches_reconstruction = (
                    replay_cutoff == feature_cutoff
                    if provenance.get("feature_cutoff_timestamp") else None
                )
                # Sources returned by the builder are selected as of the matched score state,
                # which can precede the forecast/journal timestamp in legacy rows.
                source_time_check = source_time_audit(sources, feature_cutoff)
                market = str(row.market or "")
                is_set = market.startswith("set_winner:")
                if is_set:
                    expected_set = int(market.split(":", 1)[1])
                    current_set = int(vector_values["sets_a"] + vector_values["sets_b"] + 1)
                    if expected_set != current_set:
                        entry["replay_status"] = "market_set_does_not_match_score"
                        entry["expected_set"] = expected_set
                        entry["replayed_set"] = current_set
                        report["decisions"].append(entry)
                        continue
                probabilities = predictor.predict([(replay_cutoff, vector)], as_of=replay_cutoff)
                probability_a = probabilities["current_set_a" if is_set else "match_a"]
                predicted_side = "player_a" if probability_a >= 0.5 else "player_b"
                selected_probability = probability_a if row.outcome == "player_a" else 1.0 - probability_a
                replay_probability = round(float(selected_probability), 4)
                assessment = replay_assessment(
                    replay_probability=replay_probability, predicted_side=predicted_side,
                    recorded_probability=row.model_probability, recorded_side=row.outcome,
                    stored_vector_available=stored_vector is not None,
                    stored_checkpoint_sha=stored_sha, current_checkpoint_sha=checkpoint_sha,
                )
                entry.update({
                    **assessment,
                    "replayed_side": predicted_side,
                    "replayed_probability": replay_probability,
                    "replayed_probability_a": round(float(probability_a), 8),
                    "feature_cutoff_timestamp": replay_cutoff.isoformat(),
                    "reconstructed_feature_cutoff_timestamp": feature_cutoff.isoformat(),
                    "feature_cutoff_matches_reconstruction": cutoff_matches_reconstruction,
                    "feature_cutoff_lag_seconds": (
                        round((replay_cutoff - feature_cutoff).total_seconds(), 6)
                        if cutoff_matches_reconstruction is False else 0.0 if cutoff_matches_reconstruction else None
                    ),
                    "model_input_vector": vector_values,
                    "reconstructed_model_input_vector": reconstructed_vector,
                    "replay_input_source": ("stored_decision_provenance" if stored_vector is not None
                                            else "reconstructed_from_point_in_time_sources"),
                    "source_observations": sources,
                    "source_time_audit": source_time_check,
                    "all_feature_sources_causal": source_time_check["all_causal"],
                })
                entry["stored_model_input_vector_available"] = stored_vector is not None
                if stored_vector is not None:
                    vector_differences = {
                        name: {
                            "stored": stored_vector[name],
                            "reconstructed": reconstructed_vector[name],
                        }
                        for name in ODDS_FREE_FEATURE_NAMES
                        if abs(stored_vector[name] - reconstructed_vector[name]) > 1e-7
                    }
                    entry["stored_vector_matches_reconstruction"] = not vector_differences
                    entry["stored_vector_reconstruction_differences"] = vector_differences
                if stored_sha:
                    entry["stored_checkpoint_matches_current"] = stored_sha == checkpoint_sha
            except Exception as exc:
                entry["replay_status"] = "replay_unavailable"
                entry["replay_error"] = type(exc).__name__
            report["decisions"].append(entry)
    counts = {}
    for entry in report["decisions"]:
        status = entry["replay_status"]
        counts[status] = counts.get(status, 0) + 1
    report["summary"] = {
        "decisions": len(report["decisions"]),
        "replay_status_counts": dict(sorted(counts.items())),
        "original_provenance_count": sum(entry["original_provenance_available"] for entry in report["decisions"]),
        "stored_model_input_vector_count": sum(entry.get("stored_model_input_vector_available", False) for entry in report["decisions"]),
        "stored_vector_matches_reconstruction_count": sum(entry.get("stored_vector_matches_reconstruction") is True for entry in report["decisions"]),
        "stored_checkpoint_matches_current_count": sum(entry.get("stored_checkpoint_matches_current") is True for entry in report["decisions"]),
        "feature_cutoff_matches_reconstruction_count": sum(entry.get("feature_cutoff_matches_reconstruction") is True for entry in report["decisions"]),
        "feature_cutoff_provenance_available_count": sum(entry.get("feature_cutoff_matches_reconstruction") is not None for entry in report["decisions"]),
        "feature_cutoff_mismatch_count": sum(entry.get("feature_cutoff_matches_reconstruction") is False for entry in report["decisions"]),
        "all_reconstructed_source_timestamps_causal_count": sum(entry.get("all_feature_sources_causal") is True for entry in report["decisions"]),
        "source_timestamp_issues": sum(len(entry.get("source_time_audit", {}).get("issues", [])) for entry in report["decisions"]),
        "exact_replay_count": sum(entry.get("exact_checkpoint_and_input") is True for entry in report["decisions"]),
        "limitations": [
            "Rows without original provenance are reconstructed from retained point-in-time source rows and the currently registered artifact.",
            "A replay match does not prove which checkpoint bytes were loaded for a legacy row when its original SHA-256 was not stored.",
            "Some legacy rows stamped feature_cutoff_timestamp at forecast/journal time rather than at the matched score snapshot; the report records both timestamps and their difference.",
            "No journal, prediction, snapshot, or bankroll row is modified.",
        ],
    }
    replayed = [entry for entry in report["decisions"] if isinstance(entry.get("model_input_vector"), dict)]
    missingness = {}
    for name in (
        "player_metrics_missing_a", "player_metrics_missing_b", "match_format_known",
        "serve_sample_weight_a", "serve_sample_weight_b", "server_unknown",
    ):
        if name == "match_format_known":
            missingness["match_format_unknown"] = sum(
                float(entry["model_input_vector"].get(name, 0.0)) == 0.0 for entry in replayed
            )
        elif name == "server_unknown":
            missingness["server_unknown"] = sum(
                float(entry["model_input_vector"].get(name, 1.0)) != 0.0 for entry in replayed
            )
        else:
            missingness[name] = sum(
                float(entry["model_input_vector"].get(name, 0.0)) != 0.0 for entry in replayed
            )
    report["reconstructed_input_diagnostics"] = {
        "vectors": len(replayed),
        "original_stored_vector_count": report["summary"]["stored_model_input_vector_count"],
        "feature_availability_counts_from_replayed_vectors": missingness,
        "interpretation": "For legacy rows without stored vectors, these counts describe a point-in-time reconstruction from retained observations, not proof of the exact input originally loaded by live inference.",
    }
    exact_vectors = [entry for entry in report["decisions"]
                     if entry.get("stored_model_input_vector_available")
                     and isinstance(entry.get("reconstructed_model_input_vector"), dict)]
    report["stored_vs_reconstructed_data_coverage"] = {
        "decisions": len(exact_vectors),
        "counts": {
            "player_metrics_available_a": {
                "stored_vector": sum(float(e["model_input_vector"].get("player_metrics_missing_a", 1.0)) == 0.0 for e in exact_vectors),
                "point_in_time_reconstruction": sum(float(e["reconstructed_model_input_vector"].get("player_metrics_missing_a", 1.0)) == 0.0 for e in exact_vectors),
            },
            "player_metrics_available_b": {
                "stored_vector": sum(float(e["model_input_vector"].get("player_metrics_missing_b", 1.0)) == 0.0 for e in exact_vectors),
                "point_in_time_reconstruction": sum(float(e["reconstructed_model_input_vector"].get("player_metrics_missing_b", 1.0)) == 0.0 for e in exact_vectors),
            },
            "serve_observed_a": {
                "stored_vector": sum(float(e["model_input_vector"].get("serve_sample_weight_a", 0.0)) > 0.0 for e in exact_vectors),
                "point_in_time_reconstruction": sum(float(e["reconstructed_model_input_vector"].get("serve_sample_weight_a", 0.0)) > 0.0 for e in exact_vectors),
            },
            "serve_observed_b": {
                "stored_vector": sum(float(e["model_input_vector"].get("serve_sample_weight_b", 0.0)) > 0.0 for e in exact_vectors),
                "point_in_time_reconstruction": sum(float(e["reconstructed_model_input_vector"].get("serve_sample_weight_b", 0.0)) > 0.0 for e in exact_vectors),
            },
        },
        "interpretation": "Stored counts are the original decision vectors; reconstruction counts use only observations whose available_at is no later than the original feature cutoff and currently admissible confirmed identities.",
    }
    candidate_rows = []
    candidate_source_counts = {}
    active_source_counts = {}
    for entry in replayed:
        candidate = next((source for source in entry.get("source_observations", [])
                          if source.get("kind") == "research_candidate_feature_vector"), None)
        if not isinstance(candidate, dict) or not isinstance(candidate.get("feature_vector"), dict):
            continue
        candidate_rows.append((entry, candidate))
        for source in candidate.get("source_observations", []):
            kind = ("canonical_metric_snapshot_available" if source.get("snapshot_id") else
                    source.get("reason") or "candidate_source_unclassified")
            candidate_source_counts[kind] = candidate_source_counts.get(kind, 0) + 1
        for source in entry.get("source_observations", []):
            kind = source.get("kind", "unknown")
            active_source_counts[kind] = active_source_counts.get(kind, 0) + 1
    def present_count(feature_name, *, expected=0.0):
        return sum(float(candidate["feature_vector"].get(feature_name, 1.0)) == expected
                   for _, candidate in candidate_rows)
    report["candidate_feature_availability"] = {
        "contract_version": "tennis_odds_free_v3_candidate",
        "decisions_with_point_in_time_reconstruction": len(candidate_rows),
        "by_feature_group": {
            "elo_overall": {side: present_count(f"elo_overall_missing_{side}")
                             for side in ("a", "b")},
            "elo_surface": {side: present_count(f"elo_surface_missing_{side}")
                             for side in ("a", "b")},
            "player_history": {
                side: {
                    "available": present_count(f"history_missing_{side}"),
                    "positive_match_count": sum(
                        float(candidate["feature_vector"].get(f"history_matches_{side}", 0.0)) > 0
                        for _, candidate in candidate_rows),
                } for side in ("a", "b")
            },
            "form_90d": {side: present_count(f"form_90d_missing_{side}")
                          for side in ("a", "b")},
            "serve": {
                side: {
                    "available": present_count(f"serve_missing_{side}"),
                    "positive_point_denominator": sum(
                        float(candidate["feature_vector"].get(f"serve_sample_points_{side}", 0.0)) > 0
                        for _, candidate in candidate_rows),
                } for side in ("a", "b")
            },
            "return": {side: present_count(f"return_missing_{side}")
                        for side in ("a", "b")},
            "ranking": {side: present_count(f"rank_missing_{side}")
                         for side in ("a", "b")},
            "surface": sum(
                float(candidate["feature_vector"].get("surface_known", 0.0)) == 1.0
                for _, candidate in candidate_rows),
            "active_v2_format_known": sum(
                float(entry.get("reconstructed_model_input_vector", {}).get("match_format_known", 0.0)) == 1.0
                for entry, _ in candidate_rows),
            "active_v2_server_known": sum(
                float(entry.get("reconstructed_model_input_vector", {}).get("server_unknown", 1.0)) == 0.0
                for entry, _ in candidate_rows),
        },
        "candidate_source_counts": dict(sorted(candidate_source_counts.items())),
        "active_source_counts": dict(sorted(active_source_counts.items())),
        "interpretation": "These candidate features are reconstructed from point-in-time sources at each retained decision cutoff. They are diagnostics only and are not inputs to the active model; a reconstructed profile is not proof that the old live process consumed it.",
    }
    report["active_v2_reconstructed_coverage"] = {
        "decisions": len(replayed),
        "counts": {
            "player_history_available_a": sum(
                float(entry["reconstructed_model_input_vector"].get("player_metrics_missing_a", 1.0)) == 0.0
                for entry in replayed),
            "player_history_available_b": sum(
                float(entry["reconstructed_model_input_vector"].get("player_metrics_missing_b", 1.0)) == 0.0
                for entry in replayed),
            "serve_denominator_positive_a": sum(
                float(entry["reconstructed_model_input_vector"].get("serve_sample_weight_a", 0.0)) > 0.0
                for entry in replayed),
            "serve_denominator_positive_b": sum(
                float(entry["reconstructed_model_input_vector"].get("serve_sample_weight_b", 0.0)) > 0.0
                for entry in replayed),
            "match_format_known": sum(
                float(entry["reconstructed_model_input_vector"].get("match_format_known", 0.0)) == 1.0
                for entry in replayed),
            "server_known": sum(
                float(entry["reconstructed_model_input_vector"].get("server_unknown", 1.0)) == 0.0
                for entry in replayed),
        },
        "interpretation": "Uses current active-v2 feature construction over retained observations, strictly as of each original score-snapshot cutoff. Stored historical inputs remain authoritative where available.",
    }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        help="Optional path for a durable JSON report; stdout then contains only its summary.")
    args = parser.parse_args()
    result = audit()
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        print(json.dumps({"output": str(args.output), "active_model": result.get("active_model"),
                          "summary": result.get("summary")}, ensure_ascii=False, sort_keys=True))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
