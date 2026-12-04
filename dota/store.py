"""PostgreSQL storage for the DLTV (Dota 2) collector.

Everything lives in its own schema (default ``dota``) of the Dota database (``DOTA_DB_DSN``;
never the HLTV scraper's settings). The connection's search_path is set to that schema only, and
every statement names the schema explicitly, so nothing here can create or change a table in
``public`` even when pointed at a shared server. HLTV's ``Database.init_schema`` is never called.
"""

from __future__ import annotations

import gzip
from dataclasses import replace
import hashlib
import json
import logging
import os
import re
import time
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

BACKFILL_MAX_ATTEMPTS = 4   # dota.backfill: a queued series is given up after this many tries

# OpenDota enrichment (dota.opendota): when a match is fetched again. A match OpenDota has not
# parsed yet is retried every OD_UNPARSED_EVERY for OD_RETRY_FOR after the first try; one it does
# not know (404) every OD_MISSING_EVERY, OD_MISSING_TRIES times; any other error every
# OD_ERROR_EVERY for OD_RETRY_FOR.
OD_UNPARSED_EVERY = "12 hours"
OD_MISSING_EVERY = "24 hours"
OD_MISSING_TRIES = 3
OD_ERROR_EVERY = "1 hour"
OD_RETRY_FOR = "7 days"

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


def _player_key(player_id, slot) -> tuple:
    """A player line's identity across re-scrapes: DLTV player id, else its slot."""
    return ("player", player_id) if player_id is not None else ("slot", slot)


def _unique_player_ids(series_id: int, game) -> list:
    """A game's player lines, with no DLTV player id on two lines. DLTV sometimes credits one
    player in two slots (series 428702, 2026-11-10: iLTW twice in every game, with different
    heroes and stats). Which line is really his cannot be told, so both keep their stats but lose
    the player link; his history then never counts another player's game."""
    counts: dict = {}
    for p in game.players:
        if p.player_id is not None:
            counts[p.player_id] = counts.get(p.player_id, 0) + 1
    twice = {pid for pid, n in counts.items() if n > 1}
    if not twice:
        return list(game.players)
    log.warning("series %s game %s: DLTV lists player id(s) %s on more than one line - stored without "
                "a player link", series_id, game.number, sorted(twice))
    return [replace(p, player_id=None) if p.player_id in twice else p for p in game.players]


def _list(values) -> list:
    """psycopg2 sends a tuple as a record, a list as an array."""
    return list(values) if values else []


