import importlib.util
from pathlib import Path


_SCRIPT = Path(__file__).parents[2] / "scripts" / "research" / "tennis_prediction_error_slices.py"
_SPEC = importlib.util.spec_from_file_location("tennis_prediction_error_slices", _SCRIPT)
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)


def _decision(*, event, market, side, probability, result, sets_a, sets_b,
              missing_a, missing_b, original=False, tiebreak=False):
    return {
        "event_id": event,
        "market": market,
        "side": side,
        "journal_probability": probability,
        "result_status": result,
        "original_provenance_available": original,
        "model_input_vector": {
            "sets_a": sets_a,
            "sets_b": sets_b,
            "match_format_known": False,
            "player_metrics_missing_a": missing_a,
            "player_metrics_missing_b": missing_b,
            "is_tiebreak": tiebreak,
        },
    }


def test_error_slices_preserve_missingness_stage_and_whole_match_groups():
    replay = {"generated_at": "2026-11-01T00:00:00Z", "decisions": [
        _decision(event="m1", market="match_winner", side="player_a", probability=0.9,
                  result="lost", sets_a=1, sets_b=0, missing_a=True, missing_b=True, original=True),
        _decision(event="m2", market="match_winner", side="player_b", probability=0.75,
                  result="won", sets_a=0, sets_b=1, missing_a=False, missing_b=True),
        _decision(event="m3", market="match_winner", side="player_a", probability=0.8,
                  result="pending", sets_a=1, sets_b=0, missing_a=True, missing_b=True),
        _decision(event="m4", market="match_winner", side="player_b", probability=0.7,
                  result="lost", sets_a=1, sets_b=0, missing_a=False, missing_b=False, tiebreak=True),
    ]}

    report = _MODULE.build_report(
        replay, source_path="replay.json", repetitions=200, seed=91
    )

    assert report["settled_decisions"] == 3
    assert report["groups"]["history_state:both_missing"]["decisions"] == 1
    assert report["groups"]["history_state:one_missing"]["decisions"] == 1
    assert report["groups"]["after_first_set_provenance:original_vector_selected_first_set_winner"]["observed_win_rate"] == 0.0
    assert report["groups"]["tiebreak:yes"]["decisions"] == 1
    assert report["groups"]["history_state:both_missing"]["whole_match_bootstrap_ci_95"]["accuracy"] == [0.0, 0.0]
