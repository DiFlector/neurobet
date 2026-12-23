from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest

from app.independent_singles_features import (
    _active_v2_metrics,
    _materialize_odds_free_feature_values,
    build_live_match_set_features,
    independent_feature_vector,
)
from app.independent_singles_combat import independent_forecast_provenance
from app.independent_singles_combat import _checkpoint_feature_names
from app.tennis_forecast import ODDS_FREE_FEATURE_NAMES
from contracts.tennis_odds_free import (
    ODDS_FREE_FEATURE_NAMES as SHARED_FEATURE_NAMES,
    ODDS_FREE_CANDIDATE_FEATURE_NAMES,
    ODDS_FREE_CANDIDATE_FEATURE_VERSION,
)
from tennis_adapter.odds_free_features import (
    materialize_odds_free_candidate_v3,
    materialize_odds_free_feature_values,
)
from unittest.mock import patch


def _event(best_of_available_at="2026-11-01T12:00:00+00:00"):
    return SimpleNamespace(metadata_json={"best_of": 3,
                                          "best_of_available_at": best_of_available_at})


def _snapshot():
    return SimpleNamespace(
        score_detail={
            "stats": {"sets_a": 1, "sets_b": 0,
                      "set_lines": [{"games_a": 5, "games_b": 3, "live": True}]},
            "current_game": {"points_a": "30", "points_b": "15", "is_tiebreak": False},
            "server": "player_a",
        },
        sport_state={},
    )


