#!/usr/bin/env python3
"""Offline odds-free singles research, consuming previously validated JSONL rows.

This experiment does not certify admission, register a model, or alter live decisions.
Input target labels encode Fonbet side A as 0; outputs predict side A as 1.
"""
from __future__ import annotations
import argparse, collections, hashlib, json, math, os, random, time
from datetime import datetime, timezone
from pathlib import Path
import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import brier_score_loss, log_loss

from contracts.tennis_odds_free import (
    MATCH_SET_FEATURE_NAMES, MATCH_SET_STATE_FEATURE_NAMES, MATCH_SET_FEATURE_VERSION,
    ODDS_FREE_FEATURE_NAMES,
)

FEATURES = tuple(ODDS_FREE_FEATURE_NAMES)
TARGETS = ('match','set')
STATIC = list(range(14))+[24,25]
STATE = list(range(14,24))

MATCH_SET_SELECTION_POLICY = {
    'protocol_version': 'tennis_independent_match_set_selection_v1',
    'seed': 42,
    'training_min_unique_matches_per_target': 500,
    'validation_windows': 4,
    'validation_min_unique_matches_per_target': 100,
    'calibration_min_unique_matches_per_target': 100,
    'whole_match_temporal_split': True,
    'exclude_labels_after_validation_start': True,
    'max_states_per_match': 12,
    'equal_total_match_weight': True,
    'winner': 'mean_match_weighted_brier_both_targets_four_windows',
    'tie_break': 'prefer_lr_then_feature_group_order',
    'calibration': 'sigmoid_on_separate_latest_temporal_block',
    'future_holdout_min_unique_matches_per_target': 200,
    'future_holdout_min_shadow_days': 7,
    'future_holdout_min_paired_snapshots': 100,
}

MATCH_SET_SOURCE_FILES = (
    'scripts/research/train_independent_singles.py',
    'scripts/research/build_match_set_training_examples.py',
    'packages/contracts/src/contracts/tennis_odds_free.py',
    'sports/tennis/src/tennis_adapter/odds_free_features.py',
    'sports/tennis/src/tennis_adapter/score_transitions.py',
    'services/neural/app/main.py',
    'services/neural/app/independent_singles_features.py',
    'services/neural/app/independent_singles_inference.py',
    'services/neural/app/independent_singles_combat.py',
    'services/backend/app/main.py',
    'services/backend/app/match_set_release_metrics.py',
)


