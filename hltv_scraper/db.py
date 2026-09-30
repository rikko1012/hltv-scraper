"""PostgreSQL access. All queries are parameterised; writes are idempotent."""

from __future__ import annotations

import os
from configparser import ConfigParser
from datetime import date
from importlib import resources
from pathlib import Path

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

from .models import FantasyPick, Match, RankedTeam
from .parsers.common import canonical_map_name, map_key

SIDE_IDS = {"total": 0, "ct": 1, "t": 2}
TABLES = (
    "players", "teams", "maps", "sides", "team_rankings", "match_overview",
    "matches", "player_stats", "fantasy_overview", "fantasies",
)


def load_db_config(path: str | None = None, section: str = "postgresql") -> dict:
    """Connection settings from an INI file, or else from environment variables.

    Environment: HLTV_DB_DSN, or DB_HOST / DB_PORT / DB_NAME / DB_USER / DB_PASSWORD.
    """
    if path and Path(path).exists():
        parser = ConfigParser()
        parser.read(path)
        if not parser.has_section(section):
            raise ValueError(f"section [{section}] not found in {path}")
        return dict(parser.items(section))
    if path:
        raise FileNotFoundError(path)
    if os.environ.get("HLTV_DB_DSN"):
        return {"dsn": os.environ["HLTV_DB_DSN"]}
    return {
        "host": os.environ.get("DB_HOST", "localhost"),
        "port": os.environ.get("DB_PORT", "5432"),
        "dbname": os.environ.get("DB_NAME", "hltv"),
        "user": os.environ.get("DB_USER", "postgres"),
        "password": os.environ.get("DB_PASSWORD", ""),
    }


def _query(name: str) -> str:
    return resources.files("hltv_scraper").joinpath("queries", f"{name}.sql").read_text()


