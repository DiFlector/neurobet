"""Shared causal feature materialization for odds-free tennis v2."""
from datetime import datetime, timezone


def materialize_odds_free_candidate_v3(metric_values_by_side, surface, surface_available_at,
                                       feature_cutoff):
    """Build a research-only canonical-metrics vector from PIT-eligible rows.

    This contract is deliberately separate from v2. Missing evidence is encoded
    with explicit masks and contract priors; no player statistics are inferred.
    """
    from contracts.tennis_odds_free import (
        ODDS_FREE_CANDIDATE_FEATURE_NAMES,
        ODDS_FREE_CANDIDATE_FEATURE_VERSION,
    )

    def as_utc(value):
        if value is None:
            return None
        try:
            if isinstance(value, str):
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None

    cutoff = as_utc(feature_cutoff)
    surface_at = as_utc(surface_available_at)
    normalized_surface = str(surface or "").strip().casefold().replace("_", " ")
    surface_aliases = {
        "hard": "hard", "hard court": "hard", "clay": "clay", "red clay": "clay",
        "grass": "grass", "carpet": "carpet", "indoor carpet": "carpet",
    }
    surface_key = surface_aliases.get(normalized_surface)
    surface_known = bool(surface_key and surface_at and cutoff and surface_at <= cutoff)
    if not surface_known:
        surface_key = None

    side_data = {}
    refs = []
    for side in ("a", "b"):
        row = metric_values_by_side.get(side) or {}
        row = row if isinstance(row, dict) else {}
        canonical = row.get("canonical_metrics") or {}
        canonical = canonical if isinstance(canonical, dict) else {}
        available_at = as_utc(row.get("canonical_metrics_available_at"))
        canonical_identity_at = as_utc(row.get("canonical_identity_available_at"))
        identity_at = as_utc(row.get("identity_available_at"))
        eligible = bool(
            cutoff and available_at and available_at <= cutoff
            and identity_at and identity_at <= cutoff
            and canonical_identity_at and canonical_identity_at <= cutoff
            and row.get("canonical_metric_snapshot_id")
            and row.get("canonical_player_id")
        )
        if not eligible:
            canonical = {}
            if row.get("canonical_metric_snapshot_id"):
                reason = "canonical_metric_or_identity_after_cutoff"
            else:
                reason = "no_confirmed_canonical_metric_snapshot"
            refs.append({"side": side, "snapshot_id": None, "available_at": None,
                         "history_digest": None, "reason": reason})
        else:
            refs.append({"side": side, "snapshot_id": str(row["canonical_metric_snapshot_id"]),
                         "available_at": available_at.isoformat(),
                         "identity_available_at": identity_at.isoformat(),
                         "canonical_identity_available_at": canonical_identity_at.isoformat(),
                         "canonical_player_id": str(row["canonical_player_id"]),
                         "history_digest": row.get("canonical_metrics_digest")})

        elo = canonical.get("elo") if isinstance(canonical.get("elo"), dict) else {}
        overall = elo.get("overall")
        by_surface = elo.get("by_surface") if isinstance(elo.get("by_surface"), dict) else {}
        surface_elo = by_surface.get(surface_key) if surface_key else None
        overall = float(overall) if isinstance(overall, (int, float)) else 1500.0
        surface_elo = float(surface_elo) if isinstance(surface_elo, (int, float)) else overall
        recent_root = canonical.get("recent") if isinstance(canonical.get("recent"), dict) else {}
        recent = recent_root.get("days_90") if isinstance(recent_root.get("days_90"), dict) else {}
        surface_root = canonical.get("recent_by_surface") if isinstance(canonical.get("recent_by_surface"), dict) else {}
        surface_recent_root = surface_root.get(surface_key, {}) if surface_key else {}
        surface_recent = surface_recent_root.get("days_90", {}) if isinstance(surface_recent_root, dict) else {}
        overall_root = canonical.get("overall") if isinstance(canonical.get("overall"), dict) else {}

        def count(source, key):
            value = source.get(key, 0) if isinstance(source, dict) else 0
            return max(0, int(value)) if isinstance(value, (int, float)) else 0

        side_data[side] = {
            "elo_overall": overall,
            "elo_overall_missing": not bool(eligible and isinstance(elo.get("overall"), (int, float))),
            "elo_surface": surface_elo,
            "elo_surface_missing": not bool(surface_key and isinstance(by_surface.get(surface_key), (int, float))),
            "history_missing": not bool(eligible and isinstance(overall_root.get("matches"), (int, float))),
            "history_matches": count(overall_root, "matches"),
            "form_missing": not bool(eligible and recent),
            "form_wins": count(recent, "wins"), "form_matches": count(recent, "matches"),
            "surface_form_missing": not bool(eligible and surface_key and surface_recent),
            "surface_wins": count(surface_recent, "wins"), "surface_matches": count(surface_recent, "matches"),
            "serve_rate": None, "serve_points": 0,
            "return_rate": None, "return_points": 0,
            "rank": 0,
            "rank_missing": True,
        }
        for kind in ("serve", "return"):
            source = canonical.get(kind) if isinstance(canonical.get(kind), dict) else {}
            points_key = "sample_points" if "sample_points" in source else "points"
            points = count(source, points_key)
            rate = source.get("adjusted_rate")
            if not isinstance(rate, (int, float)):
                numerator = source.get("points_won")
                denominator = source.get("points")
                rate = (float(numerator) / float(denominator)
                        if isinstance(numerator, (int, float)) and isinstance(denominator, (int, float))
                        and denominator > 0 and 0 <= numerator <= denominator else None)
            side_data[side][f"{kind}_rate"] = float(rate) if isinstance(rate, (int, float)) and 0 <= rate <= 1 else None
            side_data[side][f"{kind}_points"] = points
        ranking = row.get("ranking") or {}
        rank_at = as_utc(ranking.get("available_at")) if isinstance(ranking, dict) else None
        if (eligible and isinstance(ranking, dict) and ranking.get("rank") is not None
                and rank_at and rank_at <= cutoff and ranking.get("ranking_status", "ranked") == "ranked"):
            try:
                rank = int(ranking["rank"])
                if rank > 0:
                    side_data[side]["rank"] = rank
                    side_data[side]["rank_missing"] = False
            except (ValueError, TypeError, OverflowError):
                pass

    a, b = side_data["a"], side_data["b"]
    values = {
        "elo_overall_a": a["elo_overall"], "elo_overall_b": b["elo_overall"],
        "elo_overall_diff": a["elo_overall"] - b["elo_overall"],
        "elo_overall_missing_a": float(a["elo_overall_missing"]),
        "elo_overall_missing_b": float(b["elo_overall_missing"]),
        "elo_surface_a": a["elo_surface"], "elo_surface_b": b["elo_surface"],
        "elo_surface_diff": a["elo_surface"] - b["elo_surface"],
        "elo_surface_missing_a": float(a["elo_surface_missing"]),
        "elo_surface_missing_b": float(b["elo_surface_missing"]),
        "history_missing_a": float(a["history_missing"]), "history_missing_b": float(b["history_missing"]),
        "history_matches_a": a["history_matches"], "history_matches_b": b["history_matches"],
        "form_90d_missing_a": float(a["form_missing"]), "form_90d_missing_b": float(b["form_missing"]),
        "form_90d_wins_a": a["form_wins"], "form_90d_wins_b": b["form_wins"],
        "form_90d_matches_a": a["form_matches"], "form_90d_matches_b": b["form_matches"],
        "surface_form_wins_a": a["surface_wins"], "surface_form_wins_b": b["surface_wins"],
        "surface_form_matches_a": a["surface_matches"], "surface_form_matches_b": b["surface_matches"],
        "surface_form_missing_a": float(a["surface_form_missing"]),
        "surface_form_missing_b": float(b["surface_form_missing"]),
        "serve_adjusted_rate_a": a["serve_rate"] if a["serve_rate"] is not None else 0.62,
        "serve_adjusted_rate_b": b["serve_rate"] if b["serve_rate"] is not None else 0.62,
        "serve_sample_points_a": a["serve_points"], "serve_sample_points_b": b["serve_points"],
        "serve_missing_a": float(a["serve_rate"] is None), "serve_missing_b": float(b["serve_rate"] is None),
        "return_adjusted_rate_a": a["return_rate"] if a["return_rate"] is not None else 0.38,
        "return_adjusted_rate_b": b["return_rate"] if b["return_rate"] is not None else 0.38,
        "return_sample_points_a": a["return_points"], "return_sample_points_b": b["return_points"],
        "return_missing_a": float(a["return_rate"] is None), "return_missing_b": float(b["return_rate"] is None),
        "rank_a": a["rank"], "rank_b": b["rank"],
        "rank_missing_a": float(a["rank_missing"]), "rank_missing_b": float(b["rank_missing"]),
        "surface_known": float(surface_known),
        "surface_hard": float(surface_key == "hard"), "surface_clay": float(surface_key == "clay"),
        "surface_grass": float(surface_key == "grass"), "surface_carpet": float(surface_key == "carpet"),
    }
    names = ODDS_FREE_CANDIDATE_FEATURE_NAMES
    if set(values) != set(names) or any(not isinstance(values[name], (int, float)) for name in names):
        raise ValueError("invalid_odds_free_candidate_v3_vector")
    missingness = {name: bool(values[name]) for name in names if name.endswith("_missing")}
    missingness.update({"surface_unknown": not surface_known})
    return {
        "contract_version": ODDS_FREE_CANDIDATE_FEATURE_VERSION,
        "feature_names": list(names),
        "feature_vector": {name: float(values[name]) for name in names},
        "missingness": missingness,
        "source_observations": refs,
        "feature_cutoff_timestamp": cutoff.isoformat() if cutoff else None,
    }

