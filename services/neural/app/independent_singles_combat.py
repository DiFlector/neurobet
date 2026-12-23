"""Adapter from the odds-free singles checkpoint to the existing decision gates."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import uuid

from contracts import MLPrediction, OutcomePrediction
from contracts.tennis_odds_free import MATCH_SET_FEATURE_NAMES, MATCH_SET_FEATURE_VERSION
from .commit import MIN_COMMIT_EDGE
from .independent_singles_inference import IndependentSinglesPredictor
from .tennis_forecast import (
    ODDS_FREE_FEATURE_NAMES,
    ODDS_FREE_FEATURE_NAMES_V1,
    ODDS_FREE_FEATURE_VERSION,
)


def _checkpoint_feature_names(checkpoint_data):
    names = (checkpoint_data or {}).get('feature_names')
    if names:
        return tuple(names)
    # Legacy v1/v2 artifacts predate feature_names in some persisted registry
    # rows. Their versioned contracts have a stable, known input order. New
    # match/set checkpoints must always carry their explicit ordered schema.
    contract = (checkpoint_data or {}).get('feature_schema_version')
    if contract == 'tennis_odds_free_v2':
        return tuple(ODDS_FREE_FEATURE_NAMES)
    if contract == 'tennis_odds_free_v1':
        return tuple(ODDS_FREE_FEATURE_NAMES_V1)
    raise ValueError('independent_checkpoint_feature_names_missing')


class IndependentSinglesCombatPredictor:
    def __init__(self, checkpoint_path):
        self.checkpoint_path = checkpoint_path
        self.model = IndependentSinglesPredictor(Path(checkpoint_path).parent)
        digest = hashlib.sha256()
        with open(checkpoint_path, 'rb') as checkpoint:
            for chunk in iter(lambda: checkpoint.read(1024 * 1024), b''):
                digest.update(chunk)
        self.checkpoint_sha256 = digest.hexdigest()
        is_match_set = self.model.feature_names == tuple(MATCH_SET_FEATURE_NAMES)
        feature_names = self.model.feature_names
        payload = self.model.payload
        self.checkpoint_data = {
            'kind': 'independent_singles_match_set_v1' if is_match_set else 'independent_singles_v2',
            'model_name': payload.get('model_name', 'tennis_independent_match_set' if is_match_set else 'tennis_independent_singles'),
            'version_tag': payload.get('version_tag', 'unregistered'),
            'checkpoint_frozen_at': payload.get('checkpoint_frozen_at'),
            'active_control': payload.get('active_control'),
            'feature_names': list(feature_names),
            'feature_schema_version': MATCH_SET_FEATURE_VERSION if is_match_set else ODDS_FREE_FEATURE_VERSION,
            'checkpoint_sha256': self.checkpoint_sha256,
            'selection_policy_sha256': payload.get('selection_policy_sha256'),
            'pipeline_source_manifest_sha256': payload.get('pipeline_source_manifest_sha256'),
            'supported_markets': ['match_winner', 'set_winner'],
        }

    def predict(self, feature_vector, odds_a=None, odds_b=None, min_edge_threshold=MIN_COMMIT_EDGE,
                is_shadow=False, peer_probabilities=None, segment_reliability=None):
        del peer_probabilities, segment_reliability
        features = feature_vector.features or {}
        feature_names = self.checkpoint_data['feature_names']
        missing = [name for name in feature_names if name not in features]
        if missing:
            raise ValueError('independent_features_missing:' + ','.join(missing))
        if not odds_a or not odds_b or float(odds_a) <= 1 or float(odds_b) <= 1:
            raise ValueError('two_sided_odds_required')
        moment = feature_vector.feature_cutoff_timestamp or datetime.now(timezone.utc)
        probabilities = self.model.predict([(moment, [features[name] for name in feature_names])], as_of=moment)
        is_set = float(features.get('market_is_set', 0)) == 1.0
        probability_a = probabilities['current_set_a' if is_set else 'match_a']
        prices = (float(odds_a), float(odds_b))
        outcomes = []
        for side, probability, odds in (('player_a', probability_a, prices[0]),
                                        ('player_b', 1.0 - probability_a, prices[1])):
            edge = probability * odds - 1.0
            outcomes.append(OutcomePrediction(outcome=side, model_probability=round(probability, 4),
                bookmaker_odds=odds, fair_odds=max(1.01, round(1.0 / max(probability, .001), 2)),
                edge=round(edge, 4), expected_value=round(edge, 4),
                confidence=round(min(1.0, abs(probability - .5) * 2), 4)))
        # The model's preferred side is the one with the higher predicted
        # probability. Odds can decide whether that pick is worth placing, but
        # must not reverse the model's predicted winner.
        selected = max(outcomes, key=lambda outcome: outcome.model_probability)
        has_edge = selected.edge >= min_edge_threshold
        return MLPrediction(prediction_id='pred_' + uuid.uuid4().hex[:12],
            event_id=feature_vector.event_id, sport_code='tennis',
            model_version=self.checkpoint_data['version_tag'],
            market='set_winner' if is_set else 'match_winner', outcomes=outcomes,
            best_outcome=selected.outcome if has_edge else None,
            has_positive_edge=has_edge, is_shadow=is_shadow)


def independent_forecast_provenance(predictor, features, observed_at, source_observations=None,
                                   source_state=None):
    """Bind an odds-free forecast to its ordered inputs, artifact, and causal sources."""
    feature_names = _checkpoint_feature_names(predictor.checkpoint_data)
    vector = [float(features[name]) for name in feature_names]
    source_observations = list(source_observations or ())
    if source_state is not None:
        source_observations.append({
            'kind': 'event_state_snapshot',
            'id': str(source_state.id),
            'available_at': source_state.observed_at.isoformat() if source_state.observed_at else None,
            'status': source_state.status,
            'raw_hash': source_state.raw_hash,
            'raw_object_key': source_state.raw_object_key,
        })
    cutoff = observed_at if observed_at.tzinfo else observed_at.replace(tzinfo=timezone.utc)
    for source in source_observations:
        raw_available_at = source.get('available_at')
        if not raw_available_at:
            continue
        available_at = datetime.fromisoformat(str(raw_available_at).replace('Z', '+00:00'))
        if available_at.tzinfo is None:
            available_at = available_at.replace(tzinfo=timezone.utc)
        if available_at.astimezone(timezone.utc) > cutoff.astimezone(timezone.utc):
            raise ValueError('forecast_source_after_feature_cutoff')
    return {
        'provenance_version': 'independent-forecast-input-v1',
        'feature_cutoff_timestamp': cutoff.astimezone(timezone.utc).isoformat(),
        'feature_contract_version': predictor.checkpoint_data['feature_schema_version'],
        'model_name': predictor.checkpoint_data.get('model_name'),
        'model_version': predictor.checkpoint_data.get('version_tag'),
        'checkpoint_path': str(predictor.checkpoint_path),
        'checkpoint_sha256': predictor.checkpoint_sha256,
        'selection_policy_sha256': predictor.checkpoint_data.get('selection_policy_sha256'),
        'pipeline_source_manifest_sha256': predictor.checkpoint_data.get('pipeline_source_manifest_sha256'),
        'feature_names': list(feature_names),
        'feature_vector': {name: value for name, value in zip(feature_names, vector)},
        'source_observations': source_observations,
    }


def persist_independent_forecast(session, event, predictor, features, observed_at,
                                 source_observations=None, source_state=None):
    """Persist only this model's timestamped probabilities for the graph."""
    import hashlib
    import json
    from db.models.predictions import TennisForecastSnapshot
    from contracts.predictions import TennisForecast
    from sqlalchemy import text

    vector = [float(features[name]) for name in predictor.checkpoint_data['feature_names']]
    provenance = independent_forecast_provenance(
        predictor, features, observed_at, source_observations, source_state
    )
    probabilities = predictor.model.predict([(observed_at, vector)], as_of=observed_at)
    state = {name: features[name] for name in ('sets_a', 'sets_b', 'games_a', 'games_b', 'points_a', 'points_b')}
    state['sets_to_win'] = int(features['sets_to_win']) if features['match_format_known'] else None
    state['server'] = 'a' if features['server_a'] else 'b' if features['server_b'] else None
    state['tiebreak'] = bool(features['is_tiebreak'])
    version = predictor.checkpoint_data['version_tag']
    name = predictor.checkpoint_data['model_name']
    # Bind a forecast to the source snapshot timestamp as well as its values.
    # Reusing the same score/point vector on a new live poll is still a fresh
    # inference for freshness gating and the dashboard; a state-only digest
    # leaves the displayed forecast aging past the 90-second live limit.
    fingerprint = hashlib.sha256(json.dumps(
        {'features': vector, 'probabilities': probabilities,
         'observed_at': observed_at.isoformat(), 'provenance': provenance}, sort_keys=True,
    ).encode()).hexdigest()
    # Forecast snapshots are derived from immutable PIT state rows. Serialize
    # only sequence allocation for this event/model; locking the live Event
    # row here blocks the ingest writer for the rest of the neural batch.
    session.execute(text(
        "SELECT pg_advisory_xact_lock(hashtext(:scope), hashtext(:event_key))"
    ), {"scope": f"tennis_forecast:{name}:{version}", "event_key": str(event.id)})
    previous = session.query(TennisForecastSnapshot).filter_by(event_id=event.id, model_name=name,
        model_version=version).order_by(TennisForecastSnapshot.sequence_no.desc()).first()
    if previous and previous.state_digest == fingerprint:
        return 0
    forecast_id = uuid.uuid4()
    value = {'model_name': name, 'model_version': version, 'state': state,
             'probabilities': probabilities, 'calibration_version': 'sigmoid_v1',
             'data_quality_detail': provenance,
             'scenarios': {'next_3_points': [], 'next_2_games': []},
             'data_quality': max(0., min(1., float(event.quality_score or 0) / 100.)),
             'reasons': [], 'forecast_available': True}
    packet = TennisForecast.from_forecast(str(event.id), value, observed_at,
        predictor.checkpoint_data['feature_schema_version'], str(forecast_id))
    session.add(TennisForecastSnapshot(id=forecast_id, event_id=event.id, model_name=name,
        model_version=version, feature_version=predictor.checkpoint_data['feature_schema_version'],
        sequence_no=previous.sequence_no + 1 if previous else 1,
        observed_at=observed_at, state_digest=fingerprint, forecast_json=packet.model_dump(mode='json')))
    return 1