class Database:
    def __init__(self, config: dict):
        if "database" in config and "dbname" not in config:  # old database.ini files
            config = {**config, "dbname": config.pop("database")}
        self.con = psycopg2.connect(**config)
        self._map_ids: dict[str, int] | None = None

    @classmethod
    def from_config(cls, path: str | None = None) -> Database:
        return cls(load_db_config(path))

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- schema --------------------------------------------------------------

    def init_schema(self) -> None:
        schema = resources.files("hltv_scraper").joinpath("schema.sql").read_text()
        with self.con, self.con.cursor() as cur:
            cur.execute(schema)

    # -- reads ---------------------------------------------------------------

    def frame(self, sql: str, params: dict | None = None) -> pd.DataFrame:
        with self.con.cursor() as cur:
            cur.execute(sql, params or {})
            cols = [c[0] for c in cur.description]
            return pd.DataFrame(cur.fetchall(), columns=cols)

    def query(self, name: str, **params) -> pd.DataFrame:
        """Run one of the bundled queries in hltv_scraper/queries/."""
        params.setdefault("start_date", date.today())
        params.setdefault("months", 3)
        return self.frame(_query(name), params)

    def table(self, name: str) -> pd.DataFrame:
        if name not in TABLES:
            raise ValueError(f"unknown table {name!r}")
        return self.frame(f"SELECT * FROM {name}")

    def known_match_ids(self) -> set[int]:
        with self.con.cursor() as cur:
            cur.execute("SELECT matchid FROM match_overview")
            return {r[0] for r in cur.fetchall()}

    def team_ids_by_name(self) -> dict[str, int]:
        with self.con.cursor() as cur:
            cur.execute("SELECT name, teamid FROM teams")
            return {name.lower(): tid for name, tid in cur.fetchall()}

    # -- writes --------------------------------------------------------------

    def save_rankings(self, teams: list[RankedTeam], on: date | None = None) -> None:
        on = on or date.today()
        # Entries without a team link are resolved by name against known teams.
        known = self.team_ids_by_name()
        resolved = [
            (t, t.team_id if t.team_id is not None else known.get(t.name.lower())) for t in teams
        ]
        resolved = [(t, tid) for t, tid in resolved if tid is not None]
        if not resolved:
            return
        with self.con, self.con.cursor() as cur:
            self._upsert_teams(cur, [(tid, t.name) for t, tid in resolved if t.team_id is not None])
            execute_values(
                cur,
                "INSERT INTO team_rankings (date, rank, teamid, points) VALUES %s "
                "ON CONFLICT (date, teamid) DO UPDATE SET rank = EXCLUDED.rank, points = EXCLUDED.points",
                [(on, t.rank, tid, t.points) for t, tid in resolved],
            )

    def latest_ranking(self, top: int | None = None) -> pd.DataFrame:
        return self.frame(
            "SELECT r.rank, r.teamid, t.name, r.points FROM team_rankings r JOIN teams t USING (teamid) "
            "WHERE r.date = (SELECT max(date) FROM team_rankings) AND (%(top)s IS NULL OR r.rank <= %(top)s) "
            "ORDER BY r.rank",
            {"top": top},
        )

    def save_match(self, match: Match) -> None:
        """Insert one match and everything scraped from its page in a single transaction."""
        try:
            self._save_match(match)
        except Exception:
            self._map_ids = None  # a rolled-back transaction may have registered a map
            raise

    def _save_match(self, match: Match) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO match_overview (matchid, event, date) VALUES (%s, %s, %s) "
                "ON CONFLICT (matchid) DO UPDATE SET event = EXCLUDED.event, date = EXCLUDED.date",
                (match.match_id, match.event, match.date),
            )
            teams = {match.team1.team_id: match.team1.name, match.team2.team_id: match.team2.name}
            self._upsert_teams(cur, list(teams.items()))
            if match.players:
                execute_values(
                    cur,
                    "INSERT INTO players (playerid, name) VALUES %s "
                    "ON CONFLICT (playerid) DO UPDATE SET name = EXCLUDED.name",
                    sorted(match.players.items()),
                )
            # Team ids from stats tables may belong to neither team only if
            # HLTV markup is broken; make sure the FK target exists anyway.
            extra = {s.team_id for s in match.player_stats} - set(teams)
            if extra:
                raise ValueError(f"match {match.match_id}: stats for unknown team ids {extra}")

            score_rows = {
                (match.match_id, s.team_id, self._map_id(cur, s.map), SIDE_IDS[s.side]): s.score
                for s in match.scores
            }
            if score_rows:
                execute_values(
                    cur,
                    "INSERT INTO matches (matchid, teamid, mapid, sideid, score) VALUES %s "
                    "ON CONFLICT (matchid, teamid, mapid, sideid) DO UPDATE SET score = EXCLUDED.score",
                    [(*k, v) for k, v in score_rows.items()],
                )
            stat_rows = {
                (match.match_id, s.player_id, s.team_id, self._map_id(cur, s.map), SIDE_IDS[s.side]): (
                    s.k, s.d, s.ek, s.ed, s.round_swing, s.adr, s.eadr, s.kast, s.ekast, s.rating,
                )
                for s in match.player_stats
            }
            if stat_rows:
                execute_values(
                    cur,
                    "INSERT INTO player_stats (matchid, playerid, teamid, mapid, sideid, k, d, ek, ed, "
                    "roundswing, adr, eadr, kast, ekast, rating) VALUES %s "
                    "ON CONFLICT (matchid, playerid, teamid, mapid, sideid) DO NOTHING",
                    [(*k, *v) for k, v in stat_rows.items()],
                )

    def save_fantasy(self, picks: list[FantasyPick]) -> list[FantasyPick]:
        """Store a fantasy draft. Returns the picks skipped because their team is unknown."""
        if not picks:
            return []
        team_ids = self.team_ids_by_name()
        known = [p for p in picks if p.team.lower() in team_ids]
        skipped = [p for p in picks if p.team.lower() not in team_ids]
        with self.con, self.con.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO fantasy_overview (fantasyid, name) VALUES %s "
                "ON CONFLICT (fantasyid) DO UPDATE SET name = EXCLUDED.name",
                sorted({(p.fantasy_id, p.title) for p in picks}),
            )
            if known:
                execute_values(
                    cur,
                    "INSERT INTO players (playerid, name) VALUES %s ON CONFLICT (playerid) DO NOTHING",
                    sorted({(p.player_id, p.player_name) for p in known}),
                )
                execute_values(
                    cur,
                    "INSERT INTO fantasies (fantasyid, teamid, playerid, cost) VALUES %s "
                    "ON CONFLICT (fantasyid, teamid, playerid) DO UPDATE SET cost = EXCLUDED.cost",
                    [(p.fantasy_id, team_ids[p.team.lower()], p.player_id, p.cost) for p in known],
                )
        return skipped

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _upsert_teams(cur, teams: list[tuple[int, str]]) -> None:
        if not teams:
            return
        execute_values(
            cur,
            "INSERT INTO teams (teamid, name) VALUES %s ON CONFLICT (teamid) DO UPDATE SET name = EXCLUDED.name",
            teams,
        )

    def _map_id(self, cur, name: str) -> int:
        """Id of a map, registering maps that are new to the pool."""
        if self._map_ids is None:
            cur.execute("SELECT mapid, name FROM maps")
            self._map_ids = {map_key(n): i for i, n in cur.fetchall()}
        key = map_key(canonical_map_name(name))
        if key not in self._map_ids:
            cur.execute(
                "INSERT INTO maps (mapid, name) SELECT COALESCE(max(mapid), 0) + 1, %s FROM maps RETURNING mapid",
                (canonical_map_name(name),),
            )
            self._map_ids[key] = cur.fetchone()[0]
        return self._map_ids[key]
