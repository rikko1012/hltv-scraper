"""Underdog pick'em lines from ``api.underdogfantasy.com``.

One public request returns the whole pre-game board (~11k lines, ~30 MB unzipped):
``over_under_lines`` -> ``over_under.appearance_stat.appearance_id`` -> ``appearances``
-> ``players`` (name, sport) and ``games`` / ``solo_games`` (matchup, start time).
No login, browser or Selenium needed.
"""

from __future__ import annotations

import re

from . import Prop, get_json, normalize_sport, parse_time, plain, to_float

URL = "https://api.underdogfantasy.com/v1/over_under_lines"
BOOK = "underdog"


# Our sport names -> Underdog's `sport_id`; `?sport_id=CS` returns ~50 KB instead of the ~30 MB board
SPORT_IDS = {"CS2": "CS", "LOL": "LOL", "VAL": "VAL", "DOTA2": "DOTA2", "COD": "COD", "R6": "R6",
             "SOCCER": "FIFA"}


def fetch(url: str = URL, timeout: float = 90.0, sport: str | None = None) -> dict:
    if sport:
        url = f"{url}?sport_id={SPORT_IDS.get(normalize_sport(sport), normalize_sport(sport))}"
    return get_json(url, timeout=timeout, headers={"Origin": "https://underdogfantasy.com",
                                                    "Referer": "https://underdogfantasy.com/"})


def _sides(title: str) -> tuple[str, str]:
    """"Tennessee Titans @ Baltimore Ravens" / "1w Team vs Team Vitality" -> (away, home)."""
    parts = re.split(r"\s+(?:@|vs\.?)\s+", title or "", maxsplit=1)
    return (plain(parts[0]), plain(parts[1])) if len(parts) == 2 else ("", "")


def parse(body: dict) -> list[Prop]:
    appearances = {a["id"]: a for a in body.get("appearances", [])}
    players = {p["id"]: p for p in body.get("players", [])}
    games = {g["id"]: g for g in body.get("games", [])}
    solo_games = {g["id"]: g for g in body.get("solo_games", [])}

    props = []
    for line in body.get("over_under_lines", []):
        if line.get("status") != "active":
            continue
        over_under = line.get("over_under") or {}
        stat = over_under.get("appearance_stat") or {}
        appearance = appearances.get(stat.get("appearance_id"))
        value = to_float(line.get("stat_value"))
        if appearance is None or value is None:
            continue
        player = players.get(appearance.get("player_id"), {})
        name = plain(" ".join(filter(None, [player.get("first_name"), player.get("last_name")])))

        team = opponent = matchup = ""
        start = None
        if appearance.get("match_type") == "Game" and appearance.get("match_id") in games:
            game = games[appearance["match_id"]]
            matchup = plain(game.get("full_team_names_title") or game.get("title"))
            away, home = _sides(matchup)
            if appearance.get("team_id") == game.get("home_team_id"):
                team, opponent = home, away
            elif appearance.get("team_id") == game.get("away_team_id"):
                team, opponent = away, home
            start = parse_time(game.get("scheduled_at"))
        elif appearance.get("match_type") == "SoloGame" and appearance.get("match_id") in solo_games:
            game = solo_games[appearance["match_id"]]
            matchup = plain(game.get("title"))
            home_name = re.sub(r"^\(\d+\)\s*", "", plain(game.get("home_player_name")))
            away_name = re.sub(r"^\(\d+\)\s*", "", plain(game.get("away_player_name")))
            opponent = away_name if appearance.get("player_id") == game.get("home_player_id") else home_name
            start = parse_time(game.get("scheduled_at"))
        # "Series" appearances are season-long props (e.g. NBA regular season PPG): no game

        payouts = {o.get("choice"): to_float(o.get("payout_multiplier")) for o in line.get("options", [])
                   if o.get("status", "active") == "active"}
        higher, lower = payouts.get("higher"), payouts.get("lower")
        sport_id = player.get("sport_id") or ""
        props.append(Prop(
            book=BOOK,
            sport=normalize_sport(sport_id),
            league=sport_id,
            player=name,
            team=team,
            opponent=opponent,
            matchup=matchup,
            stat=stat.get("display_stat") or "",
            line=value,
            odds_type="standard" if higher in (1.0, None) and lower in (1.0, None) else "alt",
            higher=higher,
            lower=lower,
            start_time=start,
            line_id=line.get("id", ""),
            updated_at=line.get("updated_at") or "",
        ))
    return props


def scrape(sports: list[str] | None = None, url: str = URL) -> list[Prop]:
    """The whole board, or only ``sports`` (one small request each)."""
    if not sports:
        return parse(fetch(url))
    props, seen = [], set()
    for sport in sports:
        for prop in parse(fetch(url, sport=sport)):
            if prop.line_id not in seen:
                seen.add(prop.line_id)
                props.append(prop)
    return props
