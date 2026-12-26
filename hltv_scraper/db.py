"""PostgreSQL access. All queries are parameterised; writes are idempotent."""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import time
import uuid
from collections import deque
from configparser import ConfigParser
from datetime import date
from importlib import resources
from pathlib import Path

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

from .hs_coverage import COMPLETE_MAPS, MISSING_COUNT, flag_regrade
from .models import Event, FantasyPick, MapChances, Match, RankedTeam, Result, UpcomingMatch
from .parsers.common import canonical_map_name, map_key

log = logging.getLogger(__name__)


# Archived map-stats pages are most of the database (2026-10-13: about 1.5 GB of 3.6 GB). Once
# the database passes this size, the stats from new pages are still stored but the pages
# themselves are no longer archived, so a full disk can never stop the writes CS2 Scout relies
# on; the health check warns at the same size (raise the disk, then the limit).
ARCHIVE_LIMIT_BYTES = int(float(os.environ.get("HLTV_ARCHIVE_LIMIT_GB", "12")) * 1e9)
_archive_room_cache: dict = {"checked": None, "ok": True}


def _archive_room(cur) -> bool:
    """Whether the database is still below ARCHIVE_LIMIT_BYTES (checked every 10 minutes)."""
    now = time.monotonic()
    if _archive_room_cache["checked"] is None or now - _archive_room_cache["checked"] > 600:
        cur.execute("SELECT pg_database_size(current_database())")
        ok = cur.fetchone()[0] < ARCHIVE_LIMIT_BYTES
        if _archive_room_cache["ok"] and not ok:
            log.warning("database above %.0f GB: map-stats pages are no longer archived (stats still stored)",
                        ARCHIVE_LIMIT_BYTES / 1e9)
        _archive_room_cache.update(checked=now, ok=ok)
    return _archive_room_cache["ok"]


def _ident(name: str) -> str:
    """A table or column name quoted for SQL (names come from our own schema file)."""
    return '"' + name.replace('"', '""') + '"'


# Which of n parallel machines takes a row: a hash of the id together with n, so that what one
# machine of a run left behind (ids sharing one remainder) spreads over every machine of a later
# run with another n instead of all landing on one of them. Parameters: (n, n, i).
SHARD_SQL = "(hashtext({id}::text || '/' || %s::text) & 2147483647) %% %s = %s"


