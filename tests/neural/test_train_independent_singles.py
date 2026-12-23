"""Regression checks for the independent singles training data contract."""
import importlib.util
import json
from pathlib import Path

import numpy as np

path = Path(__file__).resolve().parents[2] / 'scripts/research/train_independent_singles.py'
spec = importlib.util.spec_from_file_location('independent_singles_training', path)
training = importlib.util.module_from_spec(spec)
spec.loader.exec_module(training)


def _example(target, event, snapshot, observed, available, label, games):
    values = [0.0] * len(training.FEATURES)
    values[16] = games
    return {
        'target': target, 'status': 'accepted', 'feature_pit_certified': True,
        'feature_contract': 'tennis_odds_free_v2', 'feature_names': list(training.FEATURES),
        'feature_values': values, 'label': label,
        'snapshot_observed_at': observed, 'label_available_at': available,
        'provenance': {'fonbet_event_id': event, 'fonbet_source_event_id': '123', 'snapshot_id': snapshot},
    }


def test_labels_prefix_and_result_timing(tmp_path):
    rows = [
        _example('match', 'e', 's0', '2026-01-01T12:00:00+00:00', '2026-01-01T15:00:00+00:00', 0, 0),
        _example('set', 'e', 's1', '2026-01-01T12:01:00+00:00', '2026-01-01T14:00:00+00:00', 1, 1),
        _example('set', 'e', 's2', '2026-01-01T12:02:00+00:00', '2026-01-01T14:00:00+00:00', 1, 2),
        _example('set', 'e', 'bad', '2026-01-01T14:01:00+00:00', '2026-01-01T14:00:00+00:00', 1, 3),
    ]
    source = tmp_path / 'examples.jsonl'
    source.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    samples, _, counts, digest = training.load(source, 32)
    assert len(digest) == 64
    assert counts['label_known_at_snapshot'] == 1
    assert [r['labels'][0] for r in samples] == [1, 1, 1]
    assert np.isnan(samples[0]['labels'][1])
    assert [r['labels'][1] for r in samples[1:]] == [0, 0]
    assert [len(r['seq']) for r in samples] == [1, 2, 3]
    assert samples[1]['seq'][-1, 2] == 1
    assert samples[2]['seq'][-1, 2] == 2


def test_late_labels_not_in_fold_training():
    def row(event, label, available):
        x = np.zeros(len(training.FEATURES), dtype=np.float32)
        return {'event': event, 'x': x, 'labels': [label, label], 'available': [available, available]}
    rows = [row('a', 0, 2), row('b', 1, 20)]
    assert training.fit_tabular('lr', rows, cutoff=10, seed=42) == [None, None]
    assert all(model is not None for model in training.fit_tabular('lr', rows, cutoff=20, seed=42))


def test_match_balanced_weights():
    w = training.weights(['one', 'one', 'two'])
    assert w[0] + w[1] == w[2]


def test_formal_freeze_binds_selection_policy_and_pipeline_sources():
    manifest, digest = training.match_set_source_manifest()
    assert len(manifest) == len(training.MATCH_SET_SOURCE_FILES)
    assert all(len(value) == 64 for value in manifest.values())
    assert len(digest) == 64
    assert training.MATCH_SET_SELECTION_POLICY['future_holdout_min_unique_matches_per_target'] == 200


def test_formal_feature_ablation_separates_availability_surface_serve_return_and_ranking():
    features = training.MATCH_SET_FEATURE_NAMES
    groups = training.match_set_feature_groups(features)
    names = {group: {features[index] for index in indices}
             for group, indices in groups.items()}

    assert {'history_missing_a', 'history_matches_a', 'serve_sample_points_a'} <= names['availability']
    assert 'history_missing_a' not in names['core']
    assert {'elo_surface_diff', 'surface_hard'} <= names['plus_surface']
    assert {'serve_adjusted_rate_a', 'return_adjusted_rate_b'} <= names['plus_serve_return']
    assert 'rank_a' in names['plus_ranking']
    assert not any(name.startswith('serve_') for name in names['plus_surface'])
    assert not any(name.startswith('rank_') for name in names['plus_serve_return'])
    assert names['full'] == set(features)


def test_formal_match_set_mode_uses_59_field_contract_and_keeps_holdout_sealed(tmp_path):
    from types import SimpleNamespace

    rows = []
    for index in range(80):
        observed = f'2026-01-{1 + index // 24:02d}T{index % 24:02d}:00:00+00:00'
        for target, suffix in (('match', 'm'), ('set', 's')):
            rows.append({
                'target': target, 'status': 'accepted', 'feature_pit_certified': True,
                'feature_contract': training.MATCH_SET_FEATURE_VERSION,
                'feature_names': list(training.MATCH_SET_FEATURE_NAMES),
                'feature_values': [0.0] * len(training.MATCH_SET_FEATURE_NAMES),
                'label': index % 2, 'snapshot_observed_at': observed,
                'label_available_at': '2026-02-01T00:00:00+00:00',
                'provenance': {'fonbet_event_id': f'event-{index}',
                    'fonbet_source_event_id': '123', 'snapshot_id': f'{index}-{suffix}'},
            })
    source = tmp_path / 'match_set.jsonl'
    source.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    output = tmp_path / 'formal'
    result = training.run_formal_match_set(SimpleNamespace(input=str(source), output=str(output)))
    assert result['status'] == 'blocked'
    assert result['feature_contract'] == training.MATCH_SET_FEATURE_VERSION
    assert result['split']['future_holdout'] == 'not opened; starts after frozen checkpoint'
    assert len(result['folds']) == 4
    assert not (output / 'winner.joblib').exists()
    assert 'development_windows_or_calibration_below_minimum' in result['reasons']


def test_research_training_completes_on_chronological_fixture(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    import sys

    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for index in range(80):
        timestamp = start + timedelta(hours=index)
        event = f'event-{index:03d}'
        for target, suffix, minutes, games in [('match', 'm', 0, 0), ('set', 's', 10, 1)]:
            rows.append(_example(target, event, event + suffix,
                                 (timestamp + timedelta(minutes=minutes)).isoformat(),
                                 (timestamp + timedelta(minutes=30)).isoformat(),
                                 index % 2, games))
    source = tmp_path / 'examples.jsonl'
    source.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    output = tmp_path / 'result'
    monkeypatch.setattr(sys, 'argv', ['trainer', '--input', str(source), '--output', str(output), '--gru-epochs', '1'])
    training.main()
    result = json.loads((output / 'report.json').read_text())
    assert result['status'] == 'complete'
    assert result['split']['holdout'] == 16
    assert set(result['candidates']) == {'lr', 'gb', 'gru'}
    assert all(len(candidate['development_folds']) == 4 for candidate in result['candidates'].values())
    assert all(result['holdout'][target]['matches'] == 16 for target in training.TARGETS)
    assert (output / 'winner.joblib').exists() or (output / 'winner_gru.pt').exists()