class IndependentSinglesFeatureMaterializerTests(unittest.TestCase):
    def test_training_live_and_replay_share_one_ordered_feature_contract(self):
        self.assertEqual(tuple(ODDS_FREE_FEATURE_NAMES), tuple(SHARED_FEATURE_NAMES))
        self.assertIs(_materialize_odds_free_feature_values, materialize_odds_free_feature_values)

    def test_shared_materializer_preserves_v2_contract_and_priors(self):
        values = _materialize_odds_free_feature_values(
            _event(), _snapshot(), datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc),
            {"a": {"elo": {"overall": 1600}, "recent": {"days_90": {"wins": 4, "matches": 6}},
                   "overall": {"matches": 8}}, "b": None},
            {"a": (100, 62)},
        )

        self.assertEqual(set(values), set(ODDS_FREE_FEATURE_NAMES))
        vector = tuple(float(values[name]) for name in ODDS_FREE_FEATURE_NAMES)
        self.assertEqual(len(vector), 26)
        self.assertEqual(values["elo_a"], 1600)
        self.assertEqual(values["elo_diff"], 100)
        self.assertAlmostEqual(values["win_rate_90d_a"], 5 / 8)
        self.assertEqual(values["match_count_a"], 8)
        self.assertEqual(values["player_metrics_missing_a"], 0.0)
        self.assertEqual(values["player_metrics_missing_b"], 1.0)
        self.assertAlmostEqual(values["serve_sample_weight_a"], 1 / 3)
        self.assertEqual((values["sets_a"], values["games_a"]), (1, 5))
        self.assertEqual((values["points_a"], values["points_b"]), (2, 1))
        self.assertEqual((values["server_a"], values["server_unknown"]), (1.0, 0.0))
        self.assertEqual((values["sets_to_win"], values["match_format_known"]), (2, 1.0))

    def test_candidate_v3_uses_only_confirmed_canonical_pit_metrics(self):
        cutoff = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        row = {
            "canonical_player_id": "canonical-a",
            "canonical_metric_snapshot_id": "snapshot-a",
            "canonical_metrics_available_at": "2026-11-01T12:00:00Z",
            "canonical_identity_available_at": "2026-10-30T12:00:00Z",
            "identity_available_at": "2026-10-31T12:00:00Z",
            "canonical_metrics_digest": "digest-a",
            "canonical_metrics": {
                "elo": {"overall": 1610, "by_surface": {"clay": 1640}},
                "overall": {"matches": 32},
                "recent": {"days_90": {"wins": 8, "matches": 10}},
                "recent_by_surface": {"clay": {"days_90": {"wins": 4, "matches": 5}}},
                "serve": {"adjusted_rate": .67, "sample_points": 500},
                "return": {"adjusted_rate": .41, "sample_points": 480},
            },
            "ranking": {"rank": 14, "available_at": "2026-11-01T11:00:00Z"},
        }
        candidate = materialize_odds_free_candidate_v3({"a": row, "b": {}}, "clay", cutoff, cutoff)
        vector = candidate["feature_vector"]
        self.assertEqual(candidate["contract_version"], ODDS_FREE_CANDIDATE_FEATURE_VERSION)
        self.assertEqual(tuple(vector), tuple(ODDS_FREE_CANDIDATE_FEATURE_NAMES))
        self.assertEqual((vector["elo_overall_a"], vector["elo_surface_a"], vector["rank_a"]),
                         (1610.0, 1640.0, 14.0))
        self.assertEqual((vector["serve_sample_points_a"], vector["return_sample_points_a"]), (500.0, 480.0))
        self.assertEqual(vector["surface_form_wins_a"], 4.0)
        self.assertEqual(vector["history_missing_a"], 0.0)
        self.assertEqual(vector["history_missing_b"], 1.0)
        self.assertEqual((vector["elo_overall_missing_a"], vector["elo_overall_missing_b"]), (0.0, 1.0))
        self.assertEqual(candidate["source_observations"][0]["snapshot_id"], "snapshot-a")

    def test_live_match_set_accepts_contract_keyed_player_vector(self):
        cutoff = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        candidate = materialize_odds_free_candidate_v3({}, None, None, cutoff)
        keyed_values = dict(reversed(list(candidate["feature_vector"].items())))
        source = {
            "kind": "research_candidate_feature_vector",
            "contract_version": candidate["contract_version"],
            "available_at": candidate["feature_cutoff_timestamp"],
            "feature_names": candidate["feature_names"],
            "feature_vector": keyed_values,
            "missingness": candidate["missingness"],
            "source_observations": candidate["source_observations"],
        }
        with patch(
            "app.independent_singles_features.build_live_features",
            return_value=({"sets_a": 0.0}, cutoff, [source]),
        ):
            state, values, observed_at, sources = build_live_match_set_features(
                None, None, [], cutoff,
            )

        self.assertEqual(state, {"sets_a": 0.0})
        self.assertEqual(observed_at, cutoff)
        self.assertEqual(tuple(values), tuple(ODDS_FREE_CANDIDATE_FEATURE_NAMES))
        self.assertEqual(values["elo_overall_a"], 1500.0)
        self.assertEqual(sources, [source])

    def test_candidate_v3_drops_late_sources_and_unknown_surface(self):
        cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        row = {
            "canonical_player_id": "canonical-a", "canonical_metric_snapshot_id": "late",
            "canonical_metrics_available_at": "2026-11-01T12:01:00Z",
            "canonical_identity_available_at": "2026-10-30T12:00:00Z",
            "identity_available_at": "2026-11-01T11:00:00Z",
            "canonical_metrics": {"elo": {"overall": 1900}, "overall": {"matches": 100}},
        }
        candidate = materialize_odds_free_candidate_v3({"a": row}, "grass", None, cutoff)
        vector = candidate["feature_vector"]
        self.assertEqual(vector["elo_overall_a"], 1500.0)
        self.assertEqual(vector["history_matches_a"], 0.0)
        self.assertEqual(vector["history_missing_a"], 1.0)
        self.assertEqual(vector["elo_overall_missing_a"], 1.0)
        self.assertEqual(vector["surface_known"], 0.0)
        self.assertEqual(vector["surface_grass"], 0.0)
        self.assertEqual(candidate["source_observations"][0]["reason"],
                         "canonical_metric_or_identity_after_cutoff")

    def test_candidate_v3_rejects_future_confirmed_alias_and_surface(self):
        cutoff = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        row = {
            "canonical_player_id": "canonical-a", "canonical_metric_snapshot_id": "snapshot-a",
            "canonical_metrics_available_at": "2026-11-01T11:00:00Z",
            "canonical_identity_available_at": "2026-11-01T12:01:00Z",
            "identity_available_at": "2026-11-01T10:00:00Z",
            "canonical_metrics": {"elo": {"overall": 1750}, "overall": {"matches": 20}},
        }
        candidate = materialize_odds_free_candidate_v3(
            {"a": row}, "hard", "2026-11-01T12:01:00Z", cutoff,
        )
        vector = candidate["feature_vector"]
        self.assertEqual(vector["elo_overall_a"], 1500.0)
        self.assertEqual(vector["surface_known"], 0.0)
        self.assertEqual(candidate["source_observations"][0]["reason"],
                         "canonical_metric_or_identity_after_cutoff")

    def test_shared_materializer_does_not_use_future_match_format(self):
        values = _materialize_odds_free_feature_values(
            _event("2026-11-01T12:02:00+00:00"), _snapshot(),
            datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc), {}, {},
        )
        self.assertEqual(values["sets_to_win"], 0)
        self.assertEqual(values["match_format_known"], 0.0)

    def test_active_v2_vector_does_not_consume_canonical_candidate_metrics(self):
        self.assertIsNone(_active_v2_metrics({"canonical_metrics": {
            "elo": {"overall": 1900}, "serve": {"adjusted_rate": .9, "sample_points": 900},
        }}))
        self.assertEqual(_active_v2_metrics({"metrics": {"elo": {"overall": 1600}}}),
                         {"elo": {"overall": 1600}})

    def test_live_inference_vector_is_exact_contract_at_score_snapshot_time(self):
        cutoff = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        values = {name: index for index, name in enumerate(ODDS_FREE_FEATURE_NAMES)}
        values["legacy_market_feature"] = 999
        vector = independent_feature_vector("event-1", values, cutoff)
        self.assertEqual(vector.feature_version, "tennis_odds_free_v2")
        self.assertEqual(vector.feature_cutoff_timestamp, cutoff)
        self.assertEqual(set(vector.features), set(ODDS_FREE_FEATURE_NAMES))
        self.assertNotIn("legacy_market_feature", vector.features)
        with self.assertRaisesRegex(ValueError, "independent_feature_vector_incomplete"):
            independent_feature_vector("event-1", {}, cutoff)

    def test_decision_provenance_keeps_model_cutoff_and_later_quote_time_separate(self):
        from app.main import _decision_provenance

        cutoff = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        decision_at = datetime(2026, 11, 1, 12, 1, 10, tzinfo=timezone.utc)
        values = {name: float(index) for index, name in enumerate(ODDS_FREE_FEATURE_NAMES)}
        vector = independent_feature_vector("event-1", values, cutoff)
        predictor = SimpleNamespace(
            checkpoint_path="/does/not/exist/checkpoint.joblib",
            checkpoint_data={"kind": "independent_singles_v2", "feature_schema_version": "tennis_odds_free_v2",
                             "feature_names": list(ODDS_FREE_FEATURE_NAMES), "version_tag": "tennis_v1.0.0"},
        )
        state = SimpleNamespace(id="state-1", observed_at=cutoff, raw_hash="state-hash")
        quote = SimpleNamespace(id="odds-1", observed_at=decision_at - timedelta(seconds=1),
                                market_type="match_winner", line_value=0, outcome="player_a")
        provenance = _decision_provenance(
            predictor, vector, [state], [quote], decision_at.isoformat(), market="match_winner",
        )
        self.assertEqual(provenance["feature_cutoff_timestamp"], cutoff.isoformat())
        self.assertEqual(list(provenance["model_input_vector"]), list(ODDS_FREE_FEATURE_NAMES))
        self.assertEqual([row["kind"] for row in provenance["source_observations"]],
                         ["event_state_snapshot", "odds_snapshot"])

    def test_tiebreak_uses_numeric_points_and_current_server(self):
        snapshot = _snapshot()
        snapshot.score_detail["stats"]["set_lines"] = [
            {"games_a": 6, "games_b": 6, "live": True},
        ]
        snapshot.score_detail["current_game"] = {
            "points_a": 5, "points_b": 3, "is_tiebreak": True,
        }
        snapshot.score_detail["server"] = "player_b"
        values = materialize_odds_free_feature_values(
            _event(), snapshot, datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc), {}, {},
        )
        self.assertEqual((values["points_a"], values["points_b"]), (5, 3))
        self.assertEqual(values["is_tiebreak"], 1.0)
        self.assertEqual((values["server_a"], values["server_b"], values["server_unknown"]),
                         (0.0, 1.0, 0.0))

    def test_set_transition_resets_games_and_repeated_poll_is_idempotent(self):
        at = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        before = _snapshot()
        before_values = materialize_odds_free_feature_values(_event(), before, at, {}, {},)

        after = _snapshot()
        after.score_detail["stats"] = {
            "sets_a": 1, "sets_b": 1,
            "set_lines": [
                {"games_a": 6, "games_b": 3, "live": False},
                {"games_a": 0, "games_b": 0, "live": True},
            ],
        }
        after.score_detail["current_game"] = {"points_a": "0", "points_b": "0"}
        first = materialize_odds_free_feature_values(_event(), after, at, {}, {},)
        repeated = materialize_odds_free_feature_values(_event(), after, at, {}, {},)

        self.assertEqual(first, repeated)
        self.assertEqual((first["sets_a"], first["sets_b"], first["games_a"], first["games_b"]),
                         (1, 1, 0, 0))
        self.assertEqual((before_values["sets_a"], before_values["sets_b"],
                          before_values["games_a"], before_values["games_b"]), (1, 0, 5, 3))

    def test_corrected_score_creates_a_new_vector_without_mutating_old_snapshot(self):
        at = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        original = _snapshot()
        original_values = materialize_odds_free_feature_values(_event(), original, at, {}, {},)
        corrected = _snapshot()
        corrected.score_detail["stats"]["set_lines"][0]["games_a"] = 4
        corrected_values = materialize_odds_free_feature_values(_event(), corrected, at, {}, {},)
        self.assertEqual(original_values["games_a"], 5)
        self.assertEqual(corrected_values["games_a"], 4)

    def test_forecast_provenance_binds_vector_checkpoint_and_causal_sources(self):
        predictor = SimpleNamespace(
            checkpoint_data={"feature_schema_version": "tennis_odds_free_v2",
                             "model_name": "tennis_independent_boosting",
                             "version_tag": "tennis_v1.0.0",
                             "selection_policy_sha256": "c" * 64,
                             "pipeline_source_manifest_sha256": "d" * 64},
            checkpoint_path="/models/winner.joblib",
            checkpoint_sha256="a" * 64,
        )
        moment = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        values = {name: float(index) for index, name in enumerate(ODDS_FREE_FEATURE_NAMES)}
        candidate_vector = {name: 0.0 for name in ODDS_FREE_CANDIDATE_FEATURE_NAMES}
        provenance = independent_forecast_provenance(
            predictor, values, moment,
            [{"kind": "event_state_snapshot", "available_at": "2026-11-01T12:00:00Z"},
             {"kind": "research_candidate_feature_vector", "contract_version": ODDS_FREE_CANDIDATE_FEATURE_VERSION,
              "available_at": moment.isoformat(), "feature_names": list(ODDS_FREE_CANDIDATE_FEATURE_NAMES),
              "feature_vector": candidate_vector}],
            SimpleNamespace(id="snapshot-1", observed_at=moment, status="live",
                            raw_hash="b" * 64, raw_object_key="raw/state.json"),
        )
        self.assertEqual(provenance["feature_contract_version"], "tennis_odds_free_v2")
        self.assertEqual(provenance["feature_cutoff_timestamp"], moment.isoformat())
        self.assertEqual(provenance["checkpoint_sha256"], "a" * 64)
        self.assertEqual(provenance["selection_policy_sha256"], "c" * 64)
        self.assertEqual(provenance["pipeline_source_manifest_sha256"], "d" * 64)
        self.assertEqual(list(provenance["feature_vector"]), list(ODDS_FREE_FEATURE_NAMES))
        self.assertEqual(provenance["source_observations"][-1]["id"], "snapshot-1")
        candidate_source = next(row for row in provenance["source_observations"]
                                if row["kind"] == "research_candidate_feature_vector")
        self.assertEqual(candidate_source["feature_vector"], candidate_vector)

    def test_forecast_provenance_rejects_future_sources(self):
        predictor = SimpleNamespace(
            checkpoint_data={"feature_schema_version": "tennis_odds_free_v2"},
            checkpoint_path="/models/winner.joblib",
            checkpoint_sha256="a" * 64,
        )
        moment = datetime(2026, 11, 1, 12, 1, tzinfo=timezone.utc)
        values = {name: 0.0 for name in ODDS_FREE_FEATURE_NAMES}
        with self.assertRaisesRegex(ValueError, "forecast_source_after_feature_cutoff"):
            independent_forecast_provenance(
                predictor, values, moment,
                [{"kind": "ranking_snapshot", "available_at": "2026-11-01T12:02:00Z"}],
            )

    def test_legacy_versioned_contract_can_recover_order_but_match_set_requires_explicit_order(self):
        self.assertEqual(
            _checkpoint_feature_names({"feature_schema_version": "tennis_odds_free_v2"}),
            tuple(ODDS_FREE_FEATURE_NAMES),
        )
        with self.assertRaisesRegex(ValueError, "independent_checkpoint_feature_names_missing"):
            _checkpoint_feature_names({"feature_schema_version": "tennis_independent_match_set_v1"})


if __name__ == "__main__":
    unittest.main()
