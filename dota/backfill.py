"""One-year backfill of every active player's series (``dota-collector backfill-players``).

The regular scan only stores what /results lists from now on, and its six-month history walk
(dota.history) indexes results by date. The grader needs a year of per-game lines (kills,
deaths, assists, heroes, lanes) for every player on the board, so this walks each active
player's own match history on DLTV (``dltv.org/players/<slug>/matches?page=N``, newest first)
back to a cutoff, queues every series it lists, and drains that queue through the same series
page path as ``update`` (``dltv.parse_series`` + ``DotaStore.save_series`` +
``mark_success`` / ``mark_failure``).

Everything is resumable: a player's walk is checkpointed after every page (its series are queued
before its page cursor moves), a series is marked done once stored finished, and a run stops
cleanly at its time budget. ``--shard i/n`` splits players and queued series by a stable hash
so ``n`` runs (one browser and one database connection each) share the work.

After the queue is drained, the early-game refetch (``early_refetch``) fetches the series page
again for finished series of the last ``--days`` whose games were stored before the early-game
columns existed and have no archived page, and fills only ``games.radiant_gold_lead_10`` /
``radiant_kills_10`` / ``dire_kills_10``. Then OpenDota, in its reserved time.

Active players: a known DLTV slug, and either a series stored in the last ``--active-days``
or the only player whose nickname matches a name on the current PrizePicks Dota board (the
grader's NFKC + casefold normalisation). Slugs are never guessed.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time as dtime, timedelta, timezone
from typing import Callable

from . import dltv
from . import early as early_refill
from .collector import _enrich_step, _scrape_with_retries
from .hltv_bridge import BlockedError, PageNotFound
from .models import Heroes, PlayerMatch, PlayerMatchesPage
from .store import BACKFILL_MAX_ATTEMPTS

log = logging.getLogger("dota.backfill")

DAYS = 365                # how far back each player's history is walked (--days)
ACTIVE_DAYS = 60          # a player counts as active with a series stored this recently
REFRESH_AFTER_DAYS = 7    # a completed player is topped up from page 1 after this many days
TOPUP_OVERLAP = timedelta(days=2)  # a top-up stops at a known series older than this
MAX_MINUTES = 300.0
COOLDOWN = 90.0           # first wait after DLTV's bot check; doubles up to COOLDOWN_MAX
COOLDOWN_MAX = 600.0
PAGE_RETRIES = 2          # retries of a history page that failed for another reason than a block
SERIES_RETRIES = 2        # as update's --retries, per series page
RETRY_WAIT = 10.0
PAGE_SECONDS = 60.0       # no new page / series is started with less budget than this left
ENRICH_SECONDS_PER_REQUEST = 1.25  # OpenDota pacing (1.1 s) plus the request itself
ENRICH_SECONDS_PER_REQUEST_KEYED = 0.4  # with the API key (0.1 s pacing) plus the request
DAILY_KEYED = 20_000   # with the API key: backfill OpenDota requests per UTC day (opendota's monthly cap still holds)
ENRICH_MIN_SECONDS = 30.0  # enrichment is skipped with less time than this left in the budget
BOARD_KEY = "prizepicks_board_v1"          # dota/props.py writes the board snapshot here
OPENDOTA_DAY_KEY = "backfill_opendota_day"  # OpenDota requests made by backfill runs today
SUMMARY_KEY = "backfill_summary"            # the last run's summary (any shard)
RUN_KEY = "backfill_run_shard_{}"           # per shard: the last run's tag and outcome
EARLY_MAX_ATTEMPTS = 4    # an early-refetch series is given up after this many failed attempts


def norm_name(name) -> str:
    """The grader's nickname normalisation (grader/dota_history.norm_name): NFKC + casefold."""
    return unicodedata.normalize("NFKC", name or "").casefold().strip()


def parse_shard(text: str) -> tuple[int, int]:
    """"i/n" -> (i, n) with 0 <= i < n."""
    try:
        i, n = (int(x) for x in str(text).split("/", 1))
    except ValueError:
        raise ValueError(f"--shard must look like 0/2, not {text!r}") from None
    if n < 1 or not 0 <= i < n:
        raise ValueError(f"--shard {text!r}: need 0 <= i < n")
    return i, n


def shard_of(key: int, shards: int) -> int:
    """Stable across runs, machines and Python versions (unlike hash())."""
    if shards <= 1:
        return 0
    return int(hashlib.sha1(str(int(key)).encode()).hexdigest()[:12], 16) % shards


