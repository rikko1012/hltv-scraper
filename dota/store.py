"""PostgreSQL storage for the DLTV (Dota 2) collector.

Everything lives in its own schema (default ``dota``) of the Dota database (``DOTA_DB_DSN``;
never the HLTV scraper's settings). The connection's search_path is set to that schema only, and
every statement names the schema explicitly, so nothing here can create or change a table in
``public`` even when pointed at a shared server. HLTV's ``Database.init_schema`` is never called.
"""

from __future__ import annotations

import gzip
import logging
import os
import re
from configparser import ConfigParser
from datetime import date
from pathlib import Path

import psycopg2
from psycopg2.extras import execute_values

from .models import EventPage, EventRef, ListedMatch, Player, RankedTeam, Series, Team, TeamPage

log = logging.getLogger(__name__)

SCHEMA_FILE = Path(__file__).with_name("schema.sql")
_SCHEMA_NAME = re.compile(r"[a-z_][a-z0-9_]*")
# Schemas Dota must never create tables in: HLTV's tables live in public, and Postgres owns the rest.
_RESERVED_SCHEMAS = {"public", "information_schema"}


def _check_schema(schema: str) -> None:
    if not schema or not _SCHEMA_NAME.fullmatch(schema):
        raise ValueError(f"invalid schema name {schema!r}")
    if schema in _RESERVED_SCHEMAS or schema.startswith("pg_"):
        raise ValueError(f"schema {schema!r} is reserved; Dota tables need their own schema")

# A listing never moves a series backwards (a stale /matches page after /results said finished).
_STATUS_RANK = "CASE {col} WHEN 'finished' THEN 2 WHEN 'live' THEN 1 ELSE 0 END"

# A finished series stored without any game (forfeit, every map aborted) is re-fetched for this
# long after it ended, in case DLTV fills the maps in later; after that it counts as done.
ZERO_GAME_RECHECK = "2 days"
RAW_PAGES_KEEP_DAYS = 30   # the page archive is pruned to this age each cycle: in a database shared
                           # with HLTV it counts toward HLTV's archive size limit (pg_database_size)
MISSING_STATS_RECHECK = "3 days"   # DLTV sometimes stores a game's player lines later (or never) ...
MISSING_STATS_EVERY = "6 hours"    # ... so such a series is fetched again this often, for that long
GIVEN_UP_RETRY = "1 day"       # a series past --max-attempts is still tried this often ...
GIVEN_UP_RETRY_FOR = "14 days"  # ... while it is younger than this (by end / last listing time)

# scraper_state keys written by collector.update() and read by dota.health.
UPDATE_OK_STATE_KEY = "update_succeeded_at"   # end of the last cycle that was not blocked/broken
UPDATE_STATE_KEY = "update_finished_at"       # end of the last cycle, whatever happened
UPDATE_SUMMARY_STATE_KEY = "update_summary"   # that cycle's summary, as JSON
LISTING_STATE_KEY = "listing_saved_at"        # last time /matches + /results were stored


class ConfigError(RuntimeError):
    """No Dota database configured."""


def connect_config(path: str | None = None, section: str = "postgresql") -> dict:
    """``DOTA_DB_DSN``, or else the ``[postgresql]`` section of the ini file ``path``.

    Deliberately no fallback to HLTV_DB_DSN or DB_HOST / DB_* (the HLTV scraper's settings):
    the Dota collector keeps its own database, so the HLTV archive's size limit, its backups
    and its health checks never see Dota rows."""
    if os.environ.get("DOTA_DB_DSN"):
        return {"dsn": os.environ["DOTA_DB_DSN"]}
    if path:
        if not Path(path).exists():
            raise FileNotFoundError(path)
        parser = ConfigParser()
        parser.read(path)
        if not parser.has_section(section):
            raise ValueError(f"section [{section}] not found in {path}")
        return dict(parser.items(section))
    raise ConfigError(
        "set DOTA_DB_DSN (or pass --config database.ini) to say where the Dota tables live - "
        "the Dota collector never uses the HLTV database settings (HLTV_DB_DSN, DB_HOST, ...)")


def _list(values) -> list:
    """psycopg2 sends a tuple as a record, a list as an array."""
    return list(values) if values else []


