"""Training-compatible, point-in-time features for independent singles."""
from tennis_adapter.odds_free_features import (
    materialize_odds_free_feature_values as _materialize_odds_free_feature_values,
    materialize_odds_free_candidate_v3,
)


def _active_v2_metrics(metric):
    """Keep the active model bound to its legacy v2 metric payload."""
    return (metric or {}).get("metrics") or None


def independent_feature_vector(event_id, values, cutoff):
    """Bind inference input to the exact PIT score snapshot and v2 contract."""
    from contracts.predictions import FeatureVector
    from contracts.tennis_odds_free import ODDS_FREE_FEATURE_NAMES, ODDS_FREE_FEATURE_VERSION

    if cutoff is None or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("independent_feature_cutoff_requires_timezone")
    missing = [name for name in ODDS_FREE_FEATURE_NAMES if name not in values]
    if missing:
        raise ValueError("independent_feature_vector_incomplete:" + ",".join(missing))
    return FeatureVector(
        event_id=str(event_id),
        sport_code="tennis",
        feature_version=ODDS_FREE_FEATURE_VERSION,
        feature_cutoff_timestamp=cutoff,
        features={name: float(values[name]) for name in ODDS_FREE_FEATURE_NAMES},
    )


def match_set_feature_vector(event_id, state_values, candidate_values, cutoff):
    """Create the new contract vector without changing active v2 inputs."""
    from contracts.predictions import FeatureVector
    from contracts.tennis_odds_free import (
        MATCH_SET_FEATURE_NAMES, MATCH_SET_FEATURE_VERSION, materialize_match_set_features,
    )

    if cutoff is None or cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValueError("independent_feature_cutoff_requires_timezone")
    features = materialize_match_set_features(state_values, candidate_values)
    if tuple(features) != tuple(MATCH_SET_FEATURE_NAMES):
        raise ValueError("match_set_feature_order_mismatch")
    return FeatureVector(event_id=str(event_id), sport_code="tennis",
        feature_version=MATCH_SET_FEATURE_VERSION, feature_cutoff_timestamp=cutoff,
        features=features)