def _point_order(value) -> int | None:
    return {"0": 0, "00": 0, "15": 1, "30": 2, "40": 3, "A": 4, "AD": 4, "ADV": 4}.get(str(value).strip().upper())

def materialize_odds_free_feature_values(event, snapshot, snapshot_at,
                                         metric_values_by_side, serve_values_by_side,
                                         event_attributes=None):
    """Materialize v2; unknown format and missingness are explicit feature values."""
    detail = snapshot.score_detail if isinstance(snapshot.score_detail, dict) else {}
    sport = snapshot.sport_state if isinstance(snapshot.sport_state, dict) else {}
    stats = detail.get("stats") if isinstance(detail.get("stats"), dict) else sport.get("stats", {})
    stats = stats if isinstance(stats, dict) else {}
    lines = stats.get("set_lines") if isinstance(stats.get("set_lines"), list) else []
    live_line = next((row for row in reversed(lines) if isinstance(row, dict) and row.get("live")), {})
    game = detail.get("current_game") if isinstance(detail.get("current_game"), dict) else {}
    values = {}

    side_features = {}
    for side in ("a", "b"):
        payload = metric_values_by_side.get(side)
        payload = payload if isinstance(payload, dict) else {}
        elo = payload.get("elo") if isinstance(payload.get("elo"), dict) else {}
        recent = payload.get("recent") if isinstance(payload.get("recent"), dict) else {}
        recent90 = recent.get("days_90") if isinstance(recent.get("days_90"), dict) else {}
        overall = payload.get("overall") if isinstance(payload.get("overall"), dict) else {}
        serve = serve_values_by_side.get(side)
        points, points_won = serve if serve else (0.0, 0.0)
        points, points_won = float(points or 0), float(points_won or 0)
        rate = ((points_won + 0.62 * 200.0) / (points + 200.0)) if points > 0 else 0.62
        side_features[side] = {
            "elo": float(elo.get("overall", 1500.0)),
            "win_rate": (float(recent90.get("wins", 0)) + 1.0) / (float(recent90.get("matches", 0)) + 2.0),
            "matches": int(overall.get("matches", 0) or 0),
            "missing": not bool(payload),
            "serve_rate": min(0.90, max(0.35, rate)),
            "serve_weight": min(0.95, points / (points + 200.0)) if points > 0 else 0.0,
        }
    a, b = side_features["a"], side_features["b"]
    values.update({
        "elo_a": a["elo"], "elo_b": b["elo"], "elo_diff": a["elo"] - b["elo"],
        "win_rate_90d_a": a["win_rate"], "win_rate_90d_b": b["win_rate"],
        "win_rate_90d_diff": a["win_rate"] - b["win_rate"],
        "match_count_a": a["matches"], "match_count_b": b["matches"],
        "player_metrics_missing_a": a["missing"], "player_metrics_missing_b": b["missing"],
        "serve_probability_a": a["serve_rate"], "serve_probability_b": b["serve_rate"],
        "serve_sample_weight_a": a["serve_weight"], "serve_sample_weight_b": b["serve_weight"],
    })
    try:
        values.update({"games_a": int(live_line["games_a"]), "games_b": int(live_line["games_b"])})
        values.update({"sets_a": int(stats.get("sets_a", detail.get("sets_a", 0))),
                       "sets_b": int(stats.get("sets_b", detail.get("sets_b", 0)))})
        tie = bool(game.get("is_tiebreak") or sport.get("tiebreak") or
                   (values["games_a"] == values["games_b"] == 6))
        if tie:
            values["points_a"], values["points_b"] = int(game.get("points_a")), int(game.get("points_b"))
        else:
            pa, pb = _point_order(game.get("points_a")), _point_order(game.get("points_b"))
            if pa is None or pb is None:
                raise ValueError("point_score_missing")
            values["points_a"], values["points_b"] = pa, pb
        server = detail.get("server") or sport.get("server")
        server = {"player_a": "a", "player_b": "b", "a": "a", "b": "b"}.get(str(server).casefold())
        values.update({"server_a": server == "a", "server_b": server == "b",
                       "server_unknown": server not in {"a", "b"}, "is_tiebreak": tie})
    except (KeyError, TypeError, ValueError):
        for key in ("sets_a", "sets_b", "games_a", "games_b", "points_a", "points_b",
                    "server_a", "server_b", "server_unknown", "is_tiebreak"):
            values.pop(key, None)

    metadata = dict(event.metadata_json) if isinstance(event.metadata_json, dict) else {}
    for attr, observation in (event_attributes or {}).items():
        metadata[attr] = observation.value_json.get("value")
        metadata[f"{attr}_available_at"] = observation.available_at.isoformat()
    raw_format_at = metadata.get("best_of_available_at")
    try:
        format_at = datetime.fromisoformat(str(raw_format_at).replace("Z", "+00:00")) if raw_format_at else None
        if format_at and format_at.tzinfo is None:
            format_at = format_at.replace(tzinfo=timezone.utc)
        best_of = int(metadata.get("best_of"))
        if best_of not in (3, 5) or format_at is None or format_at > snapshot_at:
            best_of = None
    except (TypeError, ValueError, OverflowError):
        best_of = None
    values["sets_to_win"] = best_of // 2 + 1 if best_of is not None else 0
    values["match_format_known"] = best_of is not None
    return {key: float(value) if isinstance(value, bool) else value for key, value in values.items()}