class Budget:
    """Seconds left until a monotonic deadline."""

    def __init__(self, seconds: float, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.started = clock()
        self.deadline = self.started + seconds

    def left(self) -> float:
        return self.deadline - self.clock()

    def elapsed(self) -> float:
        return self.clock() - self.started


class Session:
    """One browser at a time, opened lazily. DLTV's bot check closes it, waits (COOLDOWN, doubling
    up to COOLDOWN_MAX) and goes on with a fresh one while the budget allows; then BlockedError.
    The gate itself is never solved. Has the fetcher's ``get`` so the series path can use it."""

    def __init__(self, factory, budget: Budget, sleep: Callable[[float], None] = time.sleep):
        self.factory, self.budget, self.sleep = factory, budget, sleep
        self._cm = None
        self._fetcher = None
        self.cooldown = COOLDOWN
        self.blocks = 0
        self.waited = 0.0

    def get(self, url: str, wait_for: str | None = None) -> str:
        while True:
            if self._fetcher is None:
                cm = self.factory()
                self._fetcher = cm.__enter__()
                self._cm = cm
            try:
                html = self._fetcher.get(url, wait_for)
            except BlockedError as e:
                self.close()
                self.blocks += 1
                wait = self.cooldown
                if self.budget.left() < wait + PAGE_SECONDS:
                    raise BlockedError(f"{e} - no time left for another cool-down") from e
                log.warning("DLTV bot check on %s - closing the browser, a fresh one in %.0f s", url, wait)
                self.sleep(wait)
                self.waited += wait
                self.cooldown = min(wait * 2, COOLDOWN_MAX)
                continue
            self.cooldown = COOLDOWN
            return html

    def close(self) -> None:
        cm, self._cm, self._fetcher = self._cm, None, None
        if cm is not None:
            try:
                cm.__exit__(None, None, None)
            except Exception as e:  # a browser that died on its own
                log.debug("closing the browser: %s", e)


# --------------------------------------------------------------------------- database


def _rollback(store) -> None:
    rollback = getattr(getattr(store, "con", None), "rollback", None)
    if rollback:
        rollback()


def _rows(store, sql: str, params=None) -> list[tuple]:
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q(sql), params)
        return cur.fetchall() if cur.description else []


@dataclass
class ActivePlayer:
    player_id: int
    slug: str
    on_board: bool = False
    last_played: datetime | None = None


def board_names(store) -> set[str]:
    """Normalised player names on the stored PrizePicks Dota board; empty when there is none or
    it cannot be read (the board only adds players, it is never required)."""
    from .props import snapshot_rows

    try:
        raw = store.get_state(BOARD_KEY)
        if not raw:
            return set()
        saved = json.loads(raw)
        rows = snapshot_rows(saved["body"])
    except Exception as e:
        _rollback(store)
        log.warning("PrizePicks board snapshot not usable (%s) - active players from stored series only", e)
        return set()
    return {norm_name(r[2]) for r in rows if r[2]}


def active_players(store, active_days: int = ACTIVE_DAYS, now: datetime | None = None,
                   board: set[str] | None = None) -> list[ActivePlayer]:
    """Players with a slug who played a series that started or ended within ``active_days``, plus
    the board's players (one normalised-nickname match each). Board players first, then the most
    recently active."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=active_days)
    found: dict[int, ActivePlayer] = {}
    for pid, slug, last in _rows(store, """
        WITH played AS (
            SELECT player_id, series_id FROM {s}.game_players WHERE player_id IS NOT NULL
            UNION
            SELECT player_id, series_id FROM {s}.series_players WHERE player_id IS NOT NULL)
        SELECT p.player_id, p.slug, max(GREATEST(s.started_at, s.ended_at))
        FROM played x
        JOIN {s}.series s USING (series_id)
        JOIN {s}.players p ON p.player_id = x.player_id
        WHERE (s.ended_at >= %(since)s OR s.started_at >= %(since)s)
          AND p.slug IS NOT NULL AND p.slug <> ''
        GROUP BY p.player_id, p.slug
    """, {"since": since}):
        found[pid] = ActivePlayer(pid, slug, False, last)
    names = board_names(store) if board is None else board
    if names:
        by_name: dict[str, list[tuple[int, str | None]]] = {}
        for pid, nickname, slug in _rows(store, "SELECT player_id, nickname, slug FROM {s}.players "
                                                "WHERE nickname IS NOT NULL"):
            by_name.setdefault(norm_name(nickname), []).append((pid, slug))
        matched = 0
        for name in names:
            hits = by_name.get(name) or []
            if len(hits) != 1 or not hits[0][1]:
                continue  # unknown, ambiguous or without a slug: never guessed
            pid, slug = hits[0]
            matched += 1
            if pid in found:
                found[pid].on_board = True
            else:
                found[pid] = ActivePlayer(pid, slug, True, None)
        log.info("PrizePicks board: %d names, %d matched to one DLTV player with a slug", len(names), matched)
    far = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(found.values(), key=lambda p: (not p.on_board, -(p.last_played or far).timestamp(),
                                                 p.player_id))


def _player_states(store) -> dict[int, dict]:
    cols = ("player_id", "slug", "cutoff", "next_page", "pages", "complete", "series_found",
            "last_error", "updated_at")
    return {r[0]: dict(zip(cols, r)) for r in _rows(
        store, f"SELECT {', '.join(cols)} FROM {{s}}.player_backfill")}


def _enqueue(cur, store, rows: list[PlayerMatch], player_id: int) -> int:
    new = 0
    for r in rows:
        cur.execute(store._q("""
            INSERT INTO {s}.backfill_queue (series_id, url, started_at, found_via)
            VALUES (%s, %s, %s, %s) ON CONFLICT (series_id) DO NOTHING RETURNING 1
        """), (r.series_id, r.url, r.started_at, player_id))
        new += len(cur.fetchall())
    return new


def _known(store, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    return {r[0] for r in _rows(store, """
        SELECT series_id FROM {s}.backfill_queue WHERE series_id = ANY(%(ids)s)
        UNION SELECT series_id FROM {s}.series WHERE series_id = ANY(%(ids)s)
    """, {"ids": ids})}


class RestoreRunning(Exception):
    """dota-restore holds its lock: the schema is being replaced, so the run stops cleanly."""


def restore_running(store) -> bool:
    """True while dota-restore replaces the schema. The restore takes
    ``pg_advisory_xact_lock(hashtext('<schema>.restore'))`` for its whole transaction; a shared
    try-lock here fails exactly then (and is released again at once, with this tiny transaction)."""
    try:
        (free,), = _rows(store, "SELECT pg_try_advisory_xact_lock_shared(hashtext(%s))",
                         (f"{store.schema}.restore",))
    except Exception as e:  # a fake store in tests, or a dropped connection: the work itself fails
        _rollback(store)
        log.debug("restore lock check: %s", e)
        return False
    return not free


def _check_restore(store) -> None:
    if restore_running(store):
        raise RestoreRunning("dota-restore is replacing the schema - stopping, the next run goes on")


def _set_player_error(store, player_id: int, slug: str, error: str) -> None:
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            INSERT INTO {s}.player_backfill AS b (player_id, slug, last_error) VALUES (%s, %s, %s)
            ON CONFLICT (player_id) DO UPDATE SET last_error = EXCLUDED.last_error, updated_at = b.updated_at
        """), (player_id, slug, error[:2000]))


