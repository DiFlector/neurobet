from datetime import datetime, timezone
from types import SimpleNamespace

import numpy as np
import pytest

from scripts.research.verify_match_set_live_parity import (
    _control_stages,
    future_source_violations,
    is_future_cohort_start,
    stored_vector,
)


FEATURE_NAMES = ("sets_a", "games_a", "server_a")


def test_stored_mapping_is_materialized_in_checkpoint_order():
    detail = {
        "feature_names": list(FEATURE_NAMES),
        "feature_vector": {"server_a": 1, "sets_a": 2, "games_a": 3},
    }

    values = stored_vector(detail, FEATURE_NAMES)

    assert np.array_equal(values, np.asarray([2, 3, 1], dtype=np.float32))


def test_stored_vector_rejects_a_different_feature_order():
    detail = {"feature_names": ["games_a", "sets_a", "server_a"],
              "feature_vector": {"sets_a": 2, "games_a": 3, "server_a": 1}}

    with pytest.raises(ValueError, match="feature_names_or_order_mismatch"):
        stored_vector(detail, FEATURE_NAMES)


def test_future_source_check_walks_nested_provenance():
    cutoff = datetime(2026, 11, 2, 12, tzinfo=timezone.utc)
    sources = [{"kind": "candidate", "source_observations": [
        {"kind": "metric", "available_at": "2026-11-02T12:01:00Z"},
    ]}]

    assert future_source_violations(sources, cutoff) == [
        "source_observations[0].source_observations[0].available_at_after_cutoff"
    ]


def test_future_cohort_start_must_be_strictly_after_freeze_registration_and_runtime_load():
    frozen = datetime(2026, 11, 2, 12, tzinfo=timezone.utc)
    registered = datetime(2026, 11, 2, 12, 1, tzinfo=timezone.utc)
    runtime_loaded = datetime(2026, 11, 2, 12, 3, tzinfo=timezone.utc)

    assert not is_future_cohort_start(frozen, frozen, registered, runtime_loaded)
    assert not is_future_cohort_start(registered, frozen, registered, runtime_loaded)
    assert not is_future_cohort_start(runtime_loaded, frozen, registered, runtime_loaded)
    assert is_future_cohort_start(datetime(2026, 11, 2, 12, 2, tzinfo=timezone.utc),
                                  frozen, registered, runtime_loaded) is False
    assert is_future_cohort_start(datetime(2026, 11, 2, 12, 4, tzinfo=timezone.utc),
                                  frozen, registered, runtime_loaded)


def test_control_stage_selection_uses_first_start_four_and_eight_game_rows():
    event_id = "event-1"
    rows = []
    for index, (games_a, games_b) in enumerate(((0, 0), (1, 0), (2, 2),
                                                (3, 3), (4, 4), (5, 4), (6, 6))):
        rows.append(SimpleNamespace(
            event_id=event_id,
            observed_at=datetime(2026, 11, 2, 12, index, tzinfo=timezone.utc),
            forecast_json={"state": {"sets_a": 0, "sets_b": 0,
                                     "games_a": games_a, "games_b": games_b}},
        ))

    chosen = _control_stages(rows)

    assert [row.observed_at.minute for row in chosen.values()] == [0, 2, 4]
