from datetime import datetime, timezone
from types import SimpleNamespace

from scripts.research.backfill_match_set_shadow_control_snapshots import choose_stage_snapshots


def _forecast(event_id, at, sets_a, sets_b, games_a, games_b):
    return SimpleNamespace(
        event_id=event_id,
        observed_at=at,
        forecast_json={"state": {
            "sets_a": sets_a,
            "sets_b": sets_b,
            "games_a": games_a,
            "games_b": games_b,
        }},
    )


def test_backfill_uses_first_control_snapshot_per_set_stage():
    event_id = "event-1"
    rows = [
        _forecast(event_id, datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc), 0, 0, 0, 0),
        _forecast(event_id, datetime(2026, 11, 2, 10, 5, tzinfo=timezone.utc), 0, 0, 2, 2),
        _forecast(event_id, datetime(2026, 11, 2, 10, 10, tzinfo=timezone.utc), 0, 0, 3, 1),
        _forecast(event_id, datetime(2026, 11, 2, 10, 15, tzinfo=timezone.utc), 0, 0, 4, 1),
        _forecast(event_id, datetime(2026, 11, 2, 10, 20, tzinfo=timezone.utc), 0, 0, 5, 3),
        _forecast(event_id, datetime(2026, 11, 2, 10, 25, tzinfo=timezone.utc), 0, 0, 6, 3),
        _forecast(event_id, datetime(2026, 11, 2, 10, 30, tzinfo=timezone.utc), 1, 0, 0, 0),
    ]

    chosen = choose_stage_snapshots(rows)

    assert [key[1].minute for key in sorted(chosen)] == [0, 5, 20, 30]
    assert len(chosen) == 4


def test_backfill_ignores_completed_set_control_rows():
    event_id = "event-2"
    complete = _forecast(event_id, datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc), 0, 0, 6, 2)
    next_set = _forecast(event_id, datetime(2026, 11, 2, 10, 1, tzinfo=timezone.utc), 1, 0, 0, 0)

    chosen = choose_stage_snapshots([complete, next_set])

    assert list(chosen) == [(event_id, next_set.observed_at)]