class DotaStore:
    automatic_history = True

    def __init__(self, config: dict, schema: str = "dota"):
        _check_schema(schema)
        self.schema = schema
        config = dict(config)
        if "database" in config and "dbname" not in config:  # old database.ini files
            config["dbname"] = config.pop("database")
        self.con = psycopg2.connect(**config)
        with self.con, self.con.cursor() as cur:
            # Unqualified names (frame() queries) resolve in our schema only; a missing schema
            # makes CREATE fail instead of falling back to public.
            cur.execute(f"SET search_path TO {schema}")
            cur.execute("SET TIME ZONE 'UTC'")

    @classmethod
    def from_config(cls, path: str | None = None, schema: str = "dota") -> DotaStore:
        return cls(connect_config(path), schema=schema)

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> DotaStore:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _q(self, sql: str) -> str:
        return sql.replace("{s}", self.schema)

    # --- schema -------------------------------------------------------------------------

    def init_schema(self) -> None:
        sql = SCHEMA_FILE.read_text().replace("{schema}", self.schema)
        with self.con, self.con.cursor() as cur:
            # CREATE SCHEMA IF NOT EXISTS needs the CREATE right on the database even when the
            # schema exists, and a Dota login in a database shared with HLTV has only its own
            # schema (python -m dota.db_setup creates it), so skip the statement then.
            cur.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (self.schema,))
            if cur.fetchone():
                sql = sql.replace(f"CREATE SCHEMA IF NOT EXISTS {self.schema};", "", 1)
            cur.execute(sql)

    # --- listings -----------------------------------------------------------------------

    def save_listing(self, matches: list[ListedMatch]) -> int:
        """Upsert listing rows; the latest status / score / time wins, but status never goes
        backwards. Returns the number of rows written."""
        rows = {}
        for m in matches:  # one row per series (a later duplicate wins)
            finished = m.status == "finished"
            rows[m.series_id] = (
                m.series_id, m.url, m.slug, m.team1, m.team2, m.event, m.event_slug, m.status,
                m.format or None, m.stage or None,
                None if finished else m.time, m.time if finished else None,
                m.score1, m.score2, m.team1_logo, m.team2_logo, m.live_map,
            )
        if not rows:
            return 0
        new_rank = _STATUS_RANK.format(col="EXCLUDED.status")
        old_rank = _STATUS_RANK.format(col="l.status")
        sql = self._q(f"""
            INSERT INTO {{s}}.listed_matches AS l (series_id, url, slug, team1, team2, event,
                event_slug, status, format, stage, scheduled_at, ended_at, score1, score2,
                team1_logo, team2_logo, live_map)
            VALUES %s
            ON CONFLICT (series_id) DO UPDATE SET
                url = EXCLUDED.url,
                slug = EXCLUDED.slug,
                team1 = EXCLUDED.team1,
                team2 = EXCLUDED.team2,
                event = COALESCE(NULLIF(EXCLUDED.event, ''), l.event),
                event_slug = COALESCE(NULLIF(EXCLUDED.event_slug, ''), l.event_slug),
                status = CASE WHEN {new_rank} >= {old_rank} THEN EXCLUDED.status ELSE l.status END,
                format = COALESCE(EXCLUDED.format, l.format),
                stage = COALESCE(EXCLUDED.stage, l.stage),
                scheduled_at = COALESCE(EXCLUDED.scheduled_at, l.scheduled_at),
                ended_at = COALESCE(EXCLUDED.ended_at, l.ended_at),
                score1 = COALESCE(EXCLUDED.score1, l.score1),
                score2 = COALESCE(EXCLUDED.score2, l.score2),
                team1_logo = COALESCE(EXCLUDED.team1_logo, l.team1_logo),
                team2_logo = COALESCE(EXCLUDED.team2_logo, l.team2_logo),
                live_map = CASE WHEN EXCLUDED.status = 'live' THEN EXCLUDED.live_map END,
                last_seen = now()
        """)
        with self.con, self.con.cursor() as cur:
            execute_values(cur, sql, list(rows.values()))
        return len(rows)

    # --- teams / players / events (shared helpers, run inside a caller's transaction) ---

    def _upsert_teams(self, cur, teams) -> None:
        rows = {t.team_id: (t.team_id, t.name, t.slug, t.tag, t.country, t.logo)
                for t in teams if t is not None and t.team_id is not None and t.name}
        if not rows:
            return
        execute_values(cur, self._q("""
            INSERT INTO {s}.teams AS t (team_id, name, slug, tag, country, logo) VALUES %s
            ON CONFLICT (team_id) DO UPDATE SET
                name = EXCLUDED.name,
                slug = COALESCE(EXCLUDED.slug, t.slug),
                tag = COALESCE(EXCLUDED.tag, t.tag),
                country = COALESCE(EXCLUDED.country, t.country),
                logo = COALESCE(EXCLUDED.logo, t.logo),
                updated_at = now()
        """), list(rows.values()))

    def _upsert_players(self, cur, players) -> None:
        rows = {p.player_id: (p.player_id, p.nickname, p.slug, p.team_id, p.role, p.steam_id,
                              p.full_name, p.country)
                for p in players if p.player_id is not None and p.nickname}
        if not rows:
            return
        # A stand-in's team on one series is not his team: keep the team a roster gave him.
        execute_values(cur, self._q("""
            INSERT INTO {s}.players AS p (player_id, nickname, slug, team_id, role, steam_id,
                full_name, country) VALUES %s
            ON CONFLICT (player_id) DO UPDATE SET
                nickname = EXCLUDED.nickname,
                slug = COALESCE(EXCLUDED.slug, p.slug),
                team_id = COALESCE(EXCLUDED.team_id, p.team_id),
                role = COALESCE(EXCLUDED.role, p.role),
                steam_id = COALESCE(EXCLUDED.steam_id, p.steam_id),
                full_name = COALESCE(EXCLUDED.full_name, p.full_name),
                country = COALESCE(EXCLUDED.country, p.country),
                updated_at = now()
        """), list(rows.values()))

    def _upsert_event_ref(self, cur, event: EventRef) -> None:
        slug = event.slug
        if not slug and event.event_id is not None:
            cur.execute(self._q("SELECT slug FROM {s}.events WHERE event_id = %s"), (event.event_id,))
            row = cur.fetchone()
            slug = row[0] if row else None
        if not slug or not event.name:
            return
        cur.execute(self._q("""
            INSERT INTO {s}.events AS e (slug, event_id, name, tier, league_id)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO UPDATE SET
                event_id = COALESCE(EXCLUDED.event_id, e.event_id),
                name = EXCLUDED.name,
                tier = COALESCE(EXCLUDED.tier, e.tier),
                league_id = COALESCE(EXCLUDED.league_id, e.league_id),
                updated_at = now()
        """), (slug, event.event_id, event.name, event.tier, event.league_id))

    # --- series -------------------------------------------------------------------------

    def save_series(self, series: Series, html: str | None = None) -> None:
        """Store one series page in a single transaction. Child rows (lineups, games, players,
        draft, odds) are replaced, so saving the same page again never duplicates anything."""
        s, ev = series, series.event
        with self.con, self.con.cursor() as cur:
            self._upsert_teams(cur, [s.team1, s.team2])
            self._upsert_players(cur, s.players)
            self._upsert_event_ref(cur, ev)
            if s.status == 'upcoming':
                import hashlib
                import json
                from dataclasses import asdict
                payload = json.dumps({'series_id':s.series_id,
                    'players':[asdict(p) for p in s.players],
                    'odds':[asdict(o) for o in s.odds]},sort_keys=True,default=str)
                cur.execute(self._q('''INSERT INTO {s}.prematch_snapshots
                    (series_id,content_hash,payload) VALUES (%s,%s,%s::jsonb)
                    ON CONFLICT (series_id,content_hash) DO NOTHING'''),
                    (s.series_id,hashlib.sha256(payload.encode()).hexdigest(),payload))
            cur.execute(self._q("""
                INSERT INTO {s}.series (series_id, url, slug, status, best_of, team1_id,
                    team1_name, team2_id, team2_name, score1, score2, event_id, event_slug,
                    event_name, tier, stage, group_name, started_at, ended_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (series_id) DO UPDATE SET
                    url = EXCLUDED.url, slug = EXCLUDED.slug, status = EXCLUDED.status,
                    best_of = EXCLUDED.best_of, team1_id = EXCLUDED.team1_id,
                    team1_name = EXCLUDED.team1_name, team2_id = EXCLUDED.team2_id,
                    team2_name = EXCLUDED.team2_name, score1 = EXCLUDED.score1,
                    score2 = EXCLUDED.score2, event_id = EXCLUDED.event_id,
                    event_slug = EXCLUDED.event_slug, event_name = EXCLUDED.event_name,
                    tier = EXCLUDED.tier, stage = EXCLUDED.stage, group_name = EXCLUDED.group_name,
                    started_at = EXCLUDED.started_at, ended_at = EXCLUDED.ended_at,
                    scraped_at = now()
            """), (s.series_id, s.url, s.slug, s.status, s.best_of, s.team1.team_id, s.team1.name,
                   s.team2.team_id, s.team2.name, s.score1, s.score2, ev.event_id, ev.slug, ev.name,
                   ev.tier, ev.stage, ev.group, s.started_at, s.ended_at))

            # Replace children (games cascade to game_players and draft).
            for table in ("series_players", "games", "odds"):
                cur.execute(self._q(f"DELETE FROM {{s}}.{table} WHERE series_id = %s"), (s.series_id,))
            if s.players:
                execute_values(cur, self._q("""
                    INSERT INTO {s}.series_players (series_id, slot, player_id, nickname, slug,
                        team_id, role, stand_in) VALUES %s
                """), [(s.series_id, i, p.player_id, p.nickname, p.slug, p.team_id, p.role, p.stand_in)
                       for i, p in enumerate(s.players, 1)])
            for g in s.games:
                # A map id that moved to another series (DLTV re-linking) must not block the insert.
                cur.execute(self._q("DELETE FROM {s}.games WHERE map_id = %s"), (g.map_id,))
                cur.execute(self._q("""
                    INSERT INTO {s}.games (map_id, series_id, number, steam_match_id,
                        radiant_team_id, dire_team_id, winner_team_id, radiant_kills, dire_kills,
                        duration_seconds, started_at, first_blood_team_id, mvp_player_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """), (g.map_id, s.series_id, g.number, g.steam_match_id, g.radiant_team_id,
                       g.dire_team_id, g.winner_team_id, g.radiant_kills, g.dire_kills,
                       g.duration_seconds, g.started_at, g.first_blood_team_id, g.mvp_player_id))
                if g.players:
                    execute_values(cur, self._q("""
                        INSERT INTO {s}.game_players (map_id, slot, series_id, player_id, nickname,
                            slug, team_id, hero, hero_id, role, level, kills, deaths, assists,
                            net_worth, last_hits, denies, gpm, xpm, damage, heal,
                            kill_participation, items, backpack, neutral_item, scepter, shard)
                        VALUES %s
                    """), [(g.map_id, i, s.series_id, p.player_id, p.nickname, p.slug, p.team_id,
                            p.hero, p.hero_id, p.role, p.level, p.kills, p.deaths, p.assists,
                            p.net_worth, p.last_hits, p.denies, p.gpm, p.xpm, p.damage, p.heal,
                            p.kill_participation, _list(p.items), _list(p.backpack),
                            p.neutral_item, p.scepter, p.shard)
                           for i, p in enumerate(g.players, 1)])
                draft = {d.order: d for d in g.draft}
                if draft:
                    execute_values(cur, self._q("""
                        INSERT INTO {s}.draft (map_id, pick_order, series_id, team_id, side,
                            action, hero, hero_id) VALUES %s
                    """), [(g.map_id, d.order, s.series_id, d.team_id, d.side, d.action, d.hero,
                            d.hero_id) for d in draft.values()])
            odds = {(o.platform_id, o.market_code): o for o in s.odds}
            if odds:
                execute_values(cur, self._q("""
                    INSERT INTO {s}.odds (series_id, platform_id, market_code, market, odds1,
                        odds2, draw) VALUES %s
                """), [(s.series_id, o.platform_id, o.market_code, o.market, o.odds1, o.odds2,
                        o.draw) for o in odds.values()])
            if html is not None:
                cur.execute(self._q("""
                    INSERT INTO {s}.raw_pages (url, series_id, html_gz) VALUES (%s, %s, %s)
                    ON CONFLICT (url) DO UPDATE SET series_id = EXCLUDED.series_id,
                        html_gz = EXCLUDED.html_gz, fetched_at = now()
                """), (s.url, s.series_id, psycopg2.Binary(gzip.compress(html.encode("utf-8")))))

    def prune_raw_pages(self, keep_days: int = RAW_PAGES_KEEP_DAYS) -> int:
        """Delete archived pages older than ``keep_days`` (the parsed data stays). Returns rows deleted."""
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("DELETE FROM {s}.raw_pages WHERE fetched_at < now() - %s * interval '1 day'"),
                        (keep_days,))
            return cur.rowcount

    # --- ranking / event / team ---------------------------------------------------------

    def save_ranking(self, teams: list[RankedTeam], on: date) -> int:
        """Replace the ranking of day ``on``."""
        rows = {t.rank: (on, t.rank, t.name, t.slug, t.points, t.team_id, t.country) for t in teams}
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("DELETE FROM {s}.rankings WHERE ranked_on = %s"), (on,))
            if rows:
                execute_values(cur, self._q("""
                    INSERT INTO {s}.rankings (ranked_on, rank, name, slug, points, team_id, country)
                    VALUES %s
                """), list(rows.values()))
            self._upsert_teams(cur, [Team(team_id=t.team_id, name=t.name, slug=t.slug,
                                          country=t.country) for t in teams])
        return len(rows)

    def save_event(self, event: EventPage) -> None:
        with self.con, self.con.cursor() as cur:
            self._upsert_teams(cur, event.teams)
            cur.execute(self._q("""
                INSERT INTO {s}.events AS e (slug, event_id, name, tier, start_date, end_date,
                    prize_pool_usd, location, team_ids, series_ids)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (slug) DO UPDATE SET
                    event_id = COALESCE(EXCLUDED.event_id, e.event_id),
                    name = EXCLUDED.name,
                    tier = COALESCE(EXCLUDED.tier, e.tier),
                    start_date = COALESCE(EXCLUDED.start_date, e.start_date),
                    end_date = COALESCE(EXCLUDED.end_date, e.end_date),
                    prize_pool_usd = COALESCE(EXCLUDED.prize_pool_usd, e.prize_pool_usd),
                    location = COALESCE(EXCLUDED.location, e.location),
                    team_ids = EXCLUDED.team_ids,
                    series_ids = EXCLUDED.series_ids,
                    updated_at = now()
            """), (event.slug, event.event_id, event.name, event.tier, event.start_date,
                   event.end_date, event.prize_pool_usd, event.location,
                   [t.team_id for t in event.teams if t.team_id is not None],
                   list(event.series_ids)))

    def save_team(self, page: TeamPage) -> None:
        team = page.team
        with self.con, self.con.cursor() as cur:
            if team.team_id is None and team.slug:  # recover the id from an earlier series page
                cur.execute(self._q("SELECT team_id FROM {s}.teams WHERE slug = %s"), (team.slug,))
                row = cur.fetchone()
                if row:
                    team = Team(row[0], team.name, team.slug, team.tag, team.country, team.logo)
            self._upsert_teams(cur, [team])
            roster = [p if p.team_id is not None or team.team_id is None else
                      Player(p.player_id, p.nickname, p.slug, team.team_id, p.role, p.steam_id,
                             p.full_name, p.country, p.stand_in) for p in page.roster]
            self._upsert_players(cur, roster)
            if team.team_id is not None:
                cur.execute(self._q("UPDATE {s}.teams SET recent_series_ids = %s WHERE team_id = %s"),
                            (list(page.recent_series_ids), team.team_id))

    # --- scrape bookkeeping -------------------------------------------------------------

    def stored_finished_ids(self) -> set[int]:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                SELECT s.series_id FROM {s}.series s
                WHERE s.status = 'finished'
                  AND EXISTS (SELECT 1 FROM {s}.games g WHERE g.series_id = s.series_id)
            """))
            return {r[0] for r in cur.fetchall()}

    def due_series(self, limit: int | None = None, max_attempts: int = 5) -> list[tuple[int, str]]:
        """Recent results first, then live series, then older historical results.

        Due: listed finished but not stored finished with a game; listed live; stored live
        (or started and not finished). A finished series stored without games is rechecked for
        ZERO_GAME_RECHECK after it ended, and one with a game that has no player lines (DLTV had not
        parsed it yet) every MISSING_STATS_EVERY for MISSING_STATS_RECHECK. Series that failed ``max_attempts`` times are skipped,
        except for one more try every GIVEN_UP_RETRY while they are less than GIVEN_UP_RETRY_FOR
        old - so a parser fix or a page DLTV repaired later is picked up without manual SQL."""
        sql = self._q(f"""
            WITH cand AS (
                SELECT l.series_id, l.url,
                       CASE WHEN COALESCE(l.ended_at, l.last_seen) > now() - interval '7 days'
                            THEN 0 ELSE 2 END AS prio,
                       COALESCE(l.ended_at, l.last_seen) AS t
                FROM {{s}}.listed_matches l
                LEFT JOIN {{s}}.series s USING (series_id)
                WHERE l.status = 'finished'
                  AND (s.series_id IS NULL OR s.status <> 'finished'
                       OR (NOT EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = s.series_id)
                           AND COALESCE(s.ended_at, l.ended_at, s.scraped_at)
                               > now() - interval '{ZERO_GAME_RECHECK}')
                       OR (EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = s.series_id
                                     AND NOT EXISTS (SELECT 1 FROM {{s}}.game_players p
                                                     WHERE p.map_id = g.map_id))
                           AND COALESCE(s.ended_at, l.ended_at, s.scraped_at)
                               > now() - interval '{MISSING_STATS_RECHECK}'
                           AND s.scraped_at < now() - interval '{MISSING_STATS_EVERY}'))
                UNION ALL
                SELECT l.series_id, l.url, 0, l.scheduled_at
                FROM {{s}}.listed_matches l
                LEFT JOIN {{s}}.series s USING (series_id)
                WHERE l.status = 'upcoming'
                  AND l.scheduled_at > now() AND l.scheduled_at < now() + interval '24 hours'
                  AND (s.series_id IS NULL OR (s.status = 'upcoming'
                       AND s.scraped_at < now() - interval '2 hours'))
                UNION ALL
                SELECT l.series_id, l.url, 1, l.last_seen
                FROM {{s}}.listed_matches l
                LEFT JOIN {{s}}.series s USING (series_id)
                WHERE l.status = 'live' AND (s.series_id IS NULL OR s.status <> 'finished')
                UNION ALL
                SELECT s.series_id, s.url, 1, s.scraped_at
                FROM {{s}}.series s
                LEFT JOIN {{s}}.listed_matches l USING (series_id)
                WHERE (s.status = 'live' OR (s.status = 'upcoming' AND COALESCE(l.scheduled_at,s.started_at) <= now()
                                             AND COALESCE(l.scheduled_at,s.started_at) > now() - interval '1 day'))
                  AND (l.status IS NULL OR l.status <> 'finished')
            ),
            best AS (
                SELECT DISTINCT ON (series_id) series_id, url, prio, t FROM cand
                ORDER BY series_id, prio, t DESC
            )
            SELECT b.series_id, b.url FROM best b
            LEFT JOIN {{s}}.scrape_status st USING (series_id)
            WHERE COALESCE(st.attempts, 0) < %s
               OR (st.last_attempt_at < now() - interval '{GIVEN_UP_RETRY}'
                   AND b.t > now() - interval '{GIVEN_UP_RETRY_FOR}')
            ORDER BY b.prio, b.t DESC NULLS LAST, b.series_id DESC
            {"LIMIT %s" if limit is not None else ""}
        """)
        params = (max_attempts, limit) if limit is not None else (max_attempts,)
        with self.con, self.con.cursor() as cur:
            cur.execute(sql, params)
            return [(r[0], r[1]) for r in cur.fetchall()]

    def mark_failure(self, series_id: int, error: str) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.scrape_status AS st (series_id, attempts, last_error, last_attempt_at)
                VALUES (%s, 1, %s, now())
                ON CONFLICT (series_id) DO UPDATE SET attempts = st.attempts + 1,
                    last_error = EXCLUDED.last_error, last_attempt_at = now()
            """), (series_id, (error or "")[:2000]))

    def mark_success(self, series_id: int) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.scrape_status (series_id, attempts, last_attempt_at, succeeded_at)
                VALUES (%s, 0, now(), now())
                ON CONFLICT (series_id) DO UPDATE SET attempts = 0, last_error = NULL,
                    last_attempt_at = now(), succeeded_at = now()
            """), (series_id,))

    # --- small key/value state (e.g. last ranking scrape) -------------------------------

    def get_state(self, key: str) -> str | None:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("SELECT value FROM {s}.scraper_state WHERE key = %s"), (key,))
            row = cur.fetchone()
            return row[0] if row else None

    def set_state(self, key: str, value: str | None) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.scraper_state (key, value) VALUES (%s, %s)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()
            """), (key, value))

    # --- queries ------------------------------------------------------------------------

    def frame(self, sql: str, params=()):
        import pandas as pd

        with self.con, self.con.cursor() as cur:
            cur.execute(sql, params or None)
            cols = [d[0] for d in cur.description]
            return pd.DataFrame(cur.fetchall(), columns=cols)
