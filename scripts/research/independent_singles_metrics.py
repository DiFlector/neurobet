#!/usr/bin/env python3
"""Score a frozen independent-singles research checkpoint on its held-out rows."""
import argparse
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
import joblib
import numpy as np
import sklearn
from sklearn.metrics import brier_score_loss, log_loss

import train_independent_singles as train
from app.independent_singles_inference import IndependentSinglesPredictor, enforce_score_consistency


def measure(rows, p, target):
    idx=[i for i,r in enumerate(rows) if np.isfinite(r['labels'][target])]
    if not idx: return {'rows':0,'matches':0}
    y=np.asarray([rows[i]['labels'][target] for i in idx]); probabilities=np.clip(p[idx],1e-6,1-1e-6)
    events=[rows[i]['event'] for i in idx]; w=train.weights(events)
    grouped={}
    for event,error in zip(events,(probabilities-y)**2): grouped.setdefault(event,[]).append(float(error))
    per_match=np.asarray([np.mean(values) for values in grouped.values()])
    rng=np.random.default_rng(42)
    bootstrap=rng.choice(per_match,size=(1000,len(per_match)),replace=True).mean(axis=1)
    bins=[]; ece=0.
    for i in range(10):
        mask=(probabilities>=i/10)&(probabilities<((i+1)/10) if i<9 else probabilities<=1.)
        if not mask.any(): continue
        weight=float(w[mask].sum()); mean=float(np.average(probabilities[mask],weights=w[mask])); actual=float(np.average(y[mask],weights=w[mask])); ece+=weight*abs(mean-actual)/w.sum()
        bins.append({'interval':f'{i*10}-{(i+1)*10}%','rows':int(mask.sum()),'mean_probability':mean,'win_rate':actual})
    return {'rows':len(idx),'matches':len(set(events)),'brier':float(brier_score_loss(y,probabilities,sample_weight=w)),
            'log_loss':float(log_loss(y,probabilities,sample_weight=w,labels=[0,1])),
            'accuracy':float(np.average((probabilities>=.5)==y,weights=w)), 'ece_10_bins':ece,
            'brier_bootstrap_95pct':np.percentile(bootstrap,[2.5,97.5]).tolist(),'reliability':bins}


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--run-dir',required=True); args=parser.parse_args()
    root=Path(args.run_dir); report=json.loads((root/'report.json').read_text())
    if report.get('status')!='complete': raise ValueError('model_selection_incomplete')
    cache=joblib.load(root/'dataset_cache.joblib'); rows,event_times,_,digest=cache['data']
    if digest!=report['input_sha256']: raise ValueError('dataset_hash_mismatch')
    events=sorted(event_times,key=lambda e:(event_times[e],e)); holdout=set(events[int(len(events)*.8):]); test=[r for r in rows if r['event'] in holdout]
    dev_end=int(len(events)*.8); selection_end=int(dev_end*.8); development=events[:selection_end]
    manifest={'dataset_sha256':digest,'selection_events':development,
              'calibration_events':events[selection_end:dev_end], 'holdout_events':events[dev_end:], 'folds':[]}
    for fold in range(4):
        start=int(len(development)*(.6+.1*fold)); end=int(len(development)*(.7+.1*fold))
        training=set(development[:start]); validation=development[start:end]
        cutoff=min(event_times[event] for event in validation)
        eligible={target:sorted({r['event'] for r in rows if r['event'] in training and np.isfinite(r['labels'][j]) and r['available'][j]<=cutoff}) for j,target in enumerate(train.TARGETS)}
        manifest['folds'].append({'fold':fold+1,'cutoff':datetime.fromtimestamp(cutoff,timezone.utc).isoformat(),
                                  'training_events_by_target':eligible,'validation_events':validation})
    (root/'split_manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2))
    predictor=IndependentSinglesPredictor(root)
    if predictor.kind=='tabular': p=train.predict_tabular(predictor.model,test)
    else: p=train.predict_gru((predictor.model,predictor.mean,predictor.scale,None),test)
    for j,cal in enumerate(predictor.calibrators):
        if cal is not None:
            raw=np.clip(p[:,j],1e-6,1-1e-6); p[:,j]=cal.predict_proba(np.log(raw/(1-raw)).reshape(-1,1))[:,1]
    metrics={'status':'research_only','winner':report['winner'],'input_sha256':digest,
             'feature_contract':report['feature_contract'], 'seed':report['seed'],
             'numpy_version':np.__version__,'sklearn_version':sklearn.__version__,
             'match_weighting':'each event has equal total weight per target','targets':{}}
    training_events=set(development)
    calibration_cutoff=min(event_times[event] for event in events[selection_end:dev_end])
    metrics['constant_baseline']={}
    for j,target in enumerate(train.TARGETS):
        eligible=[r for r in rows if r['event'] in training_events and np.isfinite(r['labels'][j]) and r['available'][j]<=calibration_cutoff]
        if eligible:
            rate=float(np.average([r['labels'][j] for r in eligible],weights=train.weights([r['event'] for r in eligible])))
            metrics['constant_baseline'][target]={'side_a_probability':rate,**measure(test,np.full(len(test),rate),j)}
    try:
        import torch
        metrics['torch_version']=torch.__version__
    except ImportError:
        metrics['torch_version']=None
    logical=[]
    for i,r in enumerate(test):
        x=r['x']; needed=int(x[24]) if x[25] else 0
        if needed <= 0: continue
        if x[14] == needed-1: logical.append(max(0.0,float(p[i,1]-p[i,0])))
        if x[15] == needed-1: logical.append(max(0.0,float(p[i,0]-p[i,1])))
    metrics['score_rule_consistency']={'constraints_checked':len(logical),
        'violations':sum(v>1e-6 for v in logical),
        'maximum_violation':max(logical,default=0.0)}
    for j,target in enumerate(train.TARGETS):
        result=measure(test,p[:,j],j); result['stages']={}
        expected=report['holdout'][target]['brier']
        if abs(result['brier']-expected)>1e-6:
            raise ValueError('checkpoint_prediction_parity_failed:'+target)
        for stage in ('early','middle','late'):
            indices=[i for i,r in enumerate(test) if train.stage(r['x'])==stage]
            result['stages'][stage]=measure([test[i] for i in indices],p[indices,j],j)
        metrics['targets'][target]=result
    projected=p.copy()
    for i,r in enumerate(test):
        projected[i,0],projected[i,1]=enforce_score_consistency(p[i,0],p[i,1],r['x'])
    metrics['score_rule_projection_exploratory']={
        'note':'Added after inspecting this holdout; requires a new future holdout for independent confirmation.',
        'targets':{target:measure(test,projected[:,j],j) for j,target in enumerate(train.TARGETS)}}
    with gzip.open(root/'holdout_predictions.jsonl.gz','wt',encoding='utf-8') as f:
        for i,r in enumerate(test):
            row={'event_id':r['event'],'snapshot_id':r['snapshot'],'observed_at':datetime.fromtimestamp(r['at'],timezone.utc).isoformat(),
                 'set_number':int(r['x'][14]+r['x'][15]+1),'sets':[int(r['x'][14]),int(r['x'][15])],
                 'games':[int(r['x'][16]),int(r['x'][17])],
                 'match_a_probability':float(p[i,0]),'set_a_probability':float(p[i,1]),
                 'match_a_probability_projected':float(projected[i,0]),
                 'match_a_won':int(r['labels'][0]) if np.isfinite(r['labels'][0]) else None,
                 'set_a_won':int(r['labels'][1]) if np.isfinite(r['labels'][1]) else None}
            f.write(json.dumps(row,ensure_ascii=False)+'\n')
    (root/'metrics_extended.json').write_text(json.dumps(metrics,ensure_ascii=False,indent=2))
    print(json.dumps(metrics,ensure_ascii=False))

if __name__=='__main__': main()
