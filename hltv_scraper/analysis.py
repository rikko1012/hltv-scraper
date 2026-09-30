"""Fantasy spreadsheet and player performance scoring built from the database."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

# Weights for the combined performance score (sum to 1). Round swing takes the
# place of the retired "HLTV Impact" stat used by Rating 2.x.
PERFORMANCE_WEIGHTS = {"winrate": 0.3, "kd_ratio": 0.3, "rating": 0.2, "round_swing": 0.2}


def rating_to_points(rating):
    """HLTV fantasy awards 50 points per 1.00 of rating above/below 1.00."""
    return (pd.to_numeric(rating, errors="coerce") - 1) * 50


def performance_score(df: pd.DataFrame, weights: dict[str, float] = PERFORMANCE_WEIGHTS) -> pd.Series:
    """Min-max normalise each stat to 0..1 across players and combine with weights."""
    score = pd.Series(0.0, index=df.index)
    for column, weight in weights.items():
        values = pd.to_numeric(df[column], errors="coerce").astype(float)
        spread = values.max() - values.min()
        normalised = (values - values.min()) / spread if spread else values * 0 + 0.5
        score += weight * normalised.fillna(0)
    return score.round(3)


def player_performance(db, months: int = 3, min_maps: int = 10, team_ids: list[int] | None = None,
                       start_date: date | None = None) -> pd.DataFrame:
    df = db.query(
        "player_performance",
        months=months,
        min_maps=min_maps,
        teamids=team_ids,
        start_date=start_date or date.today(),
    )
    if df.empty:
        return df
    df.insert(0, "score_performance", performance_score(df))
    return df.sort_values("score_performance", ascending=False).reset_index(drop=True)


def _ratings(db, fantasy_id: int, suffix: str = "", **filters) -> pd.DataFrame:
    params = {"vs": None, "event_only": False, "win": None, **filters}
    df = db.query("fantasy_ratings", fantasyid=fantasy_id, **params)
    df = df.astype({"avg_rating": float, "stddev_rating": float})
    return df.set_index("playerid").add_suffix(suffix)


def fantasy_sheets(db, fantasy_id: int, months: int = 3) -> dict[str, pd.DataFrame]:
    """Build the draft overview and head-to-head tables for one fantasy league."""
    picks = db.frame(
        "SELECT f.playerid, p.name AS player, f.teamid, t.name AS team, f.cost "
        "FROM fantasies f JOIN players p USING (playerid) JOIN teams t USING (teamid) "
        "WHERE f.fantasyid = %(id)s ORDER BY t.name, f.cost DESC",
        {"id": fantasy_id},
    )
    if picks.empty:
        raise ValueError(f"fantasy {fantasy_id} not found - import it first")
    common = {"months": months}

    overview = picks.set_index("playerid")
    overview = overview.join(_ratings(db, fantasy_id, **common))
    overview = overview.join(_ratings(db, fantasy_id, "_event", event_only=True, **common))
    overview = overview.join(_ratings(db, fantasy_id, "_win", win=True, **common))
    overview = overview.join(_ratings(db, fantasy_id, "_lose", win=False, **common))
    overview = overview.drop(columns=["stddev_rating", "stddev_rating_event"])

    overview["avg_points"] = rating_to_points(overview["avg_rating"])
    overview["avg_points_event"] = rating_to_points(overview["avg_rating_event"])
    overview["avg_points_win"] = rating_to_points(overview["avg_rating_win"])
    overview["avg_points_lose"] = rating_to_points(overview["avg_rating_lose"])
    overview["stddev_points_win"] = overview["stddev_rating_win"] * 50
    overview["stddev_points_lose"] = overview["stddev_rating_lose"] * 50
    overview["rating/cost"] = (200 * overview["avg_rating"] / overview["cost"]).round(3)
    overview["avg_points/$"] = (overview["avg_points"] / overview["cost"]).round(3)
    overview["avg_points/$_event"] = (overview["avg_points_event"] / overview["cost"]).round(3)
    overview = overview.reset_index()

    # Team vs team series win rate, "62.5 (8)" = 62.5 % over 8 series.
    teams = picks[["teamid", "team"]].drop_duplicates().itertuples(index=False)
    teams = list(teams)
    team_h2h = pd.DataFrame(index=[t.team for t in teams], columns=[t.team for t in teams], dtype=object)
    player_h2h = picks[["playerid", "player", "team", "cost"]].set_index("playerid")
    for team in teams:
        for opponent in teams:
            if team.teamid == opponent.teamid:
                continue
            wr = db.query("winrate", teamid=team.teamid, opponentid=opponent.teamid, mapid=0, **common)
            if not wr.empty:
                row = wr.iloc[0]
                team_h2h.loc[team.team, opponent.team] = f"{row.win_prct} ({row.n_games})"
        vs = _ratings(db, fantasy_id, vs=team.teamid, **common)
        player_h2h[f"vs {team.team}"] = vs["avg_rating"]
    team_h2h.index.name = "Team \\ Opponent"

    return {
        "Overview": overview,
        "Head to Head Teams": team_h2h.reset_index(),
        "Head to Head Players": player_h2h.reset_index(),
    }


def write_workbook(sheets: dict[str, pd.DataFrame], path: str | Path) -> Path:
    """Write sheets to .xlsx (openpyxl) or .ods (odfpy), chosen by extension."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = "odf" if path.suffix == ".ods" else "openpyxl"
    with pd.ExcelWriter(path, engine=engine) as writer:
        for name, df in sheets.items():
            df.to_excel(writer, sheet_name=name[:31], index=False)
    return path
