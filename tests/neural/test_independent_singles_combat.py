from datetime import datetime, timezone
from types import SimpleNamespace

import joblib
import numpy as np
import pytest
from sklearn.linear_model import LogisticRegression
from contracts import FeatureVector
from app.independent_singles_combat import IndependentSinglesCombatPredictor
from app.independent_singles_features import _materialize_odds_free_feature_values
from app.tennis_forecast import ODDS_FREE_FEATURE_NAMES


def checkpoint(tmp_path):
    X=np.zeros((4,len(ODDS_FREE_FEATURE_NAMES))); X[:,16]=[0,1,2,3]
    model=LogisticRegression().fit(X,[0,0,1,1])
    path=tmp_path/'winner.joblib'
    joblib.dump({'models':[model,model],'calibrators':[None,None],
                 'feature_names':ODDS_FREE_FEATURE_NAMES,'targets':('match','set')},path)
    predictor=IndependentSinglesCombatPredictor(str(path))
    predictor.checkpoint_data.update(model_name='tennis_independent_boosting',version_tag='tennis_v1.0.0')
    return predictor


def test_combat_adapter_uses_correct_head_and_never_changes_probabilities_for_odds(tmp_path):
    predictor=checkpoint(tmp_path)
    values={name:0. for name in ODDS_FREE_FEATURE_NAMES}; values.update(games_a=2., match_format_known=0.)
    vector=FeatureVector(event_id='e',sport_code='tennis',feature_cutoff_timestamp=datetime.now(timezone.utc),features=values)
    a=predictor.predict(vector,odds_a=1.7,odds_b=2.3)
    b=predictor.predict(vector,odds_a=2.1,odds_b=1.7)
    assert a.outcomes[0].model_probability==b.outcomes[0].model_probability
    vector.features['market_is_set']=1.
    assert predictor.predict(vector,odds_a=1.7,odds_b=2.3).market=='set_winner'
    del vector.features['games_a']
    with pytest.raises(ValueError,match='independent_features_missing'):
        predictor.predict(vector,odds_a=1.7,odds_b=2.3)


def test_training_materializer_keeps_missing_histories_and_current_score():
    snap=SimpleNamespace(score_detail={'stats': {'sets_a':1,'sets_b':0,'set_lines':[{'games_a':2,'games_b':3,'live':True}]},
                                          'current_game':{'points_a':'30','points_b':'15'},'server':'player_a'},sport_state={})
    event=SimpleNamespace(metadata_json={})
    values=_materialize_odds_free_feature_values(event,snap,datetime.now(timezone.utc),{}, {}, {})
    assert set(values)==set(ODDS_FREE_FEATURE_NAMES)
    assert values['elo_a']==1500 and values['player_metrics_missing_a']==1
    assert values['serve_probability_a']==.62 and values['serve_sample_weight_a']==0
    assert (values['sets_a'],values['sets_b'],values['games_a'],values['games_b'])==(1,0,2,3)
    assert (values['points_a'],values['points_b'],values['server_a'])==(2,1,1)


def test_one_assigned_model_commits_both_markets(tmp_path, monkeypatch):
    from tennis_adapter.policy import model_commits_market
    policy=tmp_path/'tennis.cfg'
    policy.write_text('match_model = tennis_independent_boosting tennis_v1.0.0\nset_model = tennis_independent_boosting tennis_v1.0.0\n')
    monkeypatch.setenv('TENNIS_POLICY_PATH',str(policy))
    assert model_commits_market('tennis_independent_boosting','tennis_v1.0.0','match_winner')
    assert model_commits_market('tennis_independent_boosting','tennis_v1.0.0','set_winner:2')


def test_live_scoring_uses_only_current_set_and_gates_first_set(monkeypatch):
    from app import main
    calls=[]
    monkeypatch.setattr(main, '_open_set_prices', lambda rows:{1:(1.8,2.),2:(1.9,1.9),3:(2.,1.8)})
    def observe(session, event, sport, predictor, vector, a, b, shadow, states, odds, budget, market, peers,
                source_observations=None):
        calls.append((market,vector.features['market_is_set'],vector.features['match_wait']))
        return True
    monkeypatch.setattr(main, '_consider_snapshot', observe)
    vector=SimpleNamespace(features={'sets_a':0.,'sets_b':0.})
    assert main._score_independent_singles(None,None,vector,None,[],[],[0],1.8,2.)==2
    assert calls==[('set_winner:1',1.,0.),('match_winner',0.,1.)]
    calls.clear(); vector.features.update(sets_a=1.,sets_b=0.)
    main._score_independent_singles(None,None,vector,None,[],[],[0],1.8,2.)
    assert calls==[('set_winner:2',1.,0.),('match_winner',0.,0.)]


def test_generic_registry_loader_recognizes_independent_checkpoint(tmp_path):
    from app.composite_predictor import load_predictor
    original=checkpoint(tmp_path)
    loaded=load_predictor(original.checkpoint_path)
    assert isinstance(loaded, IndependentSinglesCombatPredictor)
    assert loaded.checkpoint_data['feature_schema_version']=='tennis_odds_free_v2'
