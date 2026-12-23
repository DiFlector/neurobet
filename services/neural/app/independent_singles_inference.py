"""Inference for the standalone two-target tennis research experiment.

Callers must provide the same as-of feature vector used during training. This
module does not register models, write forecasts, or submit betting decisions.
"""
from __future__ import annotations

from datetime import datetime
import math
from pathlib import Path

import joblib
import numpy as np

from contracts.tennis_odds_free import MATCH_SET_FEATURE_NAMES, ODDS_FREE_FEATURE_NAMES

STATIC = tuple(range(14)) + (24, 25)
STATE = tuple(range(14, 24))
TARGETS = ('match', 'set')


def _state_indices(feature_names):
    names = tuple(feature_names)
    if names == tuple(MATCH_SET_FEATURE_NAMES):
        return tuple(range(12))
    if names == tuple(ODDS_FREE_FEATURE_NAMES):
        return tuple(range(14, 24))
    raise ValueError('independent_singles_checkpoint_contract_mismatch')


def enforce_score_consistency(match_probability, set_probability, vector, feature_names=ODDS_FREE_FEATURE_NAMES):
    """Project match probability onto bounds implied by the current set score."""
    values = dict(zip(feature_names, vector))
    if not values.get('match_format_known') or values.get('sets_to_win') not in (2, 3):
        return float(match_probability), float(set_probability)
    needed = int(values['sets_to_win'])
    a_decides = int(values['sets_a']) == needed - 1
    b_decides = int(values['sets_b']) == needed - 1
    if a_decides and b_decides:
        match_probability = set_probability
    elif a_decides:
        match_probability = max(match_probability, set_probability)
    elif b_decides:
        match_probability = min(match_probability, set_probability)
    return float(match_probability), float(set_probability)


def sequence_from_history(history, feature_names=ODDS_FREE_FEATURE_NAMES):
    """Convert chronological (timestamp, feature vector) pairs into a causal prefix."""
    states = []
    previous_timestamp = None
    last_seen_at = None
    previous_signature = None
    for timestamp, values in history:
        if not isinstance(timestamp, datetime) or timestamp.tzinfo is None:
            raise ValueError('timestamp_requires_timezone')
        if last_seen_at is not None and timestamp < last_seen_at:
            raise ValueError('history_not_chronological')
        last_seen_at = timestamp
        vector = np.asarray(values, dtype=np.float32)
        if vector.shape != (len(feature_names),) or not np.isfinite(vector).all():
            raise ValueError('invalid_feature_vector')
        indices = _state_indices(feature_names)
        signature = vector[list(indices)].tobytes()
        if signature == previous_signature:
            continue
        delta = 0.0 if previous_timestamp is None else max(0.0, (timestamp - previous_timestamp).total_seconds())
        states.append(np.r_[vector[list(indices)], np.float32(math.log1p(delta)), np.float32(0)].astype(np.float32))
        previous_signature = signature
        previous_timestamp = timestamp
    if not states:
        raise ValueError('empty_history')
    return np.stack(states[-64:])