def match_set_source_manifest():
    repo = Path(__file__).resolve().parents[2]
    sources = {}
    for relative in MATCH_SET_SOURCE_FILES:
        path = repo / relative
        if not path.is_file():
            raise FileNotFoundError(f'match_set_pipeline_source_missing:{relative}')
        sources[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    encoded = json.dumps(sources, sort_keys=True, separators=(',', ':')).encode()
    return sources, hashlib.sha256(encoded).hexdigest()

def epoch(value):
    return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp() if value else None

def load(path, limit_per_match, features=FEATURES, feature_contract='tennis_odds_free_v2'):
    events = collections.defaultdict(dict)
    matches = {}
    counts = collections.Counter()
    digest = hashlib.sha256()
    state_indices = tuple(range(12)) if tuple(features) == tuple(MATCH_SET_FEATURE_NAMES) else tuple(range(14,24))
    with open(path,'rb') as stream:
        for line in stream:
            digest.update(line)
            row=json.loads(line)
            target=row.get('target')
            if target not in TARGETS: continue
            if row.get('status')!='accepted' or row.get('feature_pit_certified') is not True or row.get('feature_contract')!=feature_contract or tuple(row.get('feature_names') or ())!=features:
                counts['invalid_features']+=1; continue
            p=row.get('provenance') or {}; event=p.get('fonbet_event_id'); sid=p.get('snapshot_id'); source=p.get('fonbet_source_event_id'); at=epoch(row.get('snapshot_observed_at')); available=epoch(row.get('label_available_at')); label=row.get('label'); x=row.get('feature_values')
            if not event or not sid or not str(source or '').isdigit() or at is None or available is None or label not in (0,1) or not isinstance(x,list) or len(x)!=len(features) or not all(isinstance(v,(int,float)) and math.isfinite(v) for v in x):
                counts['missing_or_invalid']+=1; continue
            if at >= available:
                counts['label_known_at_snapshot']+=1; continue
            candidate=(1-int(label),available)
            if target=='match':
                prev=matches.get(event)
                if prev and prev[0]!=candidate[0]:
                    counts['conflicting_match_label']+=1; matches[event]=(-1,max(prev[1],available))
                else: matches[event]=candidate
            e=events[event]; key=(at,sid)
            if key not in e: e[key]=[np.asarray(x,dtype=np.float32),None,None]
            elif not np.array_equal(e[key][0],np.asarray(x,dtype=np.float32)):
                counts['conflicting_features']+=1; e[key][0]=None; continue
            index=1 if target=='match' else 2
            old=e[key][index]
            if old and old[0]!=candidate[0]: e[key][index]=(-1,max(old[1],available)); counts['conflicting_labels']+=1
            elif old is None or candidate[1]<old[1]: e[key][index]=candidate
            counts['read_'+target]+=1
    records=[]; event_times={}
    for event, states in events.items():
        ordered=sorted(states.items()); distinct=[]; last=None
        for (at,sid),(x,_,setlabel) in ordered:
            if x is None: continue
            signature=x[list(state_indices)].tobytes()
            if signature==last: continue
            last=signature
            matchlabel=matches.get(event)
            if matchlabel and (matchlabel[0]<0 or at>=matchlabel[1]): matchlabel=None
            if setlabel and (setlabel[0]<0 or at>=setlabel[1]): setlabel=None
            if not (matchlabel or setlabel): continue
            distinct.append((at,sid,x,matchlabel,setlabel))
        if not distinct: continue
        # Sample evenly by time order, with the first and last states retained.
        selected=np.unique(np.linspace(0,len(distinct)-1,min(len(distinct),limit_per_match),dtype=int))
        event_times[event]=distinct[0][0]
        # Prefixes use every retained distinct state, never states after this row.
        seq=[]; prev=None; selected_set=set(selected.tolist())
        for i,(at,sid,x,ml,sl) in enumerate(distinct):
            delta=0 if prev is None else max(0,at-prev); prev=at
            seq.append(np.r_[x[list(state_indices)],np.float32(math.log1p(delta)),np.float32(0)].astype(np.float32))
            if i not in selected_set: continue
            records.append({'event':event,'at':at,'snapshot':sid,'x':x,'labels':[ml[0] if ml else np.nan,sl[0] if sl else np.nan], 'available':[ml[1] if ml else np.inf,sl[1] if sl else np.inf], 'seq':np.asarray(seq[-64:],dtype=np.float32)})
        counts['distinct_states']+=len(distinct); counts['selected_states']+=len(selected)
    records.sort(key=lambda r:(event_times[r['event']],r['event'],r['at'],r['snapshot']))
    return records,event_times,dict(counts),digest.hexdigest()

def weights(events):
    c=collections.Counter(events); w=np.asarray([1.0/c[e] for e in events],dtype=float)
    return w*(len(w)/w.sum())

def metrics(rows, pred, target, cutoff=None):
    chosen=[i for i,r in enumerate(rows) if np.isfinite(r['labels'][target]) and (cutoff is None or r['available'][target]<=cutoff)]
    if not chosen: return {'rows':0,'matches':0}
    y=np.asarray([rows[i]['labels'][target] for i in chosen]); p=np.clip(np.asarray(pred)[chosen],1e-6,1-1e-6); ev=[rows[i]['event'] for i in chosen]; w=weights(ev)
    return {'rows':len(y),'matches':len(set(ev)),'class_a_win_rows':int(sum(y)),'brier':float(brier_score_loss(y,p,sample_weight=w)),'log_loss':float(log_loss(y,p,sample_weight=w,labels=[0,1]))}

def coverage(rows, target, cutoff):
    selected=[r for r in rows if np.isfinite(r['labels'][target]) and r['available'][target]<=cutoff]
    return {'rows':len(selected), 'matches':len({r['event'] for r in selected}),
            'class_a_win_rows':int(sum(r['labels'][target] for r in selected))}

def match_set_feature_groups(features):
    """Return development-only ablations that isolate each player-data family."""
    names = tuple(features)
    state = set(MATCH_SET_STATE_FEATURE_NAMES)
    core = state | {
        name for name in names
        if name in {"elo_overall_a", "elo_overall_b", "elo_overall_diff",
                    "form_90d_wins_a", "form_90d_wins_b"}
    }
    availability = {
        name for name in names
        if ("_missing_" in name or name.endswith(("_missing_a", "_missing_b"))
            or "_matches_" in name or "_sample_points_" in name
            or name == "surface_known")
    }
    surface = {name for name in names if name.startswith(("elo_surface_", "surface_form_", "surface_"))}
    serve_return = {name for name in names if name.startswith(("serve_", "return_"))}
    ranking = {name for name in names if name.startswith("rank_")}
    groups = {
        "core": core,
        "availability": core | availability,
        "plus_surface": core | surface,
        "plus_serve_return": core | serve_return,
        "plus_ranking": core | ranking,
        "full": set(names),
    }
    if any(not group or not group <= set(names) for group in groups.values()):
        raise ValueError("invalid_match_set_feature_ablation")
    return {group: [index for index, name in enumerate(names) if name in selected]
            for group, selected in groups.items()}

def stage(x):
    games=x[16]+x[17]
    return 'early' if games<4 else ('middle' if games<8 else 'late')

def fit_tabular(method,rows,cutoff,seed,feature_indices=None):
    result=[]
    for j in range(2):
        data=[r for r in rows if np.isfinite(r['labels'][j]) and r['available'][j]<=cutoff]
        y=np.asarray([r['labels'][j] for r in data],dtype=int)
        if len(set(y))<2: result.append(None); continue
        X=np.stack([r['x'][feature_indices] if feature_indices is not None else r['x'] for r in data]); w=weights([r['event'] for r in data])
        if method=='lr':
            m=Pipeline([('scale',StandardScaler()),('model',LogisticRegression(C=1.,max_iter=1000,random_state=seed))]); m.fit(X,y,model__sample_weight=w)
        else:
            m=HistGradientBoostingClassifier(learning_rate=.05,max_iter=80,max_leaf_nodes=15,l2_regularization=1.,random_state=seed,early_stopping=False); m.fit(X,y,sample_weight=w)
        result.append(m)
    return result

def predict_tabular(models,rows,feature_indices=None):
    X=np.stack([r['x'][feature_indices] if feature_indices is not None else r['x'] for r in rows]); return np.column_stack([m.predict_proba(X)[:,1] if m else np.full(len(rows),np.nan) for m in models])


def run_formal_match_set(args):
    """Train only after the match/set development and calibration gates pass."""
    features = tuple(MATCH_SET_FEATURE_NAMES)
    records, event_times, counts, input_digest = load(
        args.input, 12, features, MATCH_SET_FEATURE_VERSION
    )
    events = sorted(event_times, key=lambda event: (event_times[event], event))
    byevent = collections.defaultdict(list)
    for row in records:
        byevent[row['event']].append(row)
    take = lambda ids: [row for event in ids for row in byevent[event]]
    split_at = int(len(events) * .8)
    development, calibration_ids = events[:split_at], events[split_at:]
    calibration = take(calibration_ids)
    report = {
        'kind': 'formal_match_set_training', 'status': 'blocked',
        'feature_contract': MATCH_SET_FEATURE_VERSION,
        'feature_names': list(features), 'target_names': list(TARGETS),
        'input': args.input, 'input_sha256': input_digest,
        'seed': 42, 'sampling': 'deduplicated state; at most 12 evenly spaced snapshots per match; equal match weights',
        'counts': counts, 'unique_matches': len(events),
        'split': {'development_matches': len(development), 'calibration_matches': len(calibration_ids),
                  'future_holdout': 'not opened; starts after frozen checkpoint'},
        'folds': [], 'feature_group_comparisons': {},
    }
    # Freeze the exact event membership and temporal boundaries before any
    # candidate fitting. This file is development provenance, not a future
    # holdout result.
    split_manifest = {
        'manifest_version': 'tennis_independent_match_set_development_v1',
        'feature_contract': MATCH_SET_FEATURE_VERSION,
        'input_sha256': input_digest,
        'sampling': report['sampling'],
        'development_event_ids': development,
        'calibration_event_ids': calibration_ids,
        'development_start': event_times[development[0]] if development else None,
        'development_end': event_times[development[-1]] if development else None,
        'calibration_start': event_times[calibration_ids[0]] if calibration_ids else None,
        'calibration_end': event_times[calibration_ids[-1]] if calibration_ids else None,
        'folds': [],
    }
    for fold_index in range(4):
        train_end = int(len(development) * (.6 + .1 * fold_index))
        valid_end = int(len(development) * (.7 + .1 * fold_index))
        split_manifest['folds'].append({
            'fold': fold_index + 1,
            'train_event_ids': development[:train_end],
            'validation_event_ids': development[train_end:valid_end],
            'validation_start': event_times[development[train_end]] if train_end < valid_end else None,
        })
    manifest_bytes = json.dumps(split_manifest, ensure_ascii=False, sort_keys=True,
                                separators=(',', ':')).encode()
    split_manifest['manifest_sha256'] = hashlib.sha256(manifest_bytes).hexdigest()
    Path(args.output).mkdir(parents=True, exist_ok=True)
    (Path(args.output) / 'development_manifest.json').write_text(
        json.dumps(split_manifest, ensure_ascii=False, indent=2))
    report['development_manifest_sha256'] = split_manifest['manifest_sha256']
    if len(development) < 1 or len(calibration_ids) < 1:
        report['reasons'] = ['development_or_calibration_is_empty']
        Path(args.output).mkdir(parents=True, exist_ok=True)
        (Path(args.output) / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    calibration_stats = {target: coverage(calibration, j, float('inf')) for j, target in enumerate(TARGETS)}
    calibration_ok = all(item['matches'] >= 100 and item['class_a_win_rows'] > 0
                         and item['class_a_win_rows'] < item['rows']
                         for item in calibration_stats.values())
    report['calibration'] = calibration_stats

    feature_sets = match_set_feature_groups(features)
    methods = ('lr', 'gb')
    candidate_scores = {}
    fold_boundaries = []
    for fold in range(4):
        train_end = int(len(development) * (.6 + .1 * fold))
        valid_end = int(len(development) * (.7 + .1 * fold))
        train_ids, valid_ids = development[:train_end], development[train_end:valid_end]
        train_rows, valid_rows = take(train_ids), take(valid_ids)
        cutoff = min((row['at'] for row in valid_rows), default=float('inf'))
        train_stats = {target: coverage(train_rows, j, cutoff) for j, target in enumerate(TARGETS)}
        valid_stats = {target: coverage(valid_rows, j, float('inf')) for j, target in enumerate(TARGETS)}
        fold = {'fold': fold + 1, 'train': train_stats, 'validation': valid_stats,
                'feature_models': {}}
        fold_ok = all(train_stats[t]['matches'] >= 500 and train_stats[t]['class_a_win_rows'] > 0
                      and train_stats[t]['class_a_win_rows'] < train_stats[t]['rows']
                      and valid_stats[t]['matches'] >= 100 and valid_stats[t]['class_a_win_rows'] > 0
                      and valid_stats[t]['class_a_win_rows'] < valid_stats[t]['rows']
                      for t in TARGETS)
        if not fold_ok:
            fold['status'] = 'blocked_minimum_or_class_missing'
            report['folds'].append(fold)
            continue
        for group_name, indices in feature_sets.items():
            for method in methods:
                model = fit_tabular(method, train_rows, cutoff, 42, indices)
                probabilities = predict_tabular(model, valid_rows, indices)
                scores = {target: metrics(valid_rows, probabilities[:, j], j)
                          for j, target in enumerate(TARGETS)}
                key = f'{group_name}:{method}'
                candidate_scores.setdefault(key, []).append(scores)
                fold['feature_models'][key] = scores
        fold['status'] = 'passed'
        report['folds'].append(fold)

    report['feature_group_comparisons'] = {
        key: {'folds': values,
              'mean_brier': float(np.mean([scores[t]['brier'] for scores in values for t in TARGETS]))}
        for key, values in candidate_scores.items()
    }
    if len(report['folds']) != 4 or any(row['status'] != 'passed' for row in report['folds']) or not calibration_ok:
        report['reasons'] = ['development_windows_or_calibration_below_minimum']
        if not calibration_ok:
            report['reasons'].append('calibration_requires_100_matches_and_both_classes_per_target')
        Path(args.output).mkdir(parents=True, exist_ok=True)
        (Path(args.output) / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return report

    winner = min(candidate_scores, key=lambda key: (
        float(np.mean([scores[target]['brier'] for scores in candidate_scores[key] for target in TARGETS])),
        0 if key.endswith(':lr') else 1,
    ))
    group_name, method = winner.split(':')
    indices = feature_sets[group_name]
    calibration_cutoff = min(row['at'] for row in calibration)
    model = fit_tabular(method, take(development), calibration_cutoff, 42, indices)
    calibration_probabilities = predict_tabular(model, calibration, indices)
    calibrators = []
    for j, target in enumerate(TARGETS):
        selected = [i for i, row in enumerate(calibration)
                    if np.isfinite(row['labels'][j]) and np.isfinite(row['available'][j])]
        labels = np.asarray([calibration[i]['labels'][j] for i in selected], dtype=int)
        if len(selected) < 100 or set(labels.tolist()) != {0, 1}:
            report['status'] = 'blocked'
            report['reasons'] = ['calibration_temporal_or_class_gate_failed:' + target]
            Path(args.output).mkdir(parents=True, exist_ok=True)
            (Path(args.output) / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
            return report
        p = np.clip(calibration_probabilities[selected, j], 1e-6, 1 - 1e-6)
        calibrator = LogisticRegression(C=1., random_state=42)
        calibrator.fit(np.log(p / (1 - p)).reshape(-1, 1), labels,
                       sample_weight=weights([calibration[i]['event'] for i in selected]))
        calibrators.append(calibrator)

    registration = None
    registration_failure = None
    version_tag = 'tennis_v1.0.0'
    if getattr(args, 'register_shadow', False):
        from db.connection import SessionLocal
        from db.models.ml_registry import ModelVersion
        from app.versioning import next_release_version
        from tennis_adapter.policy import _assigned, load_tennis_policy

        with SessionLocal() as session:
            existing = session.query(ModelVersion.version_tag).filter(
                ModelVersion.sport_code == 'tennis',
                ModelVersion.model_name == 'tennis_independent_match_set',
                ModelVersion.market == 'match_winner',
            ).all()
            version_tag = next_release_version([row[0] for row in existing], args.bump, 'tennis')
            policy = load_tennis_policy()
            active_name, active_tag = _assigned(policy.match_model)
            active = session.query(ModelVersion).filter(
                ModelVersion.sport_code == 'tennis', ModelVersion.model_name == active_name,
                ModelVersion.version_tag == active_tag, ModelVersion.status == 'ACTIVE',
            ).one_or_none()
            active_hash = None
            if active and Path(active.artifact_path).is_file():
                active_digest = hashlib.sha256()
                with Path(active.artifact_path).open('rb') as artifact:
                    for chunk in iter(lambda: artifact.read(1024 * 1024), b''):
                        active_digest.update(chunk)
                active_hash = active_digest.hexdigest()
            if active is None or active_hash is None:
                registration_failure = 'active_control_checkpoint_identity_or_file_missing'
            else:
                registration = {
                    'session_factory': SessionLocal, 'model_class': ModelVersion,
                    'version_tag': version_tag,
                    'active_model_version_id': str(active.id),
                    'active_model_name': active_name, 'active_version_tag': active_tag,
                    'active_checkpoint_sha256': active_hash,
                }

    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    source_manifest, source_manifest_sha256 = match_set_source_manifest()
    selection_policy_sha256 = hashlib.sha256(json.dumps(
        MATCH_SET_SELECTION_POLICY, sort_keys=True, separators=(',', ':')
    ).encode()).hexdigest()
    report['frozen_selection_policy'] = MATCH_SET_SELECTION_POLICY
    report['selection_policy_sha256'] = selection_policy_sha256
    report['pipeline_source_manifest'] = source_manifest
    report['pipeline_source_manifest_sha256'] = source_manifest_sha256
    payload = {'models': model, 'calibrators': calibrators, 'feature_names': features,
               'selected_feature_names': tuple(features[i] for i in indices), 'targets': TARGETS,
               'feature_schema_version': MATCH_SET_FEATURE_VERSION, 'seed': 42,
               'checkpoint_frozen_at': datetime.now(timezone.utc).isoformat(),
               'training_data_sha256': input_digest,
               'development_manifest_sha256': split_manifest['manifest_sha256'],
               'frozen_selection_policy': MATCH_SET_SELECTION_POLICY,
               'selection_policy_sha256': selection_policy_sha256,
               'pipeline_source_manifest': source_manifest,
               'pipeline_source_manifest_sha256': source_manifest_sha256,
               'model_name': 'tennis_independent_match_set', 'version_tag': version_tag,
               'active_control': ({key: value for key, value in registration.items()
                                   if key.startswith('active_')} if registration else None),
               'kind': 'independent_singles_match_set_v1'}
    checkpoint_path = output / 'winner.joblib'
    if checkpoint_path.exists():
        report['status'] = 'blocked'
        report['reasons'] = ['refusing_to_overwrite_frozen_checkpoint']
        (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return report
    joblib.dump(payload, checkpoint_path, compress=3)
    digest_obj = hashlib.sha256()
    with checkpoint_path.open('rb') as artifact:
        for chunk in iter(lambda: artifact.read(1024 * 1024), b''):
            digest_obj.update(chunk)
    digest = digest_obj.hexdigest()
    report.update(status='development_passed', winner=winner, selected_feature_names=list(payload['selected_feature_names']),
        checkpoint_path=str(checkpoint_path), checkpoint_sha256=digest,
        checkpoint_frozen_at=payload['checkpoint_frozen_at'],
        training_admission='passed', shadow_readiness='blocked_until_runtime_load',
        future_holdout_status='awaiting_runtime_load',
        release_readiness='blocked_until_future_holdout_and_shadow_gates')
    if registration:
        from uuid import uuid4
        SessionLocal = registration['session_factory']
        ModelVersion = registration['model_class']
        model_id = uuid4()
        payload['model_version_id'] = str(model_id)
        payload['checkpoint_frozen_at'] = datetime.now(timezone.utc).isoformat()
        joblib.dump(payload, checkpoint_path, compress=3)
        digest_obj = hashlib.sha256()
        with checkpoint_path.open('rb') as artifact:
            for chunk in iter(lambda: artifact.read(1024 * 1024), b''):
                digest_obj.update(chunk)
        digest = digest_obj.hexdigest()
        report['checkpoint_sha256'] = digest
        report['checkpoint_frozen_at'] = payload['checkpoint_frozen_at']
        report['candidate_registration'] = {'status': 'registered', 'version_tag': version_tag,
            'model_version_id': str(model_id), 'active_control': payload.get('active_control')}
        with SessionLocal() as session:
            prior = session.query(ModelVersion).filter(
                ModelVersion.sport_code == 'tennis',
                ModelVersion.model_name == 'tennis_independent_match_set',
                ModelVersion.market == 'match_winner', ModelVersion.status == 'SHADOW',
            ).all()
            for row in prior:
                row.status = 'RETIRED'
            session.add(ModelVersion(id=model_id, model_name='tennis_independent_match_set',
                version_tag=version_tag, sport_code='tennis', market='match_winner',
                artifact_path=str(checkpoint_path), metrics={**report, 'checkpoint_sha256': digest},
                hyperparameters={'feature_contract': MATCH_SET_FEATURE_VERSION,
                    'selected_feature_names': list(payload['selected_feature_names']), 'seed': 42,
                    'training_admission': 'passed', 'future_holdout_status': 'collecting'},
                status='SHADOW'))
            session.commit()
    elif getattr(args, 'register_shadow', False):
        report['candidate_registration'] = {'status': 'blocked', 'reason': registration_failure}
        report['shadow_readiness'] = 'blocked_until_active_control_checkpoint_is_frozen'
    (output / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
    return report

def fit_gru(rows,cutoff,seed,epochs):
    import torch
    from torch import nn
    torch.set_num_threads(2); random.seed(seed); np.random.seed(seed); torch.manual_seed(seed)
    data=[r for r in rows if any(np.isfinite(r['labels'][j]) and r['available'][j]<=cutoff for j in range(2))]
    for j, target in enumerate(TARGETS):
        classes={r['labels'][j] for r in data if np.isfinite(r['labels'][j]) and r['available'][j]<=cutoff}
        if classes != {0.0, 1.0}:
            raise ValueError('insufficient_causal_classes:' + target)
    data.sort(key=lambda r:(r['at'],r['event']))
    # Whole matches are held out for stopping; no target is revealed after cutoff.
    first={}
    for r in data: first[r['event']]=min(first.get(r['event'],r['at']),r['at'])
    ordered=sorted(first,key=lambda e:(first[e],e))
    stop=set(ordered[max(1,int(len(ordered)*.9)):]); train=[r for r in data if r['event'] not in stop]; val=[r for r in data if r['event'] in stop]
    if len(train)<2 or not val: return None
    class Net(nn.Module):
        def __init__(self):
            super().__init__(); self.rnn=nn.GRU(12,64,batch_first=True); self.head=nn.Linear(64+len(STATIC),2)
        def forward(self,x,seq,lens):
            packed=nn.utils.rnn.pack_padded_sequence(seq,lens.cpu(),batch_first=True,enforce_sorted=False); _,h=self.rnn(packed); return self.head(torch.cat([x,h[-1]],dim=1))
    model=Net(); opt=torch.optim.AdamW(model.parameters(),lr=.001,weight_decay=.0001)
    # Normalize large rating values using train only; both transforms persist in the checkpoint.
    xtrain=np.stack([r['x'][STATIC] for r in train]); mean=xtrain.mean(axis=0); scale=xtrain.std(axis=0); scale[scale<1e-6]=1
    train_counts=collections.Counter(r['event'] for r in train)
    val_counts=collections.Counter(r['event'] for r in val)
    def batches(source,shuffle):
        order=np.arange(len(source));
        if shuffle: np.random.shuffle(order)
        for begin in range(0,len(order),128):
            batch=[source[i] for i in order[begin:begin+128]]; lengths=torch.tensor([len(r['seq']) for r in batch]); seq=torch.zeros((len(batch),int(lengths.max()),12))
            for k,r in enumerate(batch): seq[k,:len(r['seq'])]=torch.from_numpy(r['seq'])
            x=torch.tensor((np.stack([r['x'][STATIC] for r in batch])-mean)/scale,dtype=torch.float32)
            y=np.asarray([[r['labels'][j] if r['available'][j]<=cutoff else np.nan for j in range(2)] for r in batch],dtype=np.float32)
            event_counts=train_counts if source is train else val_counts
            w=np.asarray([1.0/event_counts[r['event']] for r in batch],dtype=np.float32)
            yield x,seq,lengths,torch.tensor(y),torch.tensor(w,dtype=torch.float32)
    best=float('inf'); best_state=None; patience=0
    for ep in range(epochs):
        model.train()
        for x,s,l,y,w in batches(train,True):
            opt.zero_grad(); z=model(x,s,l); mask=torch.isfinite(y); safe=torch.nan_to_num(y,nan=0.); losses=nn.functional.binary_cross_entropy_with_logits(z,safe,reduction='none'); den=(mask*w[:,None]).sum();
            if den==0: continue
            loss=(losses*mask*w[:,None]).sum()/den; loss.backward(); nn.utils.clip_grad_norm_(model.parameters(),1.); opt.step()
        model.eval(); total=0.; denom=0
        with torch.no_grad():
            for x,s,l,y,w in batches(val,False):
                z=model(x,s,l); mask=torch.isfinite(y); losses=nn.functional.binary_cross_entropy_with_logits(z,torch.nan_to_num(y,nan=0.),reduction='none'); total+=float((losses*mask*w[:,None]).sum()); denom+=float((mask*w[:,None]).sum())
        score=total/max(denom,1)
        print(json.dumps({'phase':'gru_epoch','epoch':ep+1,'validation_loss':score}),flush=True)
        if score<best-1e-5: best=score; best_state={k:v.detach().clone() for k,v in model.state_dict().items()}; patience=0
        else: patience+=1
        if patience>=5: break
    if best_state is None: return None
    model.load_state_dict(best_state)
    return (model,mean,scale,Net)

def predict_gru(bundle,rows):
    import torch
    model,mean,scale,_=bundle; model.eval(); output=[]
    with torch.no_grad():
        for begin in range(0,len(rows),128):
            batch=rows[begin:begin+128]; lengths=torch.tensor([len(r['seq']) for r in batch]); seq=torch.zeros((len(batch),int(lengths.max()),12))
            for k,r in enumerate(batch): seq[k,:len(r['seq'])]=torch.from_numpy(r['seq'])
            x=torch.tensor((np.stack([r['x'][STATIC] for r in batch])-mean)/scale,dtype=torch.float32); output.append(torch.sigmoid(model(x,seq,lengths)).numpy())
    return np.concatenate(output)

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--input',required=True); ap.add_argument('--output',required=True); ap.add_argument('--seed',type=int,default=42); ap.add_argument('--states-per-match',type=int,default=32); ap.add_argument('--gru-epochs',type=int,default=8); ap.add_argument('--from-cache',action='store_true',help='Replay the previously frozen dataset cache without opening the original source'); ap.add_argument('--mode',choices=('legacy_offline','formal_match_set'),default='legacy_offline'); ap.add_argument('--register-shadow',action='store_true'); ap.add_argument('--bump',choices=('patch','minor','major'),default='minor'); args=ap.parse_args()
    if args.mode == 'formal_match_set':
        report = run_formal_match_set(args)
        print(json.dumps({'status': report['status'], 'reasons': report.get('reasons', []),
                          'checkpoint_path': report.get('checkpoint_path')}, ensure_ascii=False), flush=True)
        return
    output=Path(args.output); output.mkdir(parents=True,exist_ok=True); started=time.time()
    cache=output/'dataset_cache.joblib'
    if args.from_cache:
        if not cache.exists(): raise ValueError('dataset_cache_missing')
        saved=joblib.load(cache)
        if saved['identity']['states_per_match']!=args.states_per_match or saved['identity']['schema']!=1:
            raise ValueError('cached_dataset_configuration_mismatch')
        rows,event_times,counts,digest=saved['data']
    elif cache.exists():
        identity={'input':str(Path(args.input).resolve()),'size':os.path.getsize(args.input),'mtime_ns':os.stat(args.input).st_mtime_ns,'states_per_match':args.states_per_match,'schema':1}
        saved=joblib.load(cache)
        if saved['identity']!=identity: raise ValueError('cached_dataset_input_changed')
        rows,event_times,counts,digest=saved['data']
    else:
        identity={'input':str(Path(args.input).resolve()),'size':os.path.getsize(args.input),'mtime_ns':os.stat(args.input).st_mtime_ns,'states_per_match':args.states_per_match,'schema':1}
        rows,event_times,counts,digest=load(args.input,args.states_per_match)
        joblib.dump({'identity':identity,'data':(rows,event_times,counts,digest)},cache,compress=0)
    events=sorted(event_times,key=lambda e:(event_times[e],e)); print(json.dumps({'phase':'loaded','events':len(events),'rows':len(rows),'counts':counts}),flush=True)
    if len(events)<20: raise RuntimeError('too_few_distinct_matches')
    # Entire matches are ordered by first observed state; late labels are purged at each boundary.
    a=int(len(events)*.8); b=int(a*.8); dev=events[:b]; calibration=set(events[b:a]); holdout=set(events[a:]); byevent=collections.defaultdict(list)
    for r in rows: byevent[r['event']].append(r)
    take=lambda ids:[r for e in ids for r in byevent[e]]
    report={'kind':'offline_research_not_admission','input_sha256':digest,'input':args.input,'feature_contract':'tennis_odds_free_v2','label_convention':'source 0 = side A; prediction is probability of side A','sampling':'adjacent state dedupe; evenly spaced retained states per match','max_states_per_match':args.states_per_match,'seed':args.seed,'counts':counts,'matches':len(events),'split':{'development':len(dev),'calibration':len(calibration),'holdout':len(holdout)},'folds':[],'candidates':{},'caveat':'Retrospectively linked source labels and selected snapshots; training admission not certified.'}
    for method in ('lr','gb','gru'):
        scores=[]
        for fold in range(4):
            start=int(len(dev)*(.6+.1*fold)); end=int(len(dev)*(.7+.1*fold)); tr=take(dev[:start]); valid=take(dev[start:end]); cutoff=min(r['at'] for r in valid)
            print(json.dumps({'phase':'fold','model':method,'fold':fold+1,'train_rows':len(tr),'validation_rows':len(valid)}),flush=True)
            try:
                if method=='gru':
                    model=fit_gru(tr,cutoff,args.seed,args.gru_epochs)
                    if model is None: raise ValueError('insufficient_causal_training_rows')
                    pred=predict_gru(model,valid)
                else:
                    model=fit_tabular(method,tr,cutoff,args.seed); pred=predict_tabular(model,valid)
                result={}
                for j,t in enumerate(TARGETS):
                    if np.isfinite(pred[:,j]).all(): result[t]=metrics(valid,pred[:,j],j)
                    else: result[t]={'unavailable':'both training classes required'}
                scores.append({'fold':fold+1,'scores':result,'train':{t:coverage(tr,j,cutoff) for j,t in enumerate(TARGETS)}})
            except (ValueError,RuntimeError) as exc: scores.append({'fold':fold+1,'error':str(exc)})
            (output/'progress.json').write_text(json.dumps({'method':method,'completed_fold':fold+1,'folds':scores},indent=2))
            report['candidates'][method]={'development_folds':list(scores)}
            temp_report=output/'partial_report.json.tmp'
            temp_report.write_text(json.dumps(report,ensure_ascii=False,indent=2))
            os.replace(temp_report,output/'partial_report.json')
        report['candidates'][method]={'development_folds':scores}
    # Do not use calibration or holdout labels when fitting model selection.
    complete=[]
    for method,res in report['candidates'].items():
        vals=[f['scores'][t]['brier'] for f in res['development_folds'] if 'scores' in f for t in TARGETS if 'brier' in f['scores'][t]]
        if len(vals)==8: complete.append((float(np.mean(vals)),('lr','gb','gru').index(method),method))
    if not complete:
        report['status']='development_incomplete'; report['reason']='No candidate has valid causal scores for both targets in all four folds.'
        (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)); print(json.dumps({'phase':'incomplete','report':str(output/'report.json')}),flush=True); return
    _,_,winner=min(complete); report['winner']=winner; train=take(dev); cal=take(sorted(calibration,key=lambda e:(event_times[e],e))); test=take(sorted(holdout,key=lambda e:(event_times[e],e))); calcut=min(r['at'] for r in cal); testcut=min(r['at'] for r in test)
    if winner=='gru': model=fit_gru(train,calcut,args.seed,args.gru_epochs); pc=predict_gru(model,cal); pt=predict_gru(model,test)
    else: model=fit_tabular(winner,train,calcut,args.seed); pc=predict_tabular(model,cal); pt=predict_tabular(model,test)
    calibrators=[]
    for j,t in enumerate(TARGETS):
        idx=[i for i,r in enumerate(cal) if np.isfinite(r['labels'][j]) and r['available'][j]<=testcut]
        yy=np.asarray([cal[i]['labels'][j] for i in idx],dtype=int)
        if len(set(yy))<2: calibrators.append(None); continue
        p=np.clip(pc[idx,j],1e-6,1-1e-6); z=np.log(p/(1-p)).reshape(-1,1); c=LogisticRegression(C=1.,random_state=args.seed); c.fit(z,yy,sample_weight=weights([cal[i]['event'] for i in idx])); calibrators.append(c)
        p=np.clip(pt[:,j],1e-6,1-1e-6); pt[:,j]=c.predict_proba(np.log(p/(1-p)).reshape(-1,1))[:,1]
    report['holdout']={}
    for j,t in enumerate(TARGETS):
        report['holdout'][t]=metrics(test,pt[:,j],j)
        report['holdout'][t]['stages']={}
        for st in ('early','middle','late'):
            idx=[i for i,r in enumerate(test) if stage(r['x'])==st]
            report['holdout'][t]['stages'][st]=metrics([test[i] for i in idx],pt[idx,j],j) if idx else {'rows':0,'matches':0}
    report['calibration']={t:('sigmoid' if calibrators[j] else 'unavailable') for j,t in enumerate(TARGETS)}
    if winner=='gru':
        import torch
        net,mean,scale,_=model; torch.save({'state_dict':net.state_dict(),'mean':mean,'scale':scale,'feature_names':FEATURES,'targets':TARGETS,'seed':args.seed},output/'winner_gru.pt'); joblib.dump(calibrators,output/'calibrators.joblib')
    else: joblib.dump({'models':model,'calibrators':calibrators,'feature_names':FEATURES,'targets':TARGETS,'seed':args.seed},output/'winner.joblib')
    report['status']='complete'; report['duration_seconds']=time.time()-started
    (output/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)); print(json.dumps({'phase':'complete','winner':winner,'holdout':report['holdout'],'output':str(output)},ensure_ascii=False),flush=True)

if __name__=='__main__': main()