class DotaStore:
    automatic_history = True
    # seconds between connection attempts, as in the HLTV scraper: a database restart takes a
    # minute or two, and the Dota login's connection limit can be reached for a moment while a
    # props snapshot overlaps the scan (2026-12-03 04:22 UTC: "too many connections for role")
    CONNECT_WAITS = (15, 30, 60, 120)

    def __init__(self, config: dict, schema: str = "dota"):
        _check_schema(schema)
        self.schema = schema
        config = dict(config)
        if "database" in config and "dbname" not in config:  # old database.ini files
            config["dbname"] = config.pop("database")
        self._config = config
        self.con = self._connect(config, self.CONNECT_WAITS)
        self._session_setup()

    def _session_setup(self) -> None:
        with self.con, self.con.cursor() as cur:
            # Unqualified names (frame() queries) resolve in our schema only; a missing schema
            # makes CREATE fail instead of falling back to public.
            cur.execute(f"SET search_path TO {self.schema}")
            cur.execute("SET TIME ZONE 'UTC'")

    def ensure_open(self) -> bool:
        """Reconnect when the server has closed the connection since the last statement.

        A scan can wait minutes between two writes (a 90 s browser cool-down plus page retries),
        and the hosted database closes connections now and then (2026-12-04: both scan attempts
        ended on "SSL connection has been closed unexpectedly" in the first write after such a
        wait, with nine series already saved). Only call it between transactions: every method
        here commits its own. Returns True when a new connection was made."""
        try:
            with self.con, self.con.cursor() as cur:
                cur.execute("SELECT 1")
            return False
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as e:
            log.warning("database connection lost (%s) - reconnecting",
                        (str(e).strip().splitlines() or ["closed"])[-1][:120])
        try:
            self.con.close()
        except Exception:
            pass
        self.con = self._connect(self._config, self.CONNECT_WAITS)
        self._session_setup()
        return True

    @staticmethod
    def _connect(config: dict, waits: tuple[float, ...]):
        """Connect, waiting out a short outage or a full connection limit instead of failing
        the whole scan at once."""
        for i, wait in enumerate((*waits, None)):
            try:
                return psycopg2.connect(**config)
            except psycopg2.OperationalError as e:
                if wait is None:
                    raise
                log.warning("database not reachable (%s); trying again in %ss (%d/%d)",
                            str(e).strip().splitlines()[-1][:120], wait, i + 1, len(waits))
                time.sleep(wait)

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
            # Runs side by side (two backfill shards, a scan) must not race on CREATE ... IF NOT
            # EXISTS (unique violations in the catalogs): one at a time, until commit.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{self.schema}.init_schema",))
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

    def _upsert_players(self, cur, players, seen_at=None) -> None:
        """``seen_at``: when the page showed these players (a series' start, None = now). The
        current identity (nickname, team, role) only moves forward in time: an older page (the
        one-year backfill stores series newest first) never overwrites what a newer one set."""
        rows = {p.player_id: (p.player_id, p.nickname, p.slug, p.team_id, p.role, p.steam_id,
                              p.full_name, p.country, seen_at)
                for p in players if p.player_id is not None and p.nickname}
        if not rows:
            return
        newer = "(p.identity_at IS NULL OR EXCLUDED.identity_at >= p.identity_at)"
        # A stand-in's team on one series is not his team: keep the team a roster gave him.
        execute_values(cur, self._q(f"""
            INSERT INTO {{s}}.players AS p (player_id, nickname, slug, team_id, role, steam_id,
                full_name, country, identity_at) VALUES %s
            ON CONFLICT (player_id) DO UPDATE SET
                nickname = CASE WHEN {newer} THEN EXCLUDED.nickname ELSE p.nickname END,
                slug = COALESCE(EXCLUDED.slug, p.slug),
                team_id = CASE WHEN {newer} THEN COALESCE(EXCLUDED.team_id, p.team_id)
                               ELSE COALESCE(p.team_id, EXCLUDED.team_id) END,
                role = CASE WHEN {newer} THEN COALESCE(EXCLUDED.role, p.role)
                            ELSE COALESCE(p.role, EXCLUDED.role) END,
                steam_id = COALESCE(EXCLUDED.steam_id, p.steam_id),
                full_name = COALESCE(EXCLUDED.full_name, p.full_name),
                country = COALESCE(EXCLUDED.country, p.country),
                identity_at = GREATEST(p.identity_at, EXCLUDED.identity_at),
                updated_at = now()
        """), list(rows.values()),
            template="(%s, %s, %s, %s, %s, %s, %s, %s, LEAST(COALESCE(%s::timestamptz, now()), now()))")

    def _upsert_event_ref(self, cur, event: EventRef) -> None:
        slug = event.slug
        if not slug and event.event_id is not None:
            cur.execute(self._q("SELECT slug FROM {s}.events WHERE event_id = %s"), (event.event_id,))
            row = cur.fetchone()
            slug = row[0] if row else None
        if not slug or not event.name:
            return
        cur.execute(self._q("""
            INSERT INTO {s}.events AS e (slug, event_id, name, tier, league_id, league_ids)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (slug) DO UPDATE SET
                event_id = COALESCE(EXCLUDED.event_id, e.event_id),
                name = EXCLUDED.name,
                tier = COALESCE(EXCLUDED.tier, e.tier),
                league_id = COALESCE(EXCLUDED.league_id, e.league_id),
                league_ids = COALESCE(EXCLUDED.league_ids, e.league_ids),
                updated_at = now()
        """), (slug, event.event_id, event.name, event.tier, event.league_id,
               list(event.league_ids) or None))

    # --- series -------------------------------------------------------------------------

    def save_series(self, series: Series, html: str | None = None) -> None:
        """Store one series page in a single transaction. Child rows (lineups, games, players,
        draft, odds) are replaced, so saving the same page again never duplicates anything."""
        s, ev = series, series.event
        with self.con, self.con.cursor() as cur:
            self._upsert_teams(cur, [s.team1, s.team2])
            self._upsert_players(cur, s.players, s.started_at or s.ended_at)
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
                    event_name, tier, stage, group_name, started_at, ended_at, first_seen_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        now())
                ON CONFLICT (series_id) DO UPDATE SET
                    url = EXCLUDED.url, slug = EXCLUDED.slug, status = EXCLUDED.status,
                    best_of = EXCLUDED.best_of, team1_id = EXCLUDED.team1_id,
                    team1_name = EXCLUDED.team1_name, team2_id = EXCLUDED.team2_id,
                    team2_name = EXCLUDED.team2_name, score1 = EXCLUDED.score1,
                    score2 = EXCLUDED.score2, event_id = EXCLUDED.event_id,
                    event_slug = EXCLUDED.event_slug, event_name = EXCLUDED.event_name,
                    tier = EXCLUDED.tier, stage = EXCLUDED.stage, group_name = EXCLUDED.group_name,
                    started_at = EXCLUDED.started_at, ended_at = EXCLUDED.ended_at,
                    scraped_at = now()  -- first_seen_at: never updated
            """), (s.series_id, s.url, s.slug, s.status, s.best_of, s.team1.team_id, s.team1.name,
                   s.team2.team_id, s.team2.name, s.score1, s.score2, ev.event_id, ev.slug, ev.name,
                   ev.tier, ev.stage, ev.group, s.started_at, s.ended_at))

            # first_seen_at of the rows about to be replaced: carried over, so it is the time a
            # game / player line was FIRST stored (NULL stays NULL: stored before the column).
            cur.execute("SELECT now()")
            now = cur.fetchone()[0]
            map_ids = [g.map_id for g in s.games]
            cur.execute(self._q("""
                SELECT map_id, first_seen_at FROM {s}.games WHERE series_id = %s OR map_id = ANY(%s)
            """), (s.series_id, map_ids))
            game_seen = dict(cur.fetchall())
            cur.execute(self._q("""
                SELECT map_id, player_id, slot, first_seen_at FROM {s}.game_players
                WHERE map_id = ANY(%s)
            """), (map_ids,))
            player_seen = {(m, _player_key(pid, slot)): t for m, pid, slot, t in cur.fetchall()}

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
                        duration_seconds, started_at, first_blood_team_id, mvp_player_id,
                        first_seen_at, radiant_gold_lead_10, radiant_kills_10, dire_kills_10)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """), (g.map_id, s.series_id, g.number, g.steam_match_id, g.radiant_team_id,
                       g.dire_team_id, g.winner_team_id, g.radiant_kills, g.dire_kills,
                       g.duration_seconds, g.started_at, g.first_blood_team_id, g.mvp_player_id,
                       game_seen[g.map_id] if g.map_id in game_seen else now,
                       g.radiant_gold_lead_10, g.radiant_kills_10, g.dire_kills_10))
                players = _unique_player_ids(s.series_id, g)
                if players:
                    execute_values(cur, self._q("""
                        INSERT INTO {s}.game_players (map_id, slot, series_id, player_id, nickname,
                            slug, team_id, hero, hero_id, role, level, kills, deaths, assists,
                            net_worth, last_hits, denies, gpm, xpm, damage, heal,
                            kill_participation, items, backpack, neutral_item, scepter, shard,
                            first_seen_at)
                        VALUES %s
                    """), [(g.map_id, i, s.series_id, p.player_id, p.nickname, p.slug, p.team_id,
                            p.hero, p.hero_id, p.role, p.level, p.kills, p.deaths, p.assists,
                            p.net_worth, p.last_hits, p.denies, p.gpm, p.xpm, p.damage, p.heal,
                            p.kill_participation, _list(p.items), _list(p.backpack),
                            p.neutral_item, p.scepter, p.shard,
                            player_seen[key] if (key := (g.map_id, _player_key(p.player_id, i)))
                            in player_seen else now)
                           for i, p in enumerate(players, 1)])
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
            self._snapshot_lineup(cur, s)
            self._snapshot_odds(cur, s.series_id, list(odds.values()))
            if html is not None:
                cur.execute(self._q("""
                    INSERT INTO {s}.raw_pages (url, series_id, html_gz) VALUES (%s, %s, %s)
                    ON CONFLICT (url) DO UPDATE SET series_id = EXCLUDED.series_id,
                        html_gz = EXCLUDED.html_gz, fetched_at = now()
                """), (s.url, s.series_id, psycopg2.Binary(gzip.compress(html.encode("utf-8")))))

    def _snapshot_lineup(self, cur, s: Series) -> None:
        """Remember this lineup (players, roles, stand-ins) unless the series already showed it."""
        if not s.players:
            return
        lineup = [{"player_id": p.player_id, "nickname": p.nickname, "team_id": p.team_id,
                   "role": p.role, "stand_in": bool(p.stand_in)} for p in s.players]
        # the page order is not stable: the same players in another order are the same lineup
        lineup.sort(key=lambda d: (d["team_id"] is None, d["team_id"] or 0, d["player_id"] is None,
                                   d["player_id"] or 0, d["nickname"] or "", d["role"] or 0,
                                   d["stand_in"]))
        text = json.dumps(lineup, sort_keys=True, separators=(",", ":"))
        cur.execute(self._q("""
            INSERT INTO {s}.series_lineup_snapshots (series_id, observed_at, lineup, lineup_hash)
            VALUES (%s, now(), %s::jsonb, %s) ON CONFLICT (series_id, lineup_hash) DO NOTHING
        """), (s.series_id, text, hashlib.sha256(text.encode()).hexdigest()))

    def _snapshot_odds(self, cur, series_id: int, odds) -> None:
        """Append each market whose prices differ from its latest snapshot (or that is new)."""
        if not odds:
            return
        execute_values(cur, self._q(f"""
            INSERT INTO {{s}}.odds_snapshots (series_id, observed_at, platform_id, market_code,
                market, odds1, odds2, draw)
            SELECT {int(series_id)}, now(), v.platform_id, v.market_code, v.market, v.odds1,
                   v.odds2, v.draw
            FROM (VALUES %s) AS v (platform_id, market_code, market, odds1, odds2, draw)
            LEFT JOIN LATERAL (
                SELECT true AS found, o.odds1, o.odds2, o.draw FROM {{s}}.odds_snapshots o
                WHERE o.series_id = {int(series_id)} AND o.platform_id = v.platform_id
                  AND o.market_code = v.market_code
                ORDER BY o.observed_at DESC LIMIT 1) last ON true
            WHERE last.found IS NULL
               OR (last.odds1, last.odds2, last.draw) IS DISTINCT FROM (v.odds1, v.odds2, v.draw)
            ON CONFLICT DO NOTHING
        """), [(o.platform_id, o.market_code, o.market, o.odds1, o.odds2, o.draw) for o in odds],
            template="(%s::int, %s::int, %s::text, %s::numeric, %s::numeric, %s::numeric)")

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

    def mark_failure(self, series_id: int, error: str, at_least: int = 1) -> None:
        """Count a failed try. ``at_least`` raises the count to that many at once: a page DLTV
        has removed is given up straight away (``at_least`` = --max-attempts) and then only
        looked at again every GIVEN_UP_RETRY, instead of on each of the next scans."""
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.scrape_status AS st (series_id, attempts, last_error, last_attempt_at)
                VALUES (%s, %s, %s, now())
                ON CONFLICT (series_id) DO UPDATE SET attempts = GREATEST(st.attempts + 1, EXCLUDED.attempts),
                    last_error = EXCLUDED.last_error, last_attempt_at = now()
            """), (series_id, max(1, at_least), (error or "")[:2000]))

    def mark_success(self, series_id: int) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.scrape_status (series_id, attempts, last_attempt_at, succeeded_at)
                VALUES (%s, 0, now(), now())
                ON CONFLICT (series_id) DO UPDATE SET attempts = 0, last_error = NULL,
                    last_attempt_at = now(), succeeded_at = now()
            """), (series_id,))

    # --- OpenDota enrichment (dota.opendota) --------------------------------------------

    def _opendota_due_sql(self) -> str:
        return self._q(f"""
            FROM {{s}}.games g
            JOIN {{s}}.series s USING (series_id)
            LEFT JOIN {{s}}.game_meta m USING (map_id)
            LEFT JOIN {{s}}.opendota_status st ON st.steam_match_id = g.steam_match_id
            WHERE g.steam_match_id IS NOT NULL
              AND (g.winner_team_id IS NOT NULL OR s.status = 'finished')
              AND m.od_parsed IS NOT TRUE
              AND (st.steam_match_id IS NULL
                   OR (st.state = 'parsed' AND m.map_id IS NULL)
                   OR (st.state = 'unparsed' AND st.last_attempt_at < now() - interval '{OD_UNPARSED_EVERY}'
                       AND st.first_attempt_at > now() - interval '{OD_RETRY_FOR}')
                   OR (st.state = 'missing' AND st.last_attempt_at < now() - interval '{OD_MISSING_EVERY}'
                       AND st.attempts < {OD_MISSING_TRIES})
                   OR (st.state = 'error' AND st.last_attempt_at < now() - interval '{OD_ERROR_EVERY}'
                       AND st.first_attempt_at > now() - interval '{OD_RETRY_FOR}'))
        """)

    def opendota_due(self, limit: int | None = None) -> list[tuple[int, int]]:
        """(map_id, steam_match_id) of finished games OpenDota should be asked about, newest first:
        never fetched, or not parsed yet / unknown / failed and due for a retry."""
        sql = ("SELECT g.map_id, g.steam_match_id " + self._opendota_due_sql()
               + " ORDER BY COALESCE(g.started_at, s.started_at) DESC NULLS LAST, g.map_id DESC"
               + (" LIMIT %s" if limit is not None else ""))
        with self.con, self.con.cursor() as cur:
            cur.execute(sql, (limit,) if limit is not None else None)
            return [(r[0], r[1]) for r in cur.fetchall()]

    def opendota_waiting(self, first_seen_before=None) -> int:
        """Games due for OpenDota (optionally: only those first stored before a time)."""
        sql = "SELECT count(*) " + self._opendota_due_sql()
        if first_seen_before is not None:
            sql += " AND g.first_seen_at < %s"
        with self.con, self.con.cursor() as cur:
            cur.execute(sql, (first_seen_before,) if first_seen_before is not None else None)
            return cur.fetchone()[0]

    def game_context(self, map_id: int) -> dict:
        """What OpenDota players are matched against: the game's sides and DLTV player lines."""
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("SELECT radiant_team_id, dire_team_id FROM {s}.games WHERE map_id = %s"),
                        (map_id,))
            row = cur.fetchone() or (None, None)
            cur.execute(self._q("""
                SELECT player_id, team_id, hero FROM {s}.game_players WHERE map_id = %s ORDER BY slot
            """), (map_id,))
            players = [{"player_id": p, "team_id": t, "hero": h} for p, t, h in cur.fetchall()]
        return {"radiant_team_id": row[0], "dire_team_id": row[1], "players": players}

    def player_ids_by_steam(self, account_ids) -> dict[int, list[int]]:
        ids = [int(a) for a in account_ids if a is not None]
        if not ids:
            return {}
        out: dict[int, list[int]] = {}
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                SELECT steam_id, player_id FROM {s}.players WHERE steam_id = ANY(%s)
                ORDER BY steam_id, updated_at DESC
            """), (ids,))
            for steam_id, player_id in cur.fetchall():
                out.setdefault(steam_id, []).append(player_id)
        return out

    def save_opendota(self, map_id: int, steam_match_id: int, meta: dict, lanes: list[dict]) -> None:
        """Store one OpenDota match for a game (meta + one row per player, replacing earlier
        ones) and mark the match parsed / unparsed, in one transaction."""
        cols = ("account_id", "player_id", "is_radiant", "lane", "lane_role", "is_roaming",
                "lane_efficiency_pct", "gold_10", "xp_10", "lh_10", "dn_10", "kills_10",
                "deaths_10", "assists_10", "hero_id_valve")
        with self.con, self.con.cursor() as cur:
            cur.execute(self._q("""
                INSERT INTO {s}.game_meta (map_id, steam_match_id, patch, patch_name, od_start_time,
                    radiant_win, od_parsed, fetched_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                ON CONFLICT (map_id) DO UPDATE SET steam_match_id = EXCLUDED.steam_match_id,
                    patch = EXCLUDED.patch, patch_name = COALESCE(EXCLUDED.patch_name, {s}.game_meta.patch_name),
                    od_start_time = EXCLUDED.od_start_time, radiant_win = EXCLUDED.radiant_win,
                    od_parsed = EXCLUDED.od_parsed, fetched_at = now()
            """), (map_id, steam_match_id, meta.get("patch"), meta.get("patch_name"),
                   meta.get("od_start_time"), meta.get("radiant_win"), bool(meta.get("od_parsed"))))
            cur.execute(self._q("DELETE FROM {s}.game_player_lanes WHERE map_id = %s"), (map_id,))
            rows = {r["account_id"]: r for r in lanes if r.get("account_id") is not None}
            if rows:
                execute_values(cur, self._q(f"""
                    INSERT INTO {{s}}.game_player_lanes (map_id, steam_match_id, {", ".join(cols)},
                        fetched_at) VALUES %s
                """), [(map_id, steam_match_id, *(r.get(c) for c in cols)) for r in rows.values()],
                    template="(" + ", ".join(["%s"] * (len(cols) + 2)) + ", now())")
            self._mark_opendota(cur, steam_match_id, "parsed" if meta.get("od_parsed") else "unparsed")

    def mark_opendota(self, steam_match_id: int, state: str, error: str | None = None) -> None:
        with self.con, self.con.cursor() as cur:
            self._mark_opendota(cur, steam_match_id, state, error)

    def _mark_opendota(self, cur, steam_match_id: int, state: str, error: str | None = None) -> None:
        # attempts counts the tries in the current state (a change of state starts again at 1)
        cur.execute(self._q("""
            INSERT INTO {s}.opendota_status AS st (steam_match_id, state, attempts, first_attempt_at,
                last_attempt_at, last_error)
            VALUES (%s, %s, 1, now(), now(), %s)
            ON CONFLICT (steam_match_id) DO UPDATE SET
                attempts = CASE WHEN st.state = EXCLUDED.state THEN st.attempts + 1 ELSE 1 END,
                state = EXCLUDED.state, last_attempt_at = now(), last_error = EXCLUDED.last_error
        """), (steam_match_id, state, (error or "")[:2000] or None))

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