# --------------------------------------------------------------------------- walking


@dataclass
class Stats:
    players: int = 0                 # active players in this shard
    walked: int = 0                  # players whose history was read this run
    completed: int = 0               # ... and reached the cutoff (or the last page)
    player_errors: int = 0
    pages: int = 0
    queued: int = 0                  # series newly queued
    scraped: int = 0                 # series stored finished
    unfinished: int = 0              # series pages that were not finished yet
    failed: int = 0
    skipped: int = 0                 # queued series already stored (marked done without a fetch)
    oldest_seen: datetime | None = None
    stopped: str | None = None       # "time" | "series cap" | "blocked" | "restore"
    blocked: str | None = None
    failures: dict = field(default_factory=dict)
    tried: set = field(default_factory=set)  # series fetched this run: at most once per run


def _get_page(session: Session, url: str, sleep, budget: Budget):
    """Fetch + parse one history page; other errors than a block are retried PAGE_RETRIES times."""
    for attempt in range(PAGE_RETRIES + 1):
        try:
            return dltv.parse_player_matches(session.get(url))
        except (BlockedError, PageNotFound):  # a 404 does not come back on a retry
            raise
        except Exception as e:
            if attempt >= PAGE_RETRIES or budget.left() < PAGE_SECONDS + RETRY_WAIT * (attempt + 1):
                raise
            log.warning("%s: %s - retrying (%d/%d)", url, e, attempt + 1, PAGE_RETRIES)
            sleep(RETRY_WAIT * (attempt + 1))


def walk_player(store, session: Session, player, cutoff: date, now: datetime, stats: Stats,
                budget: Budget, *, state: dict | None = None,
                refresh_after: timedelta = timedelta(days=REFRESH_AFTER_DAYS),
                sleep: Callable[[float], None] = time.sleep) -> str:
    """Walk one player's history from its checkpoint. Returns "fresh" (complete and recent: no
    request), "complete", "partial" (out of budget) or "error" (kept in last_error)."""
    pid, slug = player.player_id, player.slug
    cutoff_at = datetime.combine(cutoff, dtime(), tzinfo=timezone.utc)
    topup = False
    if state is None:
        with store.con, store.con.cursor() as cur:
            cur.execute(store._q("""
                INSERT INTO {s}.player_backfill (player_id, slug, cutoff) VALUES (%s, %s, %s)
                ON CONFLICT (player_id) DO NOTHING
            """), (pid, slug, cutoff))
        page = 1
    elif state["complete"] and state["cutoff"] is not None and cutoff < state["cutoff"]:
        page = state["next_page"]  # a longer --days than before: go on from where it stopped
    elif state["complete"]:
        if now - state["updated_at"] < refresh_after:
            return "fresh"
        topup, page = True, 1
    else:
        page = state["next_page"] or 1
    stats.walked += 1
    while True:
        if budget.left() < PAGE_SECONDS:
            return "partial"
        _check_restore(store)
        try:
            url = dltv.player_matches_url(slug, page)
            got = _get_page(session, url, sleep, budget)
        except BlockedError:
            raise
        except Exception as e:
            stats.player_errors += 1
            message = f"page {page}: {type(e).__name__}: {e}"
            log.error("player %s (%s) %s", pid, slug, message)
            _rollback(store)
            _set_player_error(store, pid, slug, message)
            return "error"
        stats.pages += 1
        if got.page != page:
            if page > 1 and got.last_page is not None and page > got.last_page:
                got = PlayerMatchesPage(got.slug, page, (), None, got.last_page)  # past the end
            else:
                stats.player_errors += 1
                _set_player_error(store, pid, slug, f"asked for page {page}, DLTV served page {got.page}")
                return "error"
        past = [r for r in got.rows if r.started_at is not None and r.started_at <= now]
        keep = [r for r in past if r.started_at >= cutoff_at]
        done = len(keep) < len(past) or not got.has_next
        if topup:
            known = _known(store, [r.series_id for r in keep])
            for i, r in enumerate(keep):
                if r.series_id in known and r.started_at < now - TOPUP_OVERLAP:
                    keep, done = keep[:i], True
                    break
        if keep:
            oldest = min(r.started_at for r in keep)
            if stats.oldest_seen is None or oldest < stats.oldest_seen:
                stats.oldest_seen = oldest
        with store.con, store.con.cursor() as cur:
            new = _enqueue(cur, store, keep, pid)  # queued first, then the cursor moves
            if topup:
                cur.execute(store._q("""
                    UPDATE {s}.player_backfill SET slug = %s, pages = pages + 1,
                        series_found = series_found + %s, last_error = NULL,
                        updated_at = CASE WHEN %s THEN %s ELSE updated_at END
                    WHERE player_id = %s
                """), (slug, new, done, now, pid))
            else:
                cur.execute(store._q("""
                    UPDATE {s}.player_backfill SET slug = %s, cutoff = %s, next_page = %s,
                        pages = pages + 1, complete = %s, series_found = series_found + %s,
                        last_error = NULL, updated_at = %s
                    WHERE player_id = %s
                """), (slug, cutoff, page if done or not got.next_page else got.next_page, done, new, now, pid))
        stats.queued += new
        log.info("player %s page %d%s: %d rows, %d in range, %d newly queued%s", slug, page,
                 f"/{got.last_page}" if got.last_page else "", len(got.rows), len(keep), new,
                 " - done" if done else "")
        if done:
            stats.completed += 1
            return "complete"
        page = got.next_page


