"""Versioned feature names for the odds-free tennis model contract."""

import math

ODDS_FREE_FEATURE_VERSION_V1 = "tennis_odds_free_v1"
ODDS_FREE_FEATURE_VERSION = "tennis_odds_free_v2"
ODDS_FREE_CANDIDATE_FEATURE_VERSION = "tennis_odds_free_v3_candidate"
MATCH_SET_FEATURE_VERSION = "tennis_independent_match_set_v1"

ODDS_FREE_FEATURE_NAMES_V1 = (
    "elo_a", "elo_b", "elo_diff",
    "win_rate_90d_a", "win_rate_90d_b", "win_rate_90d_diff",
    "match_count_a", "match_count_b",
    "player_metrics_missing_a", "player_metrics_missing_b",
    "serve_probability_a", "serve_probability_b",
    "serve_sample_weight_a", "serve_sample_weight_b",
    "sets_a", "sets_b", "games_a", "games_b", "points_a", "points_b",
    "server_a", "server_b", "server_unknown", "is_tiebreak", "sets_to_win",
    "surface_hard", "surface_clay", "surface_grass", "surface_carpet", "surface_unknown",
)
ODDS_FREE_FEATURE_NAMES = ODDS_FREE_FEATURE_NAMES_V1[:25] + ("match_format_known",)
MATCH_SET_STATE_FEATURE_NAMES = ODDS_FREE_FEATURE_NAMES[14:]

# Experimental PIT feature contract. This is diagnostic/research data only;
# the active v2 predictor must never consume it implicitly.
ODDS_FREE_CANDIDATE_FEATURE_NAMES = (
    "elo_overall_a", "elo_overall_b", "elo_overall_diff",
    "elo_overall_missing_a", "elo_overall_missing_b",
    "elo_surface_a", "elo_surface_b", "elo_surface_diff",
    "elo_surface_missing_a", "elo_surface_missing_b",
    "history_missing_a", "history_missing_b",
    "history_matches_a", "history_matches_b",
    "form_90d_missing_a", "form_90d_missing_b",
    "form_90d_wins_a", "form_90d_wins_b",
    "form_90d_matches_a", "form_90d_matches_b",
    "surface_form_wins_a", "surface_form_wins_b",
    "surface_form_matches_a", "surface_form_matches_b",
    "surface_form_missing_a", "surface_form_missing_b",
    "serve_adjusted_rate_a", "serve_adjusted_rate_b",
    "serve_sample_points_a", "serve_sample_points_b",
    "serve_missing_a", "serve_missing_b",
    "return_adjusted_rate_a", "return_adjusted_rate_b",
    "return_sample_points_a", "return_sample_points_b",
    "return_missing_a", "return_missing_b",
    "rank_a", "rank_b", "rank_missing_a", "rank_missing_b",
    "surface_known", "surface_hard", "surface_clay", "surface_grass", "surface_carpet",
)

# The candidate combines current match state with PIT player metrics. This is
# intentionally a separate contract; active v2 checkpoints stay on 26 fields.
MATCH_SET_FEATURE_NAMES = MATCH_SET_STATE_FEATURE_NAMES + ODDS_FREE_CANDIDATE_FEATURE_NAMES


def materialize_match_set_features(state_values, candidate_values):
    """Build the ordered 59-field match/set vector; missing fields fail closed."""
    missing_state = [name for name in MATCH_SET_STATE_FEATURE_NAMES if name not in state_values]
    missing_candidate = [name for name in ODDS_FREE_CANDIDATE_FEATURE_NAMES if name not in candidate_values]
    missing = missing_state + missing_candidate
    if missing:
        raise ValueError("match_set_feature_vector_incomplete:" + ",".join(missing))
    result = {name: float(state_values[name]) for name in MATCH_SET_STATE_FEATURE_NAMES} | {
        name: float(candidate_values[name]) for name in ODDS_FREE_CANDIDATE_FEATURE_NAMES
    }
    invalid = [name for name, value in result.items() if not math.isfinite(value)]
    if invalid:
        raise ValueError("match_set_feature_vector_nonfinite:" + ",".join(invalid))
    return result