def build_live_features(session, event, snapshots, cutoff):
    """Use only observations available at the selected live score snapshot."""
    from db.models.external_tennis import TennisEventAttributeObservation
    from contracts.tennis_pit import resolve_event_attribute_observations
    from .player_metrics import load_player_metric
    from .tennis_forecast import ODDS_FREE_FEATURE_NAMES, parse_tennis_state

    if (str(event.source or '').lower() != 'fonbet' or not str(event.source_event_id or '').isdigit()
            or str(event.status or '').lower() != 'live'
            or '/' in str(event.participant_a_name or '') or '/' in str(event.participant_b_name or '')):
        raise ValueError('not_supported_live_singles')
    if not snapshots:
        raise ValueError('no_observed_match_state')
    snapshot = snapshots[-1]
    at = snapshot.observed_at
    if at is None or at > cutoff or (cutoff - at).total_seconds() > 90:
        raise ValueError('stale_or_future_match_state')
    if str(snapshot.status or '').lower() != 'live':
        raise ValueError('snapshot_not_live')
    observations = session.query(TennisEventAttributeObservation).filter(
        TennisEventAttributeObservation.event_id == event.id,
        TennisEventAttributeObservation.available_at <= at,
    ).order_by(TennisEventAttributeObservation.available_at, TennisEventAttributeObservation.id).all()
    attributes = resolve_event_attribute_observations(observations, at)
    source_observations = []
    for name, observation in attributes.items():
        source_observations.append({"kind": "event_attribute_observation", "attribute": name,
            "id": str(observation.id), "source": observation.source,
            "source_record_id": observation.source_record_id,
            "available_at": observation.available_at.isoformat(),
            "source_content_hash": observation.source_content_hash,
            "raw_object_key": observation.raw_object_key})
    if "best_of" not in attributes:
        source_observations.append({"kind": "missing_event_attribute", "attribute": "best_of",
                                   "reason": "no_confirmed_point_in_time_match_format"})
    metrics, serve, candidate_metrics = {}, {}, {}
    for side, participant_id in (('a', event.participant_a_id), ('b', event.participant_b_id)):
        metric = load_player_metric(session, participant_id, at) if participant_id else None
        candidate_metrics[side] = metric or {}
        payload = _active_v2_metrics(metric)
        metrics[side] = payload
        if metric:
            if metric.get("source_player_id"):
                source_observations.append({"kind": "confirmed_player_identity", "side": side,
                    "source": "flashscore", "source_player_id": metric["source_player_id"],
                    "available_at": metric.get("identity_available_at")})
            for key, source_kind in (("metric_snapshot_id", "player_metric_snapshot"),
                                     ("canonical_metric_snapshot_id", "canonical_metric_snapshot")):
                if metric.get(key):
                    source_observations.append({"kind": source_kind, "side": side,
                        "id": str(metric[key]), "available_at": metric.get("available_at") if key == "metric_snapshot_id"
                        else metric.get("canonical_metrics_available_at"),
                        "source_player_id": metric.get("source_player_id"),
                        "history_digest": metric.get("history_digest") if key == "metric_snapshot_id"
                        else metric.get("canonical_metrics_digest")})
            ranking = metric.get("ranking") or {}
            if ranking:
                source_observations.append({"kind": "ranking_snapshot", "side": side,
                    "source": ranking.get("source"), "source_ref": ranking.get("source_ref"),
                    "source_content_hash": ranking.get("source_content_hash"),
                    "available_at": ranking.get("available_at")})
        else:
            source_observations.append({"kind": "missing_player_metrics", "side": side,
                "participant_id": str(participant_id) if participant_id else None,
                "reason": "no_confirmed_point_in_time_player_metric"})
        source_serve = (payload or {}).get('serve') or {}
        points, won = source_serve.get('points'), source_serve.get('points_won')
        if isinstance(points, (int, float)) and isinstance(won, (int, float)) and points > 0 and 0 <= won <= points:
            serve[side] = (points, won)
    values = _materialize_odds_free_feature_values(event, snapshot, at, metrics, serve, attributes)
    surface_observation = attributes.get("surface")
    candidate = materialize_odds_free_candidate_v3(
        candidate_metrics,
        surface_observation.value_json.get("value") if surface_observation else None,
        surface_observation.available_at if surface_observation else None,
        at,
    )
    source_observations.append({
        "kind": "research_candidate_feature_vector",
        "contract_version": candidate["contract_version"],
        "available_at": candidate["feature_cutoff_timestamp"],
        "feature_names": candidate["feature_names"],
        "feature_vector": candidate["feature_vector"],
        "missingness": candidate["missingness"],
        "source_observations": candidate["source_observations"],
    })
    missing = [name for name in ODDS_FREE_FEATURE_NAMES if name not in values]
    if missing:
        raise ValueError('incomplete_state:' + ','.join(missing))
    best_of = int(values['sets_to_win'] * 2 - 1) if values['match_format_known'] else None
    state, reason = parse_tennis_state(snapshot.score_detail, snapshot.sport_state, best_of=best_of)
    if state is None:
        raise ValueError(reason or 'invalid_score')
    if values['match_format_known'] and max(values['sets_a'], values['sets_b']) >= values['sets_to_win']:
        raise ValueError('match_already_finished')
    return values, at, source_observations


def build_live_match_set_features(session, event, snapshots, cutoff):
    """Reuse the PIT v2 state resolver and attach confirmed v3 player metrics."""
    from contracts.tennis_odds_free import ODDS_FREE_CANDIDATE_FEATURE_NAMES

    state_values, observed_at, source_observations = build_live_features(
        session, event, snapshots, cutoff
    )
    candidate = next((row for row in reversed(source_observations)
        if row.get("kind") == "research_candidate_feature_vector"), None)
    if not candidate:
        raise ValueError("match_set_player_feature_provenance_missing")
    names, values = candidate.get("feature_names"), candidate.get("feature_vector")
    if (not isinstance(names, list) or not names or len(set(names)) != len(names)):
        raise ValueError("match_set_player_feature_vector_invalid")
    if isinstance(values, dict):
        if set(values) != set(names):
            raise ValueError("match_set_player_feature_vector_invalid")
        candidate_values = {name: values[name] for name in names}
    elif isinstance(values, list) and len(names) == len(values):
        candidate_values = dict(zip(names, values))
    else:
        raise ValueError("match_set_player_feature_vector_invalid")
    missing = [name for name in ODDS_FREE_CANDIDATE_FEATURE_NAMES if name not in candidate_values]
    if missing:
        raise ValueError("match_set_player_features_missing:" + ",".join(missing))
    return state_values, candidate_values, observed_at, source_observations