# --------------------------------------------------------------------------- draining


def mark_stored_done(store) -> int:
    """Queued series already stored finished with a game (by the scan or an earlier run): done."""
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            UPDATE {s}.backfill_queue q SET done_at = now(), last_error = NULL
            WHERE q.done_at IS NULL AND EXISTS (
                SELECT 1 FROM {s}.series s WHERE s.series_id = q.series_id AND s.status = 'finished'
                  AND EXISTS (SELECT 1 FROM {s}.games g WHERE g.series_id = s.series_id))
        """))
        return cur.rowcount


def _stored_finished(store, series_id: int) -> bool:
    """Already stored finished with a game: fetching it again would only repeat the same rows."""
    return bool(_rows(store, """
        SELECT 1 FROM {s}.series s WHERE s.series_id = %s AND s.status = 'finished'
          AND EXISTS (SELECT 1 FROM {s}.games g WHERE g.series_id = s.series_id)
    """, (series_id,)))


def pending_series(store, shard: tuple[int, int] = (0, 1), max_attempts: int = BACKFILL_MAX_ATTEMPTS
                   ) -> list[tuple[int, str]]:
    """Queued series not done and not given up, newest first, of this shard."""
    i, n = shard
    rows = _rows(store, """
        SELECT series_id, url FROM {s}.backfill_queue
        WHERE done_at IS NULL AND attempts < %s
        ORDER BY started_at DESC NULLS LAST, series_id DESC
    """, (max_attempts,))
    return [(sid, url) for sid, url in rows if shard_of(sid, n) == i]


def _queue_failure(store, series_id: int, message: str) -> None:
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            UPDATE {s}.backfill_queue SET attempts = attempts + 1, last_error = %s WHERE series_id = %s
        """), (message[:2000], series_id))


