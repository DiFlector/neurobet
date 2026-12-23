from app.match_set_release_metrics import (
    aggregate_units,
    calibration_by_match,
    control_snapshot_coverage,
    has_complete_control_snapshot_coverage,
    match_weighted_scores,
    missingness_slices,
    paired_match_bootstrap,
    stage_units,
)


def test_repeated_snapshots_are_averaged_within_set_before_match_weighted_scoring():
    rows = [
        {"event_id": "m1", "unit_id": "m1:s1", "p_candidate": .6, "p_active": .4,
         "y": 1, "stage": "set_start", "missingness": {"history_missing": True}},
        {"event_id": "m1", "unit_id": "m1:s1", "p_candidate": .8, "p_active": .6,
         "y": 1, "stage": "games_4", "missingness": {"history_missing": False}},
        {"event_id": "m1", "unit_id": "m1:s2", "p_candidate": .2, "p_active": .7,
         "y": 0, "stage": "set_start", "missingness": {"history_missing": True}},
        {"event_id": "m2", "unit_id": "m2:s1", "p_candidate": .9, "p_active": .8,
         "y": 0, "stage": "set_start", "missingness": {"history_missing": False}},
    ]
    units = aggregate_units(rows)
    assert len(units) == 3
    first = next(unit for unit in units if unit["unit_id"] == "m1:s1")
    assert first["p_candidate"] == .7
    assert first["snapshots"] == 2
    # Scores are averaged across sets inside m1, then m1 and m2 receive equal weight.
    result = match_weighted_scores(units, "p_candidate")
    assert result["matches"] == 2
    assert result["units"] == 3
    assert abs(result["brier"] - ((.09 + .04) / 2 + .81) / 2) < 1e-12


def test_paired_bootstrap_is_seeded_by_whole_match_and_calibration_is_match_weighted():
    units = aggregate_units([
        {"event_id": "m1", "unit_id": "m1:s1", "p_candidate": .8, "p_active": .6, "y": 1},
        {"event_id": "m1", "unit_id": "m1:s2", "p_candidate": .7, "p_active": .4, "y": 0},
        {"event_id": "m2", "unit_id": "m2:s1", "p_candidate": .2, "p_active": .3, "y": 0},
    ])
    assert paired_match_bootstrap(units, iterations=50, seed=42) == paired_match_bootstrap(
        units, iterations=50, seed=42
    )
    bins = calibration_by_match(units, bins=2)
    assert sum(row["matches"] for row in bins) == 2


def test_stage_and_missingness_slices_use_same_match_aggregation():
    snapshots = [
        {"event_id": "m1", "unit_id": "m1:s1", "p_candidate": .6, "p_active": .4,
         "y": 1, "stage": "set_start", "missingness": {"history_missing": True}},
        {"event_id": "m1", "unit_id": "m1:s1", "p_candidate": .8, "p_active": .6,
         "y": 1, "stage": "games_4", "missingness": {"history_missing": False}},
    ]
    assert stage_units(snapshots, "set_start")[0]["snapshots"] == 1
    slices = missingness_slices(snapshots)
    assert len(slices["history_missing"]) == 1
    assert len(slices["history_available"]) == 1


def test_release_requires_candidate_coverage_for_every_active_control_snapshot():
    complete = control_snapshot_coverage({"s1", "s2"}, {"s1", "s2", "extra"})
    incomplete = control_snapshot_coverage({"s1", "s2"}, {"s1"})
    overflow = control_snapshot_coverage({"s1"}, {"s1"}, tracking_overflow=True)
    assert complete["coverage"] == 1.0
    assert has_complete_control_snapshot_coverage(complete)
    assert not has_complete_control_snapshot_coverage(incomplete)
    assert not has_complete_control_snapshot_coverage(overflow)