SIDE_IDS = {"total": 0, "ct": 1, "t": 2}
TABLES = (
    "players", "teams", "maps", "sides", "team_rankings", "match_overview",
    "matches", "player_stats", "fantasy_overview", "fantasies", "scrape_queue",
    "data_issues", "upcoming_matches", "player_roles", "player_weapon_kills", "map_vetoes", "map_player_stats", "map_rounds", "map_round_economy",
    "map_chances", "map_chances_history", "simulated_vetoes", "simulated_veto_steps",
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


_NOISE = re.compile(r"<(script|style|svg|noscript)\b.*?</\1>", re.S | re.I)


def compact_html(html: str) -> str:
    """Drop scripts, styles and inline SVGs - none of them hold match data."""
    return _NOISE.sub("", html)


def _query(name: str) -> str:
    return resources.files("hltv_scraper").joinpath("queries", f"{name}.sql").read_text()


class Database:
    CONNECT_WAITS = (15, 30, 60, 120)   # seconds between connection attempts: a database restart takes a minute or two

    def __init__(self, config: dict, waits: tuple[float, ...] = CONNECT_WAITS):
        if "database" in config and "dbname" not in config:  # old database.ini files
            config = {**config, "dbname": config.pop("database")}
        self.con = self._connect(config, waits)
        self._map_ids: dict[str, int] | None = None

    @staticmethod
    def _connect(config: dict, waits: tuple[float, ...]):
        """Connect, waiting out a short outage: a hosted database restarts now and then (Render,
        2026-10-11 18:50 UTC: every connection refused for about a minute), and a command that
        gives up at once fails the whole scan or grading for nothing."""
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
    def from_config(cls, path: str | None = None) -> Database:
        return cls(load_db_config(path))

    def close(self) -> None:
        self.con.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- schema --------------------------------------------------------------

    def init_schema(self, attempts: int = 5, force: bool = False) -> list[str]:
        """Create or update the tables, and bring seeded tables in line with the schema (see
        ``_repair_columns``; the repairs made are returned). Every command calls this first. The
        statements lock every table for a moment, and commands start on many machines at once
        (scan, props, backfill shards), so the update runs only when the schema file changed since
        it last ran against this database - or with ``force`` (`hltv-scraper schema`). When Postgres
        breaks a deadlock by cancelling this side, it is simply tried again."""
        schema = resources.files("hltv_scraper").joinpath("schema.sql").read_text()
        digest = hashlib.sha256(schema.encode()).hexdigest()
        for attempt in range(1, attempts + 1):
            try:
                with self.con, self.con.cursor() as cur:
                    if not force and self._schema_current(cur, digest):
                        return []
                    notices: deque = deque()         # a plain list keeps the last 50 notices only
                    self.con.notices, kept = notices, self.con.notices
                    try:
                        cur.execute(schema)
                    finally:
                        self.con.notices = kept
                    trouble = any("WARNING" in n for n in notices)   # the schema file reports what it could not fix
                    done, incomplete = self._repair_columns(cur, schema)
                    if trouble or incomplete:
                        log.warning("the schema update could not finish (see the warnings above): it runs again next time")
                        return done
                    stamp = self._schema_stamp(cur, digest)   # no ON CONFLICT: the table may still lack its key
                    cur.execute("UPDATE scraper_state SET value = %s, updated_at = now() WHERE key = 'schema'", (stamp,))
                    if cur.rowcount == 0:
                        cur.execute("INSERT INTO scraper_state (key, value) VALUES ('schema', %s)", (stamp,))
                    return done
            except psycopg2.errors.DeadlockDetected:
                if attempt == attempts:
                    raise
                log.warning("schema update deadlocked with another writer, trying again (%d/%d)", attempt, attempts)
                time.sleep(2 * attempt)

    @staticmethod
    def _schema_stamp(cur, digest: str) -> str:
        """The schema file's digest tied to this database (a copy of the rows into another
        database, which may lack the table definitions, is not stamped)."""
        cur.execute("SELECT oid FROM pg_database WHERE datname = current_database()")
        return f"{digest}@{cur.fetchone()[0]}"

    def _schema_current(self, cur, digest: str) -> bool:
        cur.execute("SAVEPOINT stamp")
        try:
            cur.execute("SELECT value FROM scraper_state WHERE key = 'schema'")
            row = cur.fetchone()
        except psycopg2.errors.UndefinedTable:        # a new database
            cur.execute("ROLLBACK TO SAVEPOINT stamp")
            return False
        cur.execute("RELEASE SAVEPOINT stamp")
        return bool(row) and row[0] == self._schema_stamp(cur, digest)

    _COLUMNS_SQL = """
        SELECT c.relname, a.attname, a.attnum, format_type(a.atttypid, a.atttypmod),
               pg_get_expr(d.adbin, d.adrelid), a.attnotnull
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = %s AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped"""

    def _repair_columns(self, cur, schema: str) -> tuple[list[str], bool]:
        """A database seeded from a plain export (tables copied without their definitions) has the
        rows but may lack column defaults, NOT NULL rules and newer columns, and `CREATE TABLE IF
        NOT EXISTS` cannot add those to a table that exists. The schema is built once more in a
        scratch schema and every live table is brought in line with it: missing columns added,
        defaults restored (and the NULLs they left behind filled), NOT NULL restored where the rows
        allow it. Returns a description of each change made and whether something could not be
        repaired (left for a later run, after the rows were seen to)."""
        incomplete = False
        cur.execute("SELECT current_schema()")
        live = cur.fetchone()[0]
        ref = f"ref_{uuid.uuid4().hex[:12]}"
        cur.execute(f"CREATE SCHEMA {_ident(ref)}")
        cur.execute(f"SET LOCAL search_path TO {_ident(ref)}")
        cur.execute(schema)
        cur.execute(f"SET LOCAL search_path TO {_ident(live)}")
        cur.execute(self._COLUMNS_SQL, (ref,))
        wanted = {(t, c): (n, typ, default, notnull) for t, c, n, typ, default, notnull in cur.fetchall()}
        cur.execute(self._COLUMNS_SQL, (live,))
        have = {(t, c): (typ, default, notnull) for t, c, n, typ, default, notnull in cur.fetchall()}
        cur.execute(f"DROP SCHEMA {_ident(ref)} CASCADE")

        done: list[str] = []
        for (table, column), (_, typ, default, notnull) in sorted(wanted.items(), key=lambda kv: (kv[0][0], kv[1][0])):
            if default and "nextval(" in default:
                continue  # a sequence of the scratch schema: not portable
            ident = f"{table}.{column}"
            t, c = _ident(table), _ident(column)
            current = have.get((table, column))
            if current is None:
                cur.execute(f"ALTER TABLE {t} ADD COLUMN {c} {typ}" + (f" DEFAULT {default}" if default else ""))
                done.append(f"{ident}: column added")
                current = (typ, default, False)
            else:
                if current[0].split("(")[0] != typ.split("(")[0]:   # a text column without its length limit is fine
                    log.warning("column %s is %s here, %s in the schema: left as it is", ident, current[0], typ)
                if default and current[1] != default:
                    cur.execute(f"ALTER TABLE {t} ALTER COLUMN {c} SET DEFAULT {default}")
                    done.append(f"{ident}: default restored")
            if notnull and not current[2]:
                if default:
                    cur.execute(f"UPDATE {t} SET {c} = DEFAULT WHERE {c} IS NULL")
                    if cur.rowcount:
                        done.append(f"{ident}: {cur.rowcount} empty values filled with the default")
                cur.execute("SAVEPOINT repair")
                try:
                    cur.execute(f"ALTER TABLE {t} ALTER COLUMN {c} SET NOT NULL")
                    done.append(f"{ident}: NOT NULL restored")
                except psycopg2.errors.NotNullViolation:
                    cur.execute("ROLLBACK TO SAVEPOINT repair")
                    log.warning("column %s has empty values: NOT NULL could not be restored", ident)
                    incomplete = True
                cur.execute("RELEASE SAVEPOINT repair")
        for change in done:
            log.info("schema repaired: %s", change)
        return done, incomplete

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
        # One row per team: a ranking that lists a team twice (the backup API did on 2026-11-12)
        # would otherwise fail the whole insert. The better rank wins.
        best: dict[int, RankedTeam] = {}
        for t, tid in resolved:
            if tid is not None and (tid not in best or t.rank < best[tid].rank):
                best[tid] = t
        resolved = [(t, tid) for tid, t in best.items()]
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

    def save_match(self, match: Match, html: str | None = None, url: str = "", issues=(),
                   source: str = "hltv") -> None:
        """Insert one match and everything scraped from its page in a single
        transaction; archive the raw page, record validation issues and mark
        it done in the queue."""
        try:
            self._save_match(match, html, url, issues, source)
        except Exception:
            self._map_ids = None  # a rolled-back transaction may have registered a map
            raise

    def _save_match(self, match: Match, html: str | None, url: str, issues, source: str) -> None:
        from .parsers import PARSER_VERSION

        with self.con, self.con.cursor() as cur:
            if html is not None:
                cur.execute(
                    # The earliest proven receipt anchors the historical ranking day.
                    # Keep fetched_at as the clock for the newest HTML and freshness checks.
                    # The daily table can change in place. Store the exact ranks seen
                    # at acquisition in the same statement and never re-date an old page.
                    "INSERT INTO raw_pages (matchid, url, html_gz, earliest_known_at, first_rank_snapshot) "
                    "SELECT %s, %s, %s, now(), jsonb_build_object("
                    "  'day', snap.d, 'ranks', jsonb_object_agg(t.id::text, r.rank)) "
                    "FROM (SELECT max(date) AS d FROM team_rankings "
                    "      WHERE date <= (now() AT TIME ZONE 'UTC')::date) snap "
                    "CROSS JOIN unnest(%s::int[]) AS t(id) "
                    "LEFT JOIN team_rankings r ON r.date = snap.d AND r.teamid = t.id "
                    "GROUP BY snap.d "
                    "ON CONFLICT (matchid) DO UPDATE SET url = EXCLUDED.url, html_gz = EXCLUDED.html_gz, "
                    "earliest_known_at = COALESCE(raw_pages.earliest_known_at, raw_pages.fetched_at), "
                    "fetched_at = now()",
                    (match.match_id, url, psycopg2.Binary(gzip.compress(compact_html(html).encode("utf-8"))),
                     [match.team1.team_id, match.team2.team_id]),
                )
            if source == "cito":
                # A primary read may have won the race while the fallback was
                # in flight. Lock queue then match in the same order as HLTV.
                cur.execute("SELECT matchid FROM scrape_queue WHERE matchid=%s FOR UPDATE", (match.match_id,))
                cur.execute("INSERT INTO match_overview(matchid,event,date,parser_version,source) "
                            "VALUES (%s,%s,%s,0,'cito') ON CONFLICT (matchid) DO NOTHING RETURNING matchid",
                            (match.match_id, match.event, match.date))
                if not cur.fetchone():
                    return
            if source == "hltv":
                cur.execute(
                    "UPDATE scrape_queue SET status = 'done', last_error = NULL, updated_at = now() WHERE matchid = %s",
                    (match.match_id,),
                )
            else:  # stored from the failsafe: keep it queued so HLTV data replaces it later
                cur.execute(
                    "UPDATE scrape_queue SET status = 'fallback', last_error = %s, updated_at = now(), "
                    "not_before = now() + interval '1 hour' WHERE matchid = %s",
                    (f"stored from {source}; waiting for HLTV", match.match_id),
                )
            cur.execute(
                "INSERT INTO match_overview (matchid, event, date, parser_version, source, forfeited_maps, lan) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (matchid) DO UPDATE SET event = EXCLUDED.event, date = EXCLUDED.date, "
                "parser_version = EXCLUDED.parser_version, source = EXCLUDED.source, "
                "forfeited_maps = EXCLUDED.forfeited_maps, lan = COALESCE(EXCLUDED.lan, match_overview.lan)",
                (match.match_id, match.event, match.date, PARSER_VERSION if source == "hltv" else 0, source,
                 match.forfeited_maps, getattr(match, "lan", None)),
            )
            # A re-save (re-scrape, reparse, HLTV correction) replaces the match's rows wholesale.
            for table in ("data_issues", "player_stats", "matches", "match_maps"):
                cur.execute(f"DELETE FROM {table} WHERE matchid = %s", (match.match_id,))
            if issues:
                execute_values(
                    cur,
                    "INSERT INTO data_issues (matchid, severity, code, message) VALUES %s",
                    [(match.match_id, i.severity, i.code, i.message) for i in issues],
                )
            teams = {t.team_id: (t.team_id, t.name, t.country, t.country_name) for t in (match.team1, match.team2)}
            self._upsert_teams(cur, list(teams.values()))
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
                    "ON CONFLICT (matchid, playerid, teamid, mapid, sideid) DO UPDATE SET "
                    "k = EXCLUDED.k, d = EXCLUDED.d, ek = EXCLUDED.ek, ed = EXCLUDED.ed, "
                    "roundswing = EXCLUDED.roundswing, adr = EXCLUDED.adr, eadr = EXCLUDED.eadr, "
                    "kast = EXCLUDED.kast, ekast = EXCLUDED.ekast, rating = EXCLUDED.rating",
                    [(*k, *v) for k, v in stat_rows.items()],
                )
            if match.maps:
                execute_values(
                    cur,
                    "INSERT INTO match_maps (matchid, number, mapid, mapstatsid, url, start_ct, picked_by) VALUES %s",
                    [(match.match_id, m.number, self._map_id(cur, m.map), m.mapstats_id, m.mapstats_url,
                      m.start_ct, m.picked_by) for m in match.maps],
                )
            if source == "cito":
                for m in match.maps:
                    if m.feed_headshots:
                        self.store_feed_hs(cur, match.match_id, m.number, self._map_id(cur, m.map), m.feed_headshots)
            cur.execute("DELETE FROM map_vetoes WHERE matchid = %s", (match.match_id,))
            if match.vetoes:
                execute_values(
                    cur,
                    "INSERT INTO map_vetoes (matchid, step, teamid, action, mapid) VALUES %s",
                    [(match.match_id, v.step, v.team_id, v.action, self._map_id(cur, v.map)) for v in match.vetoes],
                )
            if match.maps:
                # (re)saved match: its map-stats pages not stored yet are worth trying right away
                cur.execute("UPDATE mapstats_page_status SET not_before = NULL WHERE mapstatsid = ANY(%s)",
                            ([m.mapstats_id for m in match.maps if m.mapstats_id],))
                flag_regrade(cur, match.match_id)

    # -- headshots (map-stats pages) ----------------------------------------------

    @staticmethod
    def store_feed_hs(cur, mid, number, mapid, rows, dry=False, *, source="cito"):
        """Keep independent results with no fabricated HLTV URL or mapstats ID."""
        if source not in ("cito", "cs2observer"):
            raise ValueError("Unknown backup scoreboard source")
        lock = "" if dry else " FOR SHARE"
        cur.execute("""SELECT playerid,teamid,k FROM player_stats WHERE matchid=%s AND mapid=%s
                       AND sideid=0""" + lock, (mid,mapid))
        expected = cur.fetchall()
        if (len(rows) != 10 or len(expected) != 10 or len({r[0] for r in rows}) != 10
                or set(expected) != {r[:3] for r in rows} or not any(r[3] for r in rows)
                or any(type(r[3]) is not int or not 0 <= r[3] <= r[2] for r in rows)):
            raise ValueError("Invalid backup scoreboard")
        cur.execute("""SELECT mapid,playerid,teamid,k,hs FROM feed_map_hs
                       WHERE matchid=%s AND number=%s""" + lock, (mid,number))
        existing = set(cur.fetchall())
        full = {(mapid,*r) for r in rows}
        if existing - full:
            raise ValueError(f"Conflicting backup results for {mid} map {number}")
        if source == "cs2observer" and existing and existing != full:
            raise ValueError("Cannot mix a partial backup with a second source")
        if dry or existing == full:
            return 0, len(existing)
        execute_values(cur, """INSERT INTO feed_map_hs(matchid,number,mapid,playerid,teamid,k,hs,source)
                       VALUES %s ON CONFLICT DO NOTHING""", [(mid,number,*r,source) for r in full - existing])
        count = cur.rowcount
        if source == "cs2observer" and count != 10:
            raise RuntimeError("Concurrent backup scoreboard write")
        cur.execute("""SELECT mapid,playerid,teamid,k,hs FROM feed_map_hs
                       WHERE matchid=%s AND number=%s""", (mid,number))
        if set(cur.fetchall()) != full:
            raise RuntimeError("Backup scoreboard readback mismatch")
        return count, len(existing)

    def headshots_todo(self, limit: int = 80, days: int | None = None, oldest_first: bool = False,
                       shard: tuple[int, int] | None = None) -> list[tuple]:
        """Played maps (every stored match, or the last ``days``) whose map-stats page is not stored
        yet, newest first: (matchid, mapstatsid, url, mapid). Failed pages come back after their
        wait (``not_before``) - never dropped. ``shard=(i, n)``: machine i of n (see SHARD_SQL)."""
        index, count = shard or (0, 1)
        order = "ASC" if oldest_first else "DESC"
        with self.con.cursor() as cur:
            cur.execute(
                f"""SELECT mm.matchid, mm.mapstatsid, mm.url, mm.mapid
                   FROM match_maps mm
                   JOIN match_overview mo USING (matchid)
                   LEFT JOIN ({COMPLETE_MAPS}) h USING (matchid, number, mapstatsid)
                   LEFT JOIN mapstats_page_status st ON st.mapstatsid = mm.mapstatsid AND st.kind = 'overview'
                   WHERE mm.mapstatsid IS NOT NULL AND mm.url IS NOT NULL AND h.mapstatsid IS NULL
                     AND (%s::int IS NULL OR mo.date >= current_date - %s::int)
                     AND (st.not_before IS NULL OR st.not_before <= now())
                     AND {SHARD_SQL.format(id="mm.mapstatsid")}
                   GROUP BY mm.matchid, mm.mapstatsid, mm.url, mm.mapid, mo.date
                   ORDER BY mo.date {order}, mm.matchid {order}, mm.mapstatsid
                   LIMIT %s""",
                (days, days, count, count, index, limit),
            )
            rows = cur.fetchall()
        self.con.commit()
        return rows

    def headshot_coverage(self) -> dict:
        """How complete the headshot data is, over every stored match."""
        with self.con.cursor() as cur:
            cur.execute(
                f"""SELECT count(DISTINCT mo.matchid),
                          count(DISTINCT mo.matchid) FILTER (WHERE mm.matchid IS NULL),
                          count(mm.mapstatsid),
                          count(h.mapstatsid),
                          count(st.mapstatsid) FILTER (WHERE h.mapstatsid IS NULL AND st.attempts > 0),
                          count(*) FILTER (WHERE mm.matchid IS NOT NULL AND mm.mapstatsid IS NULL)
                   FROM match_overview mo
                   LEFT JOIN match_maps mm USING (matchid)
                   LEFT JOIN ({COMPLETE_MAPS}) h USING (matchid, number, mapstatsid)
                   LEFT JOIN mapstats_page_status st ON st.mapstatsid = mm.mapstatsid AND st.kind = 'overview'"""
            )
            row = cur.fetchone()
        self.con.commit()
        keys = ("matches", "matches_without_maps", "maps", "maps_with_headshots", "maps_failing",
                "maps_without_stats_page")
        return dict(zip(keys, row))

    def map_kills(self, match_id: int, map_id: int) -> dict[int, int]:
        """Kills per player on one map (all sides) as stored from the match page."""
        with self.con.cursor() as cur:
            cur.execute("SELECT playerid, k FROM player_stats WHERE matchid = %s AND mapid = %s AND sideid = %s",
                        (match_id, map_id, SIDE_IDS["total"]))
            return dict(cur.fetchall())

    def save_headshots(self, match_id: int, mapstats_id: int, rows) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM map_headshots WHERE mapstatsid = %s", (mapstats_id,))
            execute_values(
                cur,
                "INSERT INTO map_headshots (mapstatsid, matchid, playerid, k, hs) VALUES %s",
                [(mapstats_id, match_id, r.player_id, r.k, r.hs) for r in rows],
            )
            cur.execute("DELETE FROM mapstats_page_status WHERE mapstatsid = %s AND kind = 'overview'", (mapstats_id,))
            flag_regrade(cur, match_id)

    def mark_headshots_failed(self, mapstats_id: int, error: str, minutes: float = 60) -> None:
        self.mark_mapstats_failed(mapstats_id, "overview", error, minutes)

    # -- map-stats pages: scoreboard detail + round history ("overview"), economy ----------

    MAPSTATS_KINDS = ("overview", "economy")

    def mapstats_todo(self, kind: str, limit: int = 80, days: int | None = None, oldest_first: bool = False,
                      shard: tuple[int, int] | None = None) -> list[tuple]:
        """Played maps whose ``kind`` page is not read yet (or was read by an older parser), newest
        first: (matchid, mapstatsid, url, mapid). Failed pages come back after their wait."""
        from .parsers import MAPSTATS_VERSIONS

        index, count = shard or (0, 1)
        order = "ASC" if oldest_first else "DESC"
        with self.con.cursor() as cur:
            cur.execute(
                f"""SELECT mm.matchid, mm.mapstatsid, mm.url, mm.mapid
                   FROM match_maps mm
                   JOIN match_overview mo USING (matchid)
                   LEFT JOIN mapstats_pages pg ON pg.mapstatsid = mm.mapstatsid AND pg.kind = %s
                   LEFT JOIN mapstats_page_status st ON st.mapstatsid = mm.mapstatsid AND st.kind = %s
                   WHERE mm.mapstatsid IS NOT NULL AND mm.url IS NOT NULL
                     AND (pg.mapstatsid IS NULL OR pg.parser_version < %s)
                     AND (%s::int IS NULL OR mo.date >= current_date - %s::int)
                     AND (st.not_before IS NULL OR st.not_before <= now())
                     AND {SHARD_SQL.format(id="mm.mapstatsid")}
                   GROUP BY mm.matchid, mm.mapstatsid, mm.url, mm.mapid, mo.date
                   ORDER BY mo.date {order}, mm.matchid {order}, mm.mapstatsid
                   LIMIT %s""",
                (kind, kind, MAPSTATS_VERSIONS[kind], days, days, count, count, index, limit),
            )
            rows = cur.fetchall()
        self.con.commit()
        return rows

    def map_rounds_played(self, match_id: int, map_id: int) -> int | None:
        """Rounds played on one map: both teams' scores from the match page."""
        with self.con.cursor() as cur:
            cur.execute("SELECT sum(score) FROM matches WHERE matchid = %s AND mapid = %s AND sideid = %s",
                        (match_id, map_id, SIDE_IDS["total"]))
            row = cur.fetchone()
        self.con.commit()
        return int(row[0]) if row and row[0] is not None else None

    def map_team_scores(self, mapstats_id: int) -> dict[int, int]:
        """Each team's final score on one map (match page, overtime included): teamid -> rounds won."""
        with self.con.cursor() as cur:
            cur.execute("SELECT m.teamid, m.score FROM match_maps mm JOIN matches m ON m.matchid = mm.matchid "
                        "AND m.mapid = mm.mapid AND m.sideid = %s WHERE mm.mapstatsid = %s AND m.score IS NOT NULL",
                        (SIDE_IDS["total"], mapstats_id))
            rows = cur.fetchall()
        self.con.commit()
        return {teamid: score for teamid, score in rows}

    def clear_stale_failures(self, kind: str) -> int:
        """Failure rows of pages already read by the current parser (marked current by another
        writer, e.g. the archive import, which never cleared them): they are not failing."""
        from .parsers import MAPSTATS_VERSIONS

        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM mapstats_page_status st USING mapstats_pages pg WHERE pg.mapstatsid = st.mapstatsid "
                        "AND pg.kind = st.kind AND st.kind = %s AND pg.parser_version >= %s", (kind, MAPSTATS_VERSIONS[kind]))
            return cur.rowcount

    def stamp_regulation_overview(self) -> int:
        """Overview parser 2 only changed maps that went to overtime: mark the pages of regulation
        maps (both scores known, at most 24 rounds) read by parser 1 as current, so only the
        overtime maps are read again. Returns how many were marked."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                """UPDATE mapstats_pages pg SET parser_version = 2
                   FROM (SELECT mm.mapstatsid FROM match_maps mm
                         JOIN matches m ON m.matchid = mm.matchid AND m.mapid = mm.mapid AND m.sideid = %s
                         WHERE mm.mapstatsid IS NOT NULL
                         GROUP BY mm.mapstatsid HAVING count(m.score) = 2 AND sum(m.score) <= 24) reg
                   WHERE pg.mapstatsid = reg.mapstatsid AND pg.kind = 'overview' AND pg.parser_version = 1""",
                (SIDE_IDS["total"],))
            return cur.rowcount

    def match_teams(self, match_id: int) -> dict[str, int]:
        """The two teams of a stored match: name -> teamid."""
        with self.con.cursor() as cur:
            cur.execute("SELECT DISTINCT t.name, t.teamid FROM matches m JOIN teams t USING (teamid) "
                        "WHERE m.matchid = %s AND m.mapid = 0", (match_id,))
            rows = cur.fetchall()
        self.con.commit()
        return {name: tid for name, tid in rows}

    @staticmethod
    def _team_lookup(teams: dict[str, int]):
        from .props.grade import opponent_fit

        def find(name: str) -> int | None:
            if name in teams:
                return teams[name]
            best = max(teams.items(), key=lambda kv: opponent_fit(name, kv[0]), default=(None, None))
            return best[1] if best[0] is not None and opponent_fit(name, best[0]) > 0 else None
        return find

    def save_mapstats_overview(self, match_id: int, mapstats_id: int, detail, html: str | None = None) -> None:
        """The scoreboard detail (every side) and the round history of one map, plus its headshots
        (map_headshots, what the grader reads) and the archived page."""
        from .parsers import MAPSTATS_VERSIONS

        team_of = self._team_lookup(self.match_teams(match_id))
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM map_headshots WHERE mapstatsid = %s", (mapstats_id,))
            execute_values(cur, "INSERT INTO map_headshots (mapstatsid, matchid, playerid, k, hs) VALUES %s",
                           [(mapstats_id, match_id, r.player_id, r.k, r.hs) for r in detail.headshots])
            cur.execute("DELETE FROM map_player_stats WHERE mapstatsid = %s", (mapstats_id,))
            execute_values(
                cur,
                "INSERT INTO map_player_stats (mapstatsid, matchid, playerid, teamid, sideid, k, hs, a, fa, d, td, ok, od, "
                "mk, clutches, kast, adr, swing, rating, ek, ehs, ed, etd, eok, eod, ekast, eadr) VALUES %s",
                [(mapstats_id, match_id, p.player_id, team_of(p.team), SIDE_IDS[p.side], p.k, p.hs, p.a, p.fa, p.d,
                  p.td, p.ok, p.od, p.mk, p.clutches, p.kast, p.adr, p.swing, p.rating, p.ek, p.ehs, p.ed, p.etd,
                  p.eok, p.eod, p.ekast, p.eadr) for p in detail.players],
            )
            cur.execute("DELETE FROM map_rounds WHERE mapstatsid = %s", (mapstats_id,))
            rounds = [(mapstats_id, match_id, r.round, r.half, team_of(r.winner), r.winner_side, r.win_type)
                      for r in detail.rounds]
            if any(r[4] is None for r in rounds):
                raise ValueError("round history names a team that is not in the match")
            if rounds:
                execute_values(cur, "INSERT INTO map_rounds (mapstatsid, matchid, round, half, winnerid, winner_side, "
                                    "win_type) VALUES %s", rounds)
            self._mark_mapstats_page(cur, mapstats_id, "overview", match_id, MAPSTATS_VERSIONS["overview"], html)
            flag_regrade(cur, match_id)

    def save_economy(self, match_id: int, mapstats_id: int, rows, html: str | None = None) -> None:
        from .parsers import MAPSTATS_VERSIONS

        team_of = self._team_lookup(self.match_teams(match_id))
        values = [(mapstats_id, match_id, r.round, r.half, team_of(r.team), r.side, r.equipment, r.buy, r.won) for r in rows]
        if any(v[4] is None for v in values):
            raise ValueError("economy page names a team that is not in the match")
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM map_round_economy WHERE mapstatsid = %s", (mapstats_id,))
            execute_values(cur, "INSERT INTO map_round_economy (mapstatsid, matchid, round, half, teamid, side, equipment, "
                                "buy, won) VALUES %s", values)
            self._mark_mapstats_page(cur, mapstats_id, "economy", match_id, MAPSTATS_VERSIONS["economy"], html)

    @staticmethod
    def _mark_mapstats_page(cur, mapstats_id: int, kind: str, match_id: int, version: int, html: str | None) -> None:
        fetched = bool(html)
        # Keep an existing replay copy up to date. New maps only need the parsed
        # facts and parser marker. Never remove a previous archive on a retry.
        if html and os.getenv("HLTV_MAP_STATS_ONLY") == "1":
            cur.execute("SELECT 1 FROM mapstats_pages WHERE mapstatsid = %s AND kind = %s AND html_gz IS NOT NULL",
                        (mapstats_id, kind))
            if cur.fetchone() is None:
                html = None
        if html and not _archive_room(cur):
            html = None   # stored as read, without the page itself (see ARCHIVE_LIMIT_BYTES)
        cur.execute(
            "INSERT INTO mapstats_pages (mapstatsid, kind, matchid, parser_version, html_gz) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (mapstatsid, kind) DO UPDATE SET parser_version = EXCLUDED.parser_version, "
            "fetched_at = CASE WHEN %s THEN now() ELSE mapstats_pages.fetched_at END, "
            "html_gz = coalesce(EXCLUDED.html_gz, mapstats_pages.html_gz)",
            (mapstats_id, kind, match_id, version, gzip.compress(html.encode("utf-8")) if html else None, fetched),
        )
        cur.execute("DELETE FROM mapstats_page_status WHERE mapstatsid = %s AND kind = %s", (mapstats_id, kind))

    def mark_mapstats_failed(self, mapstats_id: int, kind: str, error: str, minutes: float = 60) -> None:
        """Retry later: 1 h after the first failure, doubling each time up to once a day - never dropped."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO mapstats_page_status (mapstatsid, kind, attempts, last_error, not_before) "
                "VALUES (%s, %s, 1, %s, now() + make_interval(mins => %s)) "
                "ON CONFLICT (mapstatsid, kind) DO UPDATE SET attempts = mapstats_page_status.attempts + 1, "
                "last_error = EXCLUDED.last_error, updated_at = now(), "
                "not_before = now() + least(%s * power(2, mapstats_page_status.attempts), 1440) * interval '1 minute'",
                (mapstats_id, kind, error[:500], minutes, minutes),
            )

    def release_refused(self, kind: str) -> int:
        """The pages open again: pages that only waited because HLTV refused them (BlockedError) are due now."""
        with self.con, self.con.cursor() as cur:
            if kind == "weapons":
                cur.execute("UPDATE weapons_status SET attempts = 0, not_before = NULL "
                            "WHERE last_error LIKE 'BlockedError%' AND attempts > 0")
            else:
                cur.execute("UPDATE mapstats_page_status SET not_before = NULL "
                            "WHERE kind = %s AND last_error LIKE 'BlockedError%%' AND not_before IS NOT NULL", (kind,))
            return cur.rowcount

    def maps_without_headshots(self) -> int:
        """Played maps with a stats ID and at least one missing or inconsistent count."""
        with self.con.cursor() as cur:
            cur.execute(f"SELECT {MISSING_COUNT}")
            n = cur.fetchone()[0]
        self.con.commit()
        return n

    def archived_mapstats(self, kind: str, batch: int = 50):
        """(matchid, mapstatsid, html) of archived pages read by an older parser version, in batches."""
        from .parsers import MAPSTATS_VERSIONS

        with self.con.cursor() as cur:
            cur.execute("SELECT mapstatsid FROM mapstats_pages WHERE kind = %s AND html_gz IS NOT NULL "
                        "AND parser_version < %s ORDER BY mapstatsid", (kind, MAPSTATS_VERSIONS[kind]))
            ids = [r[0] for r in cur.fetchall()]
        self.con.commit()
        for i in range(0, len(ids), batch):
            with self.con.cursor() as cur:
                cur.execute("SELECT matchid, mapstatsid, html_gz FROM mapstats_pages WHERE kind = %s AND mapstatsid = ANY(%s) "
                            "ORDER BY mapstatsid", (kind, ids[i:i + batch]))
                rows = cur.fetchall()
            self.con.commit()
            for match_id, sid, blob in rows:
                yield match_id, sid, gzip.decompress(bytes(blob)).decode("utf-8")

    def mapstats_coverage(self) -> dict:
        """How complete the map-stats data is: maps, maps with each page kind, failing pages."""
        with self.con.cursor() as cur:
            cur.execute(
                f"""SELECT (SELECT count(*) FROM match_maps WHERE mapstatsid IS NOT NULL),
                          (SELECT count(*) FROM mapstats_pages JOIN match_maps USING (matchid,mapstatsid)
                              WHERE kind = 'overview'),
                          (SELECT count(*) FROM mapstats_pages JOIN match_maps USING (matchid,mapstatsid)
                              WHERE kind = 'economy'),
                          (SELECT count(*) FROM ({COMPLETE_MAPS}) h),
                          (SELECT count(*) FROM match_maps mm WHERE EXISTS (
                             SELECT FROM map_rounds r WHERE r.matchid=mm.matchid AND r.mapstatsid=mm.mapstatsid)),
                          (SELECT count(*) FROM mapstats_page_status WHERE attempts > 0),
                          (SELECT count(*) FROM match_maps WHERE start_ct IS NOT NULL),
                          (SELECT count(DISTINCT matchid) FROM map_vetoes)"""
            )
            row = cur.fetchone()
        self.con.commit()
        keys = ("maps", "overview_read", "economy_read", "maps_with_headshots", "maps_with_rounds", "pages_failing",
                "maps_with_start_side", "matches_with_veto")
        return dict(zip(keys, row))

    # -- roles (Liquipedia) and weapon kills (HLTV weapon pages) --------------------

    def recent_players(self, days: int = 90) -> list[tuple]:
        """Players seen in the last ``days``, most recent first, with the team of their latest
        match: (playerid, nickname, team name)."""
        with self.con.cursor() as cur:
            cur.execute(
                """SELECT playerid, nickname, team FROM (
                       SELECT DISTINCT ON (ps.playerid) ps.playerid, p.name AS nickname, t.name AS team,
                              mo.date, ps.matchid
                       FROM player_stats ps
                       JOIN match_overview mo USING (matchid)
                       JOIN players p USING (playerid)
                       JOIN teams t ON t.teamid = ps.teamid
                       WHERE mo.date >= current_date - %s
                       ORDER BY ps.playerid, mo.date DESC, ps.matchid DESC) latest
                   ORDER BY date DESC, matchid DESC, playerid""",
                (days,),
            )
            rows = cur.fetchall()
        self.con.commit()
        return rows

    def save_roles(self, rows) -> None:
        """rows: (playerid, nickname, hltv_team, PlayerRole, team_match)."""
        if not rows:
            return
        with self.con, self.con.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO player_roles (playerid, nickname, hltv_team, wiki_title, wiki_team, roles, "
                "is_igl, is_awper, team_match, status) VALUES %s "
                "ON CONFLICT (playerid) DO UPDATE SET nickname = EXCLUDED.nickname, hltv_team = EXCLUDED.hltv_team, "
                "wiki_title = EXCLUDED.wiki_title, wiki_team = EXCLUDED.wiki_team, roles = EXCLUDED.roles, "
                "is_igl = EXCLUDED.is_igl, is_awper = EXCLUDED.is_awper, team_match = EXCLUDED.team_match, "
                "status = EXCLUDED.status, updated_at = now()",
                [(pid, nick, team, r.wiki_title, r.wiki_team, ",".join(r.roles),
                  "igl" in r.roles, "awp" in r.roles, match, r.status)
                 for pid, nick, team, r, match in rows],
            )

    def weapons_todo(self, limit: int = 80, days: int = 90, refresh_days: int = 7,
                     max_attempts: int = 5, played_refresh_hours: float = 20, recent_days: int = 7,
                     week_wait_hours: float = 6) -> list[tuple]:
        """Recently seen players whose weapon page is due: never read, older than
        ``refresh_days``, or read before a match they have played since (once that read is
        ``played_refresh_hours`` old). Order: players on the props board (a line for a match not
        started yet) first, then never read, then the oldest read: (playerid, nickname). 2026-12-05: with
        never-read first, a scan's time budget went to new players while board players waited.

        2026-12-05: Leen and next1me were read on Nov 29 and, with a weekly refresh only, kept
        those numbers through the matches they played after it, while on the board.
        Also due: a player who played in the last ``recent_days`` with no last-7-days read covering his
        last match (player_weapon_kills_recent, the week's role), once his last read is ``week_wait_hours``
        old (longer than a scan: a player whose week page fails is tried again a few scans later, not every scan)."""
        with self.con.cursor() as cur:
            cur.execute("SELECT to_regclass('prop_lines') IS NOT NULL")
            has_props = cur.fetchone()[0]
            board = ("""SELECT DISTINCT lower(player) AS name FROM prop_lines
                        WHERE start_time IS NULL OR start_time > now()""" if has_props
                     else "SELECT NULL::text AS name WHERE false")
            cur.execute("SELECT to_regclass('player_weapon_kills_recent') IS NOT NULL")
            week = ("""LEFT JOIN (SELECT playerid, max(end_date) AS week_end FROM player_weapon_kills_recent
                                  GROUP BY playerid) wk USING (playerid)""" if cur.fetchone()[0]
                    else "LEFT JOIN (SELECT NULL::int AS playerid, NULL::date AS week_end WHERE false) wk USING (playerid)")
            cur.execute(
                f"""SELECT p.playerid, p.name
                   FROM (SELECT ps.playerid, max(mo.date) AS last_played
                         FROM player_stats ps JOIN match_overview mo USING (matchid)
                         WHERE mo.date >= current_date - %(days)s GROUP BY ps.playerid) recent
                   JOIN players p USING (playerid)
                   LEFT JOIN weapons_status st USING (playerid)
                   LEFT JOIN ({board}) b ON b.name = lower(p.name)
                   {week}
                   WHERE (st.fetched_at IS NULL
                          OR st.fetched_at < now() - make_interval(days => %(refresh)s)
                          OR (recent.last_played >= (st.fetched_at AT TIME ZONE 'UTC')::date
                              AND st.fetched_at < now() - make_interval(secs => %(played)s))
                          OR (recent.last_played >= current_date - %(recent_days)s
                              AND (wk.week_end IS NULL OR wk.week_end < recent.last_played::date)
                              AND st.fetched_at < now() - make_interval(secs => %(week_wait)s)))
                     AND (coalesce(st.attempts, 0) < %(attempts)s OR st.fetched_at IS NOT NULL)
                     AND (st.not_before IS NULL OR st.not_before <= now())
                   ORDER BY b.name IS NULL, st.fetched_at IS NOT NULL, st.fetched_at,
                            recent.last_played DESC, p.playerid
                   LIMIT %(limit)s""",
                {"days": days, "refresh": refresh_days, "attempts": max_attempts,
                 "played": played_refresh_hours * 3600, "limit": limit, "recent_days": recent_days,
                 "week_wait": week_wait_hours * 3600},
            )
            rows = cur.fetchall()
        self.con.commit()
        return rows

    def save_weapons(self, player_id: int, kills: dict[str, int], start: date, end: date) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM player_weapon_kills WHERE playerid = %s", (player_id,))
            execute_values(
                cur,
                "INSERT INTO player_weapon_kills (playerid, weapon, kills, start_date, end_date) VALUES %s",
                [(player_id, w, k, start, end) for w, k in kills.items()],
            )
            cur.execute(
                "INSERT INTO weapons_status (playerid, fetched_at, attempts) VALUES (%s, now(), 0) "
                "ON CONFLICT (playerid) DO UPDATE SET fetched_at = now(), attempts = 0, last_error = NULL, "
                "not_before = NULL, updated_at = now()",
                (player_id,),
            )

    def played_within(self, days: int) -> set[int]:
        """Players with a stored match in the last ``days`` days (who has a this-week weapon page to read)."""
        with self.con.cursor() as cur:
            cur.execute("""SELECT DISTINCT ps.playerid FROM player_stats ps JOIN match_overview mo USING (matchid)
                           WHERE mo.date >= current_date - %s""", (days,))
            out = {r[0] for r in cur.fetchall()}
        self.con.commit()
        return out

    def save_weapons_recent(self, player_id: int, kills: dict[str, int], start: date, end: date) -> None:
        """The last-7-days weapon kills (player_weapon_kills_recent); an empty dict (no kills in the
        window) clears the player's rows, so an old week is never read as this one."""
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM player_weapon_kills_recent WHERE playerid = %s", (player_id,))
            if kills:
                execute_values(
                    cur,
                    "INSERT INTO player_weapon_kills_recent (playerid, weapon, kills, start_date, end_date) VALUES %s",
                    [(player_id, w, k, start, end) for w, k in kills.items()],
                )

    def mark_weapons_failed(self, player_id: int, error: str, minutes: float = 60) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO weapons_status (playerid, attempts, last_error, not_before) "
                "VALUES (%s, 1, %s, now() + make_interval(mins => %s)) "
                "ON CONFLICT (playerid) DO UPDATE SET attempts = weapons_status.attempts + 1, "
                "last_error = EXCLUDED.last_error, not_before = EXCLUDED.not_before, updated_at = now()",
                (player_id, error[:500], minutes),
            )

    def awp_summary(self, min_kills: int = 100) -> list[tuple]:
        """Players by AWP share band and Liquipedia AWPer role (team-matched pages only):
        (band, liquipedia awper True/False/None, players)."""
        with self.con.cursor() as cur:
            cur.execute(
                """SELECT CASE WHEN awp_share >= 0.25 THEN '>=25%%' WHEN awp_share >= 0.10 THEN '10-25%%'
                              ELSE '<10%%' END AS band,
                          CASE WHEN team_match THEN is_awper END AS awper, count(*)
                   FROM player_awp WHERE kills >= %s GROUP BY 1, 2 ORDER BY 1, 2""",
                (min_kills,),
            )
            rows = cur.fetchall()
        self.con.commit()
        return rows

    # -- PrizePicks / Underdog lines (props workflow) for CS2 Scout --------------------

    def props_writer_active(self, writer: str, minutes: float) -> bool:
        """Has ``writer`` saved props within the last ``minutes``?"""
        with self.con.cursor() as cur:
            cur.execute("SELECT max(checked_at) FROM prop_status WHERE writer = %s", (writer,))
            row = cur.fetchone()
        self.con.commit()
        if not row or row[0] is None:
            return False
        from datetime import datetime, timezone
        return (datetime.now(timezone.utc) - row[0]).total_seconds() < minutes * 60

    def save_props(self, lines: pd.DataFrame, grades: pd.DataFrame | None, status: dict | None,
                   writer: str = "github", hs_revision: str | None = None) -> None:
        """Replace the stored board, grades and per-book status in one transaction (readers never
        see a half-written board). ``start_time`` columns must already be timezone-aware."""
        def val(v):
            if v is None or (isinstance(v, float) and v != v) or v is pd.NaT:
                return None
            if isinstance(v, pd.Timestamp):
                return v.to_pydatetime()
            return v.item() if hasattr(v, "item") else v

        def rows(df, cols):
            return [tuple(val(r.get(c)) for c in cols) for r in df.to_dict("records")]

        line_cols = ["book", "line_id", "start_time", "player", "team", "opponent", "market", "maps", "line",
                     "odds_type", "open_line", "prev_line", "move", "moves", "moved_at", "first_seen",
                     "other_line", "higher", "lower", "stat"]
        grade_cols = ["book", "line_id", "start_time", "player", "team", "opponent", "market", "maps", "line",
                      "odds_type", "status", "result", "actual", "map_values", "matchid", "note"]
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM prop_lines")
            if len(lines):
                execute_values(cur, f"INSERT INTO prop_lines ({', '.join(line_cols)}) VALUES %s "
                                    "ON CONFLICT (book, line_id) DO NOTHING", rows(lines.reindex(columns=line_cols), line_cols))
            if grades is not None and len(grades):
                cur.execute("DELETE FROM prop_grades")
                execute_values(cur, f"INSERT INTO prop_grades ({', '.join(grade_cols)}) VALUES %s "
                                    "ON CONFLICT (book, line_id) DO NOTHING",
                               rows(grades.reindex(columns=grade_cols), grade_cols))
                if hs_revision and writer == "github":
                    cur.execute("DELETE FROM scraper_state WHERE key='hs:regrade' AND value=%s", (hs_revision,))
            if status:
                cur.execute("DELETE FROM prop_status")
                execute_values(cur, "INSERT INTO prop_status (book, ok, lines, source, error, checked_at, last_ok, writer) VALUES %s",
                               [(book, bool(s.get("ok")), s.get("lines"), s.get("source") or None, s.get("error") or None,
                                 s.get("checked_at") or None, s.get("last_ok") or None, writer)
                                for book, s in status.items()])

    # -- scrape queue & raw page archive ---------------------------------------

    def queued_match_ids(self) -> set[int]:
        with self.con.cursor() as cur:
            cur.execute("SELECT matchid FROM scrape_queue")
            return {r[0] for r in cur.fetchall()}

    def enqueue(self, results: list[Result]) -> int:
        if not results:
            return 0
        with self.con, self.con.cursor() as cur:
            inserted = execute_values(
                cur,
                "INSERT INTO scrape_queue (matchid, url, team1, score1, team2, score2, event, format, status, attempts) "
                "VALUES %s ON CONFLICT (matchid) DO NOTHING RETURNING matchid",
                [(r.match_id, r.url, r.team1, r.score1, r.team2, r.score2, r.event, r.format, "pending", 0)
                 for r in results],
                fetch=True,  # rowcount only covers the last page of a multi-page insert
            )
            return len(inserted)

    def requeue_missing_pages(self) -> int:
        """Queue every stored match whose page is not archived (a database restored from a partial
        export, or rows stored from the failsafe API): the scan reads them again from HLTV, which
        restores map order, vetoes, archived pages and everything read from them, and marks the
        match as HLTV data. Returns how many were queued."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                """INSERT INTO scrape_queue (matchid, url, status, attempts)
                   SELECT mo.matchid, 'https://www.hltv.org/matches/' || mo.matchid || '/match', 'pending', 0
                   FROM match_overview mo
                   LEFT JOIN raw_pages rp USING (matchid)
                   WHERE rp.matchid IS NULL
                   ON CONFLICT (matchid) DO UPDATE SET status = 'pending', attempts = 0, not_before = NULL,
                       last_error = 'page missing from the archive', updated_at = now()
                   WHERE scrape_queue.status <> 'pending'"""
            )
            return cur.rowcount

    def requeue_for_correction(self, match_id: int, reason: str, hours: float = 6) -> bool:
        """Scrape a stored match page again (HLTV corrected its stats after we saved it), at most
        once per ``hours``. Returns True when it was queued."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO scrape_queue (matchid, url, status) SELECT matchid, url, 'done' FROM raw_pages "
                "WHERE matchid = %s ON CONFLICT (matchid) DO NOTHING",
                (match_id,),
            )
            cur.execute(
                "UPDATE scrape_queue SET status = 'pending', attempts = 0, not_before = NULL, last_error = %s, "
                "updated_at = now() WHERE matchid = %s AND status = 'done' "
                "AND updated_at < now() - make_interval(secs => %s) RETURNING matchid",
                (reason[:2000], match_id, hours * 3600),
            )
            return cur.fetchone() is not None

    def pending(self, max_attempts: int = 5, limit: int | None = None,
                shard: tuple[int, int] | None = None) -> list[Result]:
        """Queued matches still to scrape, newest first (retrying earlier failures).
        ``shard=(i, n)`` keeps machine i's share of n (see SHARD_SQL), so n parallel scrapers split the queue."""
        index, count = shard or (0, 1)
        with self.con.cursor() as cur:
            cur.execute(
                "SELECT matchid, team1, score1, team2, score2, event, url, format FROM scrape_queue "
                "WHERE status <> 'done' AND attempts < %s AND (not_before IS NULL OR not_before <= now()) "
                f"AND {SHARD_SQL.format(id='matchid')} ORDER BY matchid DESC LIMIT %s",
                (max_attempts, count, count, index, limit),
            )
            return [Result(*row) for row in cur.fetchall()]

    def mark_failed(self, match_id: int, error: str) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "UPDATE scrape_queue SET status = 'failed', attempts = attempts + 1, last_error = %s, "
                "updated_at = now() WHERE matchid = %s",
                (error[:2000], match_id),
            )

    def mark_waiting(self, match_id: int, reason: str, minutes: float = 10) -> None:
        """Data not published yet: check again after ``minutes`` without using an attempt.
        Gives up (counts attempts) once the match has been waiting for two days."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "UPDATE scrape_queue SET status = 'waiting', last_error = %s, updated_at = now(), "
                "not_before = now() + make_interval(secs => %s), "
                "attempts = attempts + CASE WHEN found_at < now() - interval '2 days' THEN 1 ELSE 0 END "
                "WHERE matchid = %s",
                (reason[:2000], minutes * 60, match_id),
            )

    def mark_fallback(self, match_id: int, reason: str) -> None:
        """HLTV still unreachable for a match already stored from the failsafe: try again later,
        without using up attempts."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "UPDATE scrape_queue SET status = 'fallback', last_error = %s, updated_at = now(), "
                "not_before = now() + interval '1 hour' WHERE matchid = %s",
                (reason[:2000], match_id),
            )

    def match_source(self, match_id: int) -> str | None:
        with self.con.cursor() as cur:
            cur.execute("SELECT source FROM match_overview WHERE matchid = %s", (match_id,))
            row = cur.fetchone()
        self.con.commit()
        return row[0] if row else None

    def get_state(self, key: str) -> str | None:
        with self.con.cursor() as cur:
            cur.execute("SELECT value FROM scraper_state WHERE key = %s", (key,))
            row = cur.fetchone()
        self.con.commit()
        return row[0] if row else None

    def set_state(self, key: str, value: str) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO scraper_state (key, value) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()",
                (key, value),
            )

    def queue_summary(self) -> pd.DataFrame:
        return self.frame(
            "SELECT status, count(*) AS matches, max(attempts) AS max_attempts FROM scrape_queue GROUP BY status"
        )

    def reset_failed(self) -> int:
        with self.con, self.con.cursor() as cur:
            cur.execute("UPDATE scrape_queue SET status = 'pending', attempts = 0 WHERE status = 'failed'")
            return cur.rowcount

    def raw_pages(self, match_ids: list[int] | None = None, batch: int = 50):
        """Yield (matchid, url, html) from the archive, a batch at a time."""
        with self.con.cursor() as cur:
            cur.execute(
                "SELECT matchid FROM raw_pages WHERE %(ids)s::int[] IS NULL OR matchid = ANY(%(ids)s::int[]) "
                "ORDER BY matchid",
                {"ids": match_ids},
            )
            ids = [r[0] for r in cur.fetchall()]
        for i in range(0, len(ids), batch):
            with self.con.cursor() as cur:
                cur.execute(
                    "SELECT matchid, url, html_gz FROM raw_pages WHERE matchid = ANY(%s) ORDER BY matchid",
                    (ids[i : i + batch],),
                )
                rows = cur.fetchall()
            self.con.commit()
            for match_id, url, blob in rows:
                yield match_id, url, gzip.decompress(bytes(blob)).decode("utf-8")

    def load_match(self, match_id: int) -> Match:
        """Rebuild a stored match from the database (for re-validation)."""
        from .models import MapScore, PlayerStat, Team

        side_names = {v: k for k, v in SIDE_IDS.items()}
        with self.con.cursor() as cur:
            cur.execute("SELECT event, date, forfeited_maps FROM match_overview WHERE matchid = %s", (match_id,))
            event, day, forfeited = cur.fetchone()
            cur.execute(
                "SELECT m.teamid, t.name, mp.name, m.sideid, m.score FROM matches m "
                "JOIN teams t USING (teamid) JOIN maps mp USING (mapid) WHERE m.matchid = %s ORDER BY m.teamid",
                (match_id,),
            )
            score_rows = cur.fetchall()
            cur.execute(
                "SELECT ps.playerid, ps.teamid, mp.name, ps.sideid, k, d, ek, ed, roundswing, adr, eadr, kast, "
                "ekast, rating FROM player_stats ps JOIN maps mp USING (mapid) WHERE ps.matchid = %s",
                (match_id,),
            )
            stat_rows = cur.fetchall()
        self.con.commit()
        teams = list(dict.fromkeys((tid, name) for tid, name, *_ in score_rows)) or [(0, "?"), (1, "?")]
        return Match(
            match_id=match_id, date=day, event=event or "",
            team1=Team(*teams[0]), team2=Team(*teams[-1]),
            scores=[MapScore(tid, mp, side_names[sid], score) for tid, _, mp, sid, score in score_rows],
            player_stats=[PlayerStat(pid, tid, mp, side_names[sid], *vals) for pid, tid, mp, sid, *vals in stat_rows],
            forfeited_maps=forfeited or 0,
        )

    def replace_issues(self, match_id: int, issues) -> None:
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM data_issues WHERE matchid = %s", (match_id,))
            if issues:
                execute_values(
                    cur,
                    "INSERT INTO data_issues (matchid, severity, code, message) VALUES %s",
                    [(match_id, i.severity, i.code, i.message) for i in issues],
                )

    def flagged_match_ids(self) -> list[int]:
        with self.con.cursor() as cur:
            cur.execute("SELECT DISTINCT matchid FROM data_issues ORDER BY matchid")
            ids = [r[0] for r in cur.fetchall()]
        self.con.commit()
        return ids

    def outdated_match_ids(self) -> list[int]:
        """Archived matches extracted by an older parser version."""
        from .parsers import PARSER_VERSION

        with self.con.cursor() as cur:
            cur.execute(
                "SELECT mo.matchid FROM match_overview mo JOIN raw_pages rp USING (matchid) "
                "WHERE mo.parser_version < %s ORDER BY mo.matchid",
                (PARSER_VERSION,),
            )
            ids = [r[0] for r in cur.fetchall()]
        self.con.commit()
        return ids

    def save_events(self, events: list[Event]) -> None:
        """Upsert hltv.org/events (a missing LAN/online label never erases a known one)."""
        if not events:
            return
        with self.con, self.con.cursor() as cur:
            execute_values(
                cur,
                "INSERT INTO events (eventid, name, lan, location) VALUES %s ON CONFLICT (eventid) DO UPDATE SET "
                "name = EXCLUDED.name, lan = COALESCE(EXCLUDED.lan, events.lan), "
                "location = COALESCE(NULLIF(EXCLUDED.location, ''), events.location), updated_at = now()",
                [(e.event_id, e.name, e.lan, e.location) for e in events],
            )

    def save_upcoming(self, matches: list[UpcomingMatch]) -> None:
        """Replace the upcoming-matches snapshot."""
        with self.con, self.con.cursor() as cur:
            cur.execute("DELETE FROM upcoming_matches")
            if matches:
                execute_values(
                    cur,
                    "INSERT INTO upcoming_matches (matchid, time, team1, team2, event, format, stars, live, title, url) "
                    "VALUES %s",
                    [(m.match_id, m.time, m.team1, m.team2, m.event, m.format, m.stars, m.live, m.title, m.url)
                     for m in matches],
                )

    def map_chances_todo(self, hours_ahead: float = 48, refresh_minutes: float = 180,
                         soon_hours: float = 6, soon_refresh_minutes: float = 45) -> list[tuple[int, str]]:
        """Upcoming matches (both teams known, not live) starting within ``hours_ahead`` whose page
        was not read for the veto simulation in the last ``refresh_minutes`` (``soon_refresh_minutes``
        when the match starts within ``soon_hours``). Soonest first: [(matchid, url)]."""
        with self.con.cursor() as cur:
            cur.execute(
                "SELECT u.matchid, u.url FROM upcoming_matches u "
                "LEFT JOIN map_chances_status s ON s.matchid = u.matchid "
                "WHERE NOT u.live AND u.time > now() AND u.time < now() + make_interval(secs => %(ahead)s) "
                "AND coalesce(u.title, '') = '' "
                "AND lower(coalesce(u.team1, '')) NOT IN ('', 'tbd') AND lower(coalesce(u.team2, '')) NOT IN ('', 'tbd') "
                "AND (s.checked_at IS NULL OR s.checked_at < now() - make_interval(secs => CASE "
                "     WHEN u.time < now() + make_interval(secs => %(soon)s) THEN %(soon_every)s ELSE %(every)s END)) "
                "ORDER BY u.time, u.matchid",
                {"ahead": hours_ahead * 3600, "soon": soon_hours * 3600,
                 "soon_every": soon_refresh_minutes * 60, "every": refresh_minutes * 60},
            )
            rows = cur.fetchall()
        self.con.commit()
        return [(int(m), u) for m, u in rows]

    def save_map_chances(self, chances: MapChances) -> int:
        """Replace a match's veto simulation with the one just read; a map whose chance changed
        (or is new) also gets a map_chances_history row. Returns how many chances changed."""
        m = chances.match_id
        with self.con, self.con.cursor() as cur:
            cur.execute("SELECT map, chance FROM map_chances WHERE matchid = %s", (m,))
            before = dict(cur.fetchall())
            moved = [(m, name, pct) for name, pct in chances.chances if before.get(name) != pct]
            cur.execute("DELETE FROM map_chances WHERE matchid = %s", (m,))
            cur.execute("DELETE FROM simulated_vetoes WHERE matchid = %s", (m,))
            cur.execute("DELETE FROM simulated_veto_steps WHERE matchid = %s", (m,))
            execute_values(cur, "INSERT INTO map_chances (matchid, map, chance, position) VALUES %s",
                           [(m, name, pct, i) for i, (name, pct) in enumerate(chances.chances, 1)])
            if moved:
                execute_values(cur, "INSERT INTO map_chances_history (matchid, map, chance) VALUES %s "
                                    "ON CONFLICT DO NOTHING", moved)
            if chances.vetoes:
                execute_values(cur, "INSERT INTO simulated_vetoes (matchid, rank, maps, chance) VALUES %s",
                               [(m, v.rank, list(v.maps), v.chance) for v in chances.vetoes])
                execute_values(cur, "INSERT INTO simulated_veto_steps (matchid, rank, step, team, action, map, chance) "
                                    "VALUES %s",
                               [(m, v.rank, s.step, s.team, s.action, s.map, s.chance)
                                for v in chances.vetoes for s in v.steps])
            cur.execute(
                "INSERT INTO map_chances_status (matchid, checked_at, found, last_error) VALUES (%s, now(), TRUE, NULL) "
                "ON CONFLICT (matchid) DO UPDATE SET checked_at = now(), found = TRUE, last_error = NULL", (m,))
        return len(moved)

    def mark_map_chances(self, match_id: int, error: str | None = None) -> None:
        """A page read without a simulation (error None: HLTV shows none for it yet) or that failed.
        Rows read earlier are kept: they are the last projection HLTV showed."""
        with self.con, self.con.cursor() as cur:
            cur.execute(
                "INSERT INTO map_chances_status (matchid, checked_at, found, last_error) VALUES (%s, now(), FALSE, %s) "
                "ON CONFLICT (matchid) DO UPDATE SET checked_at = now(), found = FALSE, last_error = EXCLUDED.last_error",
                (match_id, error))

    def map_chances_coverage(self) -> dict:
        """Upcoming matches in the next 48 h with both teams known, and how many have map chances."""
        with self.con.cursor() as cur:
            cur.execute(
                "SELECT count(*), count(*) FILTER (WHERE EXISTS (SELECT 1 FROM map_chances c WHERE c.matchid = u.matchid)), "
                "count(*) FILTER (WHERE s.last_error IS NOT NULL) "
                "FROM upcoming_matches u LEFT JOIN map_chances_status s ON s.matchid = u.matchid "
                "WHERE NOT u.live AND u.time > now() AND u.time < now() + interval '48 hours' "
                "AND coalesce(u.title, '') = '' "
                "AND lower(coalesce(u.team1, '')) NOT IN ('', 'tbd') AND lower(coalesce(u.team2, '')) NOT IN ('', 'tbd')")
            total, with_chances, failing = cur.fetchone()
        self.con.commit()
        return {"upcoming_48h": total, "with_map_chances": with_chances, "pages_failing": failing}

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
    def _upsert_teams(cur, teams: list[tuple]) -> None:
        """(teamid, name) or (teamid, name, country, country_name); a missing country never erases a known one."""
        if not teams:
            return
        rows = [(t[0], t[1], t[2] if len(t) > 2 else None, t[3] if len(t) > 3 else None) for t in teams]
        execute_values(
            cur,
            "INSERT INTO teams (teamid, name, country, country_name) VALUES %s ON CONFLICT (teamid) DO UPDATE SET "
            "name = EXCLUDED.name, country = COALESCE(EXCLUDED.country, teams.country), "
            "country_name = COALESCE(EXCLUDED.country_name, teams.country_name)",
            rows,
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