def drain(store, session: Session, stats: Stats, budget: Budget, *, shard=(0, 1),
          max_series: int | None = None, heroes: Heroes | None = None,
          sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Scrape this shard's pending series. Returns why it stopped early ("time", "series cap"),
    or None when the queue is drained."""
    heroes = heroes if heroes is not None else Heroes()
    lock = threading.Lock()
    stats.skipped += mark_stored_done(store)
    for sid, url in pending_series(store, shard):
        if sid in stats.tried:
            continue
        if max_series is not None and stats.scraped + stats.unfinished + stats.failed >= max_series:
            return "series cap"
        if budget.left() < PAGE_SECONDS:
            return "time"
        _check_restore(store)
        stats.tried.add(sid)
        if _stored_finished(store, sid):  # the scan (or the other shard) stored it since the run began
            with store.con, store.con.cursor() as cur:
                cur.execute(store._q("""
                    UPDATE {s}.backfill_queue SET done_at = now(), last_error = NULL WHERE series_id = %s
                """), (sid,))
            stats.skipped += 1
            continue
        try:
            series, _html = _scrape_with_retries(session, url, heroes, lock, SERIES_RETRIES,
                                                 RETRY_WAIT, sleep)
            store.save_series(series, None)  # no page archive: a year of pages would bloat the db
            store.mark_success(sid)
        except BlockedError:
            raise
        except Exception as e:
            _rollback(store)
            message = f"{type(e).__name__}: {e}"
            log.error("series %s (%s) failed: %s", sid, url, message)
            stats.failed += 1
            stats.failures[sid] = message
            store.mark_failure(sid, message)
            _queue_failure(store, sid, message)
            continue
        if series.finished:
            with store.con, store.con.cursor() as cur:
                cur.execute(store._q("""
                    UPDATE {s}.backfill_queue SET done_at = now(), last_error = NULL WHERE series_id = %s
                """), (sid,))
                # this page was just parsed with the early-game charts: a game still without the
                # numbers has none on DLTV, so the early refetch never asks for the page again
                _early_no_data(cur, store, [sid])
            stats.scraped += 1
        else:  # live or still upcoming: the scan follows it; tried again by a later run
            stats.unfinished += 1
            _queue_failure(store, sid, f"series was {series.status}, not finished yet")
        log.info("series %s: %s %s-%s %s [%s, %d games, started %s]", sid, series.team1.name,
                 series.score1, series.score2, series.team2.name, series.status, len(series.games),
                 f"{series.started_at:%Y-%m-%d}" if series.started_at else "?")
    return None


# --------------------------------------------------------------------------- early-game refetch

_EARLY_MISSING = "g.radiant_gold_lead_10 IS NULL AND g.radiant_kills_10 IS NULL AND g.dire_kills_10 IS NULL"


@dataclass
class EarlyStats:
    queued: int = 0          # series newly queued for a refetch this run
    refilled: int = 0        # games filled from archived pages (raw_pages, no network)
    fetched: int = 0         # series pages fetched
    done: int = 0            # series marked done this run (any result)
    filled: int = 0          # games filled from fetched pages
    no_data: int = 0         # done: the page has no 10-minute numbers for any missing game
    no_matching: int = 0     # done: none of the stored games' map ids is on the page
    already: int = 0         # done without a fetch: the games got their numbers meanwhile
    failed: int = 0          # attempts that failed this run
    given_up: int = 0        # ... and reached EARLY_MAX_ATTEMPTS
    stopped: str | None = None  # "time" | "early cap"


def _early_candidates(store, days: int, now: datetime, shard: tuple[int, int]) -> list[tuple[int, bool]]:
    """(series_id, has an archived page) of this shard's finished series that started within
    ``days`` of ``now`` and have a stored game with all three early-game columns NULL."""
    i, n = shard
    rows = _rows(store, f"""
        SELECT s.series_id, EXISTS (SELECT 1 FROM {{s}}.raw_pages r WHERE r.series_id = s.series_id)
        FROM {{s}}.series s
        WHERE s.status = 'finished' AND s.started_at >= %(since)s AND s.started_at <= %(now)s
          AND EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = s.series_id AND {_EARLY_MISSING})
    """, {"since": now - timedelta(days=days), "now": now})
    return [(sid, page) for sid, page in rows if shard_of(sid, n) == i]


def _early_no_data(cur, store, series_ids: list[int]) -> int:
    """Mark these series done 'no data' in early_refetch when they still have a game with all three
    early-game columns NULL although their current page was parsed with the early-game charts (the
    drain just stored it, or early-refill parsed the archived page the series row was stored from).
    A row already done is kept. Returns how many series were marked."""
    if not series_ids:
        return 0
    cur.execute(store._q(f"""
        INSERT INTO {{s}}.early_refetch (series_id, attempts, last_attempt_at, done_at, result)
        SELECT s.series_id, 0, now(), now(), 'no data' FROM {{s}}.series s
        WHERE s.series_id = ANY(%s)
          AND EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = s.series_id AND {_EARLY_MISSING})
        ON CONFLICT (series_id) DO UPDATE SET done_at = EXCLUDED.done_at, result = EXCLUDED.result,
            last_error = NULL, last_attempt_at = EXCLUDED.last_attempt_at
        WHERE {{s}}.early_refetch.done_at IS NULL
        RETURNING 1"""), (list(series_ids),))
    return len(cur.fetchall())


def enqueue_early(store, days: int, now: datetime, shard: tuple[int, int], early: EarlyStats) -> None:
    """Archived pages first (dota.early.refill for this shard's series, no network); a series whose
    archived page is the one its row was stored from (same save) and was parsed with the charts but
    gave nothing is done 'no data' (never fetched again, also after the page is pruned). Then every
    candidate still without an archived page goes into early_refetch (kept when already there)."""
    with_page = [sid for sid, page in _early_candidates(store, days, now, shard) if page]
    if with_page:
        got = early_refill.refill(store, series_ids=with_page)
        early.refilled += got["games"]
        parsed = [r[0] for r in _rows(store, """
            SELECT s.series_id FROM {s}.series s
            JOIN LATERAL (SELECT r.fetched_at, r.early_checked_at FROM {s}.raw_pages r
                          WHERE r.series_id = s.series_id ORDER BY r.fetched_at DESC LIMIT 1) r ON true
            WHERE s.series_id = ANY(%s) AND r.fetched_at >= s.scraped_at
              AND r.early_checked_at >= r.fetched_at""", (with_page,))]
        with store.con, store.con.cursor() as cur:
            marked = _early_no_data(cur, store, parsed)
        early.done += marked
        early.no_data += marked
    rest = [sid for sid, page in _early_candidates(store, days, now, shard) if not page]
    with store.con, store.con.cursor() as cur:
        for sid in rest:
            cur.execute(store._q("""
                INSERT INTO {s}.early_refetch (series_id) VALUES (%s)
                ON CONFLICT (series_id) DO NOTHING RETURNING 1"""), (sid,))
            early.queued += len(cur.fetchall())


def pending_early(store, shard: tuple[int, int] = (0, 1)) -> list[tuple[int, str | None, str | None]]:
    """(series_id, url, status) of this shard's early refetches not done and not given up, newest first."""
    i, n = shard
    rows = _rows(store, """
        SELECT e.series_id, s.url, s.status FROM {s}.early_refetch e
        LEFT JOIN {s}.series s USING (series_id)
        WHERE e.done_at IS NULL AND e.attempts < %s
        ORDER BY s.started_at DESC NULLS LAST, e.series_id DESC
    """, (EARLY_MAX_ATTEMPTS,))
    return [r for r in rows if shard_of(r[0], n) == i]


def _early_missing_games(store, series_id: int) -> set[int]:
    return {r[0] for r in _rows(store, f"""
        SELECT g.map_id FROM {{s}}.games g WHERE g.series_id = %s AND {_EARLY_MISSING}""", (series_id,))}


def _early_done(cur, store, series_id: int, result: str, attempted: bool) -> None:
    cur.execute(store._q("""
        UPDATE {s}.early_refetch SET done_at = now(), result = %s, last_error = NULL,
            last_attempt_at = CASE WHEN %s THEN now() ELSE last_attempt_at END
        WHERE series_id = %s"""), (result, attempted, series_id))


def _early_failure(store, series_id: int, message: str, early: EarlyStats) -> None:
    early.failed += 1
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            UPDATE {s}.early_refetch SET attempts = attempts + 1, last_attempt_at = now(), last_error = %s
            WHERE series_id = %s RETURNING attempts"""), (message[:2000], series_id))
        row = cur.fetchone()
    if row and row[0] >= EARLY_MAX_ATTEMPTS:
        early.given_up += 1


def refetch_early(store, session: Session, budget: Budget, early: EarlyStats, *, shard=(0, 1),
                  max_pages: int | None = None, heroes: Heroes | None = None,
                  sleep: Callable[[float], None] = time.sleep) -> str | None:
    """Fetch this shard's queued early refetches through ``session`` and fill the three early-game
    columns of games already stored where all three are NULL. Nothing else is written: no
    save_series, no series / players / game_players / draft / odds rows. Returns why it stopped
    early ("time", "early cap"), or None when nothing is left."""
    heroes = heroes if heroes is not None else Heroes()
    lock = threading.Lock()
    requests = 0  # page requests this call, each counted once (the --max-early cap)
    for sid, url, status in pending_early(store, shard):
        if url is None:  # the series row is gone (a restore): nothing to fill
            with store.con, store.con.cursor() as cur:
                _early_done(cur, store, sid, "no matching games", False)
            early.done += 1
            early.no_matching += 1
            continue
        if status != "finished":  # never queued so, but a later scrape may have changed it
            continue
        missing = _early_missing_games(store, sid)
        if not missing:  # filled meanwhile (the scan, early-refill): no request
            with store.con, store.con.cursor() as cur:
                _early_done(cur, store, sid, "already filled", False)
            early.done += 1
            early.already += 1
            continue
        if max_pages is not None and requests >= max_pages:
            return "early cap"
        if budget.left() < PAGE_SECONDS:
            return "time"
        _check_restore(store)
        requests += 1
        try:
            series, _html = _scrape_with_retries(session, url, heroes, lock, SERIES_RETRIES,
                                                 RETRY_WAIT, sleep)
        except BlockedError:
            raise
        except Exception as e:
            _rollback(store)
            message = f"{type(e).__name__}: {e}"
            log.error("early refetch of series %s (%s) failed: %s", sid, url, message)
            _early_failure(store, sid, message, early)
            continue
        early.fetched += 1
        if not series.finished:
            _early_failure(store, sid, f"series page shows {series.status}, not finished", early)
            continue
        on_page = {g.map_id: g for g in series.games}
        matching = [m for m in sorted(missing) if m in on_page]
        filled = 0
        with store.con, store.con.cursor() as cur:
            for m in matching:
                g = on_page[m]
                if g.radiant_gold_lead_10 is None and g.radiant_kills_10 is None and g.dire_kills_10 is None:
                    continue
                cur.execute(store._q("""
                    UPDATE {s}.games SET radiant_gold_lead_10 = %s, radiant_kills_10 = %s, dire_kills_10 = %s
                    WHERE series_id = %s AND map_id = %s AND radiant_gold_lead_10 IS NULL
                      AND radiant_kills_10 IS NULL AND dire_kills_10 IS NULL"""),
                    (g.radiant_gold_lead_10, g.radiant_kills_10, g.dire_kills_10, sid, m))
                filled += cur.rowcount
            result = (f"filled {filled}" if filled else "no data" if matching else "no matching games")
            _early_done(cur, store, sid, result, True)
        early.done += 1
        early.filled += filled
        early.no_data += result == "no data"
        early.no_matching += result == "no matching games"
        log.info("early refetch series %s: %s (%d games without numbers, %d on the page)", sid, result,
                 len(missing), len(matching))
    return None


# --------------------------------------------------------------------------- the command


def _opendota_allowance(store, daily: int, today: date) -> tuple[int, dict]:
    """Requests backfill runs may still make today (``daily`` per UTC day for all of them)."""
    try:
        used = json.loads(store.get_state(OPENDOTA_DAY_KEY) or "{}")
    except ValueError:
        used = {}
    if used.get("day") != today.isoformat():
        used = {"day": today.isoformat(), "requests": 0}
    return max(0, daily - int(used.get("requests") or 0)), used


def backfill_players(store, fetcher_factory, *, days: int = DAYS, active_days: int = ACTIVE_DAYS,
                     shard: tuple[int, int] = (0, 1), max_minutes: float = MAX_MINUTES,
                     max_players: int | None = None, max_series: int | None = None, enrich: int = 0,
                     refresh_after_days: float = REFRESH_AFTER_DAYS, now: datetime | None = None,
                     sleep: Callable[[float], None] = time.sleep,
                     clock: Callable[[], float] = time.monotonic, opendota_client=None,
                     run_tag: str | None = None, max_early: int | None = None) -> dict:
    """One backfill run of shard ``shard``; see the module docstring. ``enrich`` is a per-UTC-day
    cap of OpenDota requests for all backfill runs together (0 = no enrichment). ``max_early``
    caps the early-game refetch's page requests (0 = off, None = as many as the budget allows)."""
    now = now or datetime.now(timezone.utc)
    from . import opendota
    if enrich > 0 and opendota_client is None and opendota.key_configured():
        enrich = max(enrich, DAILY_KEYED)  # paid requests: the monthly ceiling in opendota.enrich bounds the cost
    total = Budget(max_minutes * 60, clock)
    allowance, used = _opendota_allowance(store, enrich, now.date()) if enrich > 0 else (0, {})
    per_request = (ENRICH_SECONDS_PER_REQUEST_KEYED if opendota.key_configured() and opendota_client is None
                   else ENRICH_SECONDS_PER_REQUEST)
    reserve = min(allowance * per_request + 30, max_minutes * 60 * 0.3) if allowance else 0
    work = Budget(max_minutes * 60 - reserve, clock)
    cutoff = (now - timedelta(days=days)).date()
    stats = Stats()
    early = EarlyStats()
    summary: dict = {"shard": f"{shard[0]}/{shard[1]}", "cutoff": cutoff.isoformat(), "tag": run_tag}
    session = Session(fetcher_factory, work, sleep)
    ok = False
    try:
        players = [p for p in active_players(store, active_days, now) if shard_of(p.player_id, shard[1]) == shard[0]]
        stats.players = len(players)
        states = _player_states(store)
        log.info("backfill shard %d/%d: %d active players, cutoff %s, budget %.0f min (%.0f for OpenDota)",
                 shard[0], shard[1], len(players), cutoff, max_minutes, reserve / 60)
        heroes = Heroes()
        refresh = timedelta(days=refresh_after_days)
        try:
            for player in players:
                if max_players is not None and stats.walked >= max_players:
                    break
                if work.left() < PAGE_SECONDS:
                    stats.stopped = "time"
                    break
                result = walk_player(store, session, player, cutoff, now, stats, work,
                                     state=states.get(player.player_id), refresh_after=refresh, sleep=sleep)
                if result == "partial":
                    stats.stopped = "time"
                    break
                if result != "fresh" and stats.stopped != "series cap":
                    why = drain(store, session, stats, work, shard=shard, max_series=max_series,
                                heroes=heroes, sleep=sleep)
                    if why == "time":
                        stats.stopped = "time"
                        break
                    stats.stopped = why
            if stats.stopped is None or stats.stopped == "series cap":
                why = drain(store, session, stats, work, shard=shard, max_series=max_series,
                            heroes=heroes, sleep=sleep)
                stats.stopped = why or stats.stopped
            # the shard's queue is drained (every pending series was tried this run): early-game
            # refetch in what is left of the DLTV budget; the OpenDota reserve stays untouched
            if stats.stopped is None and max_early != 0:
                _check_restore(store)
                enqueue_early(store, days, now, shard, early)
                early.stopped = refetch_early(store, session, work, early, shard=shard,
                                              max_pages=max_early, heroes=heroes, sleep=sleep)
                if early.stopped == "time":
                    stats.stopped = "time"
        except BlockedError as e:
            stats.stopped, stats.blocked = "blocked", str(e)
            log.error("backfill stopped by DLTV's bot check: %s", e)
        except RestoreRunning as e:
            stats.stopped = "restore"
            log.warning("%s", e)
        finally:
            session.close()
        if allowance and stats.stopped == "restore":
            summary["opendota"] = {"skipped": "restore running"}
        elif allowance and total.left() - 15 < ENRICH_MIN_SECONDS:
            summary["opendota"] = {"skipped": "no time left"}
            log.warning("no time left for OpenDota enrichment (%.0f s) - next run", total.left())
        elif allowance:
            od = _enrich_step(store, allowance, total.left() - 15, opendota_client)
            summary["opendota"] = od
            try:
                used["requests"] = int(used.get("requests") or 0) + int(od.get("requests") or 0)
                store.set_state(OPENDOTA_DAY_KEY, json.dumps(used))
            except Exception as e:
                _rollback(store)
                log.warning("could not record today's OpenDota requests: %s", e)
        progress = (stats.pages + stats.scraped + stats.skipped + stats.unfinished
                    + early.fetched + early.refilled + early.already)
        # Every walked player failing (or most of them) means the history pages no longer parse
        # (markup change, an error page): a failed run, so the alert opens even with nothing queued.
        history_broken = stats.walked > 0 and (
            (stats.pages == 0 and stats.player_errors >= stats.walked)
            or (stats.walked >= 5 and stats.player_errors * 2 > stats.walked))
        if history_broken:
            summary["failure"] = f"{stats.player_errors} of {stats.walked} players' history pages failed"
            log.error("backfill failed: %s", summary["failure"])
        ok = not ((stats.blocked and progress == 0) or history_broken)
    finally:
        summary.update({k: v for k, v in vars(stats).items() if k not in ("failures", "tried")})
        summary["early"] = asdict(early)
        summary.update(failed_series=len(stats.failures), seconds=round(total.elapsed()),
                       blocked_cooldown_seconds=round(session.waited), ok=ok,
                       at=datetime.now(timezone.utc).isoformat())
        try:
            text = json.dumps(summary, default=str)
            store.set_state(SUMMARY_KEY, text)
            store.set_state(RUN_KEY.format(shard[0]), text)
        except Exception as e:
            _rollback(store)
            log.warning("could not record the backfill run: %s", e)
    return summary


def summary_line(s: dict) -> str:
    od = s.get("opendota") or {}
    return (f"shard {s['shard']}: {s['walked']} of {s['players']} players walked ({s['completed']} reached "
            f"the cutoff {s['cutoff']}), {s['pages']} history pages, {s['queued']} series queued, "
            f"{s['scraped']} scraped, {s['skipped']} already stored, {s['unfinished']} not finished, "
            f"{s['failed']} failed, {s['player_errors']} player errors, {s['seconds'] / 60:.1f} min"
            + (f", oldest series reached {s['oldest_seen']:%Y-%m-%d}" if isinstance(s.get("oldest_seen"), datetime)
               else f", oldest series reached {str(s['oldest_seen'])[:10]}" if s.get("oldest_seen") else "")
            + _early_line(s.get("early"))
            + (f", OpenDota {od['fetched']} games / {od['requests']} requests" if "fetched" in od else "")
            + (f", stopped: {s['stopped']}" if s.get("stopped") else ""))


def _early_line(e: dict | None) -> str:
    if not e or not any(e.get(k) for k in ("queued", "refilled", "fetched", "done", "failed")):
        return ""
    return (f", early game: {e['queued']} series queued, {e['refilled']} games from archived pages, "
            f"{e['fetched']} pages fetched, {e['filled']} games filled, {e['done']} done "
            f"({e['no_data']} no data, {e['no_matching']} no matching games, {e['already']} already filled), "
            f"{e['failed']} failed, {e['given_up']} given up")


# --------------------------------------------------------------------------- status


def status(store, active_days: int = ACTIVE_DAYS, now: datetime | None = None) -> dict:
    """Players active / tracked / complete, queue pending / done / given up, oldest stored series,
    and the early-game refetch (``early``: queued / pending / done / games filled / no data / given up)."""
    now = now or datetime.now(timezone.utc)
    active = active_players(store, active_days, now)
    (tracked, complete, errors, pages, found), = _rows(store, """
        SELECT count(*), count(*) FILTER (WHERE complete), count(*) FILTER (WHERE last_error IS NOT NULL),
               COALESCE(sum(pages), 0), COALESCE(sum(series_found), 0) FROM {s}.player_backfill""")
    active_ids = [p.player_id for p in active]
    (active_complete,), = _rows(store, """
        SELECT count(*) FROM {s}.player_backfill WHERE complete AND player_id = ANY(%s)""", (active_ids,))
    (queued, pending, done, given_up, last_done, oldest_pending), = _rows(store, """
        SELECT count(*), count(*) FILTER (WHERE done_at IS NULL AND attempts < %(m)s),
               count(*) FILTER (WHERE done_at IS NOT NULL),
               count(*) FILTER (WHERE done_at IS NULL AND attempts >= %(m)s),
               max(done_at), min(added_at) FILTER (WHERE done_at IS NULL AND attempts < %(m)s)
        FROM {s}.backfill_queue""", {"m": BACKFILL_MAX_ATTEMPTS})
    (e_queued, e_pending, e_done, e_filled, e_no_data, e_no_match, e_already, e_given_up), = _rows(store, """
        SELECT count(*), count(*) FILTER (WHERE done_at IS NULL AND attempts < %(m)s),
               count(*) FILTER (WHERE done_at IS NOT NULL),
               COALESCE(sum(substring(result FROM '^filled ([0-9]+)$')::int), 0),
               count(*) FILTER (WHERE result = 'no data'),
               count(*) FILTER (WHERE result = 'no matching games'),
               count(*) FILTER (WHERE result = 'already filled'),
               count(*) FILTER (WHERE done_at IS NULL AND attempts >= %(m)s)
        FROM {s}.early_refetch""", {"m": EARLY_MAX_ATTEMPTS})
    (oldest_series, oldest_finished, stored), = _rows(store, """
        SELECT min(started_at), min(started_at) FILTER (WHERE status = 'finished'), count(*)
        FROM {s}.series""")
    return {"active": len(active), "on_board": sum(p.on_board for p in active), "tracked": tracked,
            "active_complete": active_complete, "complete": complete, "player_errors": errors,
            "pages": pages, "series_found": found, "queued": queued, "pending": pending, "done": done,
            "given_up": given_up, "last_done_at": last_done, "oldest_pending_added_at": oldest_pending,
            "stored_series": stored, "oldest_series": oldest_series,
            "oldest_finished_series": oldest_finished,
            "early": {"queued": e_queued, "pending": e_pending, "done": e_done, "filled_games": e_filled,
                      "no_data": e_no_data, "no_matching": e_no_match, "already": e_already,
                      "given_up": e_given_up}}


def status_text(st: dict) -> str:
    def day(t):
        return f"{t:%Y-%m-%d}" if t else "-"

    return "\n".join([
        f"players: {st['active']} active ({st['on_board']} on the PrizePicks board), "
        f"{st['active_complete']} of them complete; {st['tracked']} tracked, {st['complete']} complete, "
        f"{st['player_errors']} with an error; {st['pages']} history pages read",
        f"queue: {st['queued']} series ({st['pending']} pending, {st['done']} done, {st['given_up']} given up "
        f"after {BACKFILL_MAX_ATTEMPTS} attempts); last done {day(st['last_done_at'])}",
        f"stored: {st['stored_series']} series, oldest started {day(st['oldest_series'])} "
        f"(finished: {day(st['oldest_finished_series'])})",
    ] + ([
        f"early-game refetch: {e['queued']} series ({e['pending']} pending, {e['done']} done, "
        f"{e['given_up']} given up after {EARLY_MAX_ATTEMPTS} attempts); {e['filled_games']} games filled, "
        f"{e['no_data']} without data on DLTV, {e['no_matching']} with no matching games, "
        f"{e['already']} filled meanwhile"] if (e := st.get("early")) else []))


def run_results(store, tag: str, shards: int) -> list[bool | None]:
    """Per shard: True/False when its last recorded run carries ``tag``, else None (no record)."""
    out: list[bool | None] = []
    for i in range(shards):
        try:
            saved = json.loads(store.get_state(RUN_KEY.format(i)) or "{}")
        except ValueError:
            saved = {}
        out.append(bool(saved.get("ok")) if saved.get("tag") == tag else None)
    return out