class IndependentSinglesPredictor:
    """Read an explicitly selected offline checkpoint and predict both targets."""

    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.model = None
        self.calibrators = None
        if (self.directory / 'winner.joblib').exists():
            payload = joblib.load(self.directory / 'winner.joblib')
            self._check_contract(payload)
            self.payload = payload
            self.feature_names = tuple(payload['feature_names'])
            self.state_indices = _state_indices(self.feature_names)
            self.model = payload['models']
            self.calibrators = payload['calibrators']
            if len(self.model) != 2 or any(model is None for model in self.model):
                raise ValueError('candidate_targets_incomplete')
            self.kind = 'tabular'
        elif (self.directory / 'winner_gru.pt').exists():
            import torch
            from torch import nn

            class Network(nn.Module):
                def __init__(self):
                    super().__init__()
                    self.rnn = nn.GRU(12, 64, batch_first=True)
                    self.head = nn.Linear(64 + len(STATIC), 2)

                def forward(self, x, sequence, lengths):
                    packed = nn.utils.rnn.pack_padded_sequence(sequence, lengths.cpu(), batch_first=True, enforce_sorted=False)
                    _, hidden = self.rnn(packed)
                    return self.head(torch.cat([x, hidden[-1]], dim=1))

            payload = torch.load(self.directory / 'winner_gru.pt', map_location='cpu', weights_only=False)
            self._check_contract(payload)
            if tuple(payload['feature_names']) == tuple(MATCH_SET_FEATURE_NAMES):
                raise ValueError('match_set_gru_checkpoint_not_supported')
            self.payload = payload
            self.feature_names = tuple(payload['feature_names'])
            self.state_indices = _state_indices(self.feature_names)
            self.model = Network()
            self.model.load_state_dict(payload['state_dict'])
            self.model.eval()
            self.mean = np.asarray(payload['mean'], dtype=np.float32)
            self.scale = np.asarray(payload['scale'], dtype=np.float32)
            self.calibrators = joblib.load(self.directory / 'calibrators.joblib')
            self.kind = 'gru'
        else:
            raise FileNotFoundError('independent_singles_checkpoint_not_found')
        if len(self.calibrators) != 2:
            raise ValueError('calibrator_count_mismatch')

    @staticmethod
    def _check_contract(payload):
        if tuple(payload.get('feature_names', ())) not in (tuple(ODDS_FREE_FEATURE_NAMES), tuple(MATCH_SET_FEATURE_NAMES)) or tuple(payload.get('targets', ())) != TARGETS:
            raise ValueError('independent_singles_checkpoint_contract_mismatch')

    def predict(self, history, *, as_of: datetime):
        if not isinstance(as_of, datetime) or as_of.tzinfo is None:
            raise ValueError('as_of_requires_timezone')
        history = list(history)
        if any(not isinstance(timestamp, datetime) or timestamp.tzinfo is None for timestamp, _ in history):
            raise ValueError('timestamp_requires_timezone')
        history = [(timestamp, values) for timestamp, values in history if timestamp <= as_of]
        sequence = sequence_from_history(history, self.feature_names)
        vector = None
        previous_signature = None
        for _, values in history:
            candidate = np.asarray(values, dtype=np.float32)
            signature = candidate[list(_state_indices(self.feature_names))].tobytes()
            if signature != previous_signature:
                vector = candidate
                previous_signature = signature
        values = dict(zip(self.feature_names, vector))
        if values.get('match_format_known') and values.get('sets_to_win', 0) > 0 and max(values.get('sets_a', 0), values.get('sets_b', 0)) >= values['sets_to_win']:
            raise ValueError('match_already_finished')
        if self.kind == 'tabular':
            names = tuple(self.payload.get('selected_feature_names') or self.feature_names)
            model_vector = np.asarray([values[name] for name in names], dtype=np.float32)
            probabilities = np.asarray([model.predict_proba(model_vector[None, :])[0, 1] for model in self.model])
        else:
            import torch
            x = torch.tensor(((vector[list(STATIC)] - self.mean) / self.scale)[None, :], dtype=torch.float32)
            with torch.no_grad():
                logits = self.model(x, torch.tensor(sequence[None, :, :]), torch.tensor([len(sequence)]))
                probabilities = torch.sigmoid(logits).numpy()[0]
        result = {}
        for target, probability, calibrator in zip(TARGETS, probabilities, self.calibrators):
            if not np.isfinite(probability):
                raise ValueError('invalid_model_probability')
            p = float(np.clip(probability, 1e-6, 1 - 1e-6))
            if calibrator is not None:
                p = float(calibrator.predict_proba([[math.log(p / (1 - p))]])[0, 1])
            result[target] = p
        match_probability, set_probability = enforce_score_consistency(
            result['match'], result['set'], vector, self.feature_names
        )
        return {'match_a': match_probability, 'current_set_a': set_probability}
