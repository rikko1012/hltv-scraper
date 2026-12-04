"""Health report for the Dota collector (``dota-collector check``).

Every check reads the ``dota`` schema only and returns one row:
``{"severity": "error" | "warning", "check", "count", "ok", "description"}``.
An error means the collector is not doing its job (no recent successful cycle, broken rows,
series it just gave up on); a warning is worth a look but not an alert on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .history import ERROR_SINCE_KEY as HISTORY_ERROR_SINCE_KEY
from .opendota import OK_STATE_KEY as OPENDOTA_OK_STATE_KEY
from .store import BACKFILL_MAX_ATTEMPTS, LISTING_STATE_KEY, MISSING_STATS_RECHECK, UPDATE_OK_STATE_KEY, ZERO_GAME_RECHECK

HISTORY_STALL = timedelta(hours=24)
OPENDOTA_STALL = timedelta(hours=24)
BACKFILL_STALL = timedelta(hours=48)

ERROR = "error"
WARNING = "warning"

# (severity, check, description, SQL returning one number; 0 = healthy). Parameters:
# now, max_attempts. "{s}" is the schema.
SQL_CHECKS = [
    # An error only for a day after a series is given up (attempts reached --max-attempts in the
    # last 24 h), so one dead page alerts once and the alert closes by itself; the daily retries
    # (store.GIVEN_UP_RETRY) push attempts past the limit and stay a warning (given_up_series).
    (ERROR, "failed_series",
     "finished series that reached --max-attempts failures in the last 24 h (retried once a day after that)",
     """SELECT count(*) FROM {s}.listed_matches l
        JOIN {s}.scrape_status st USING (series_id)
        LEFT JOIN {s}.series s USING (series_id)
        WHERE l.status = 'finished' AND st.attempts = %(max_attempts)s
          AND st.last_attempt_at > %(now)s - interval '24 hours'
          AND (s.series_id IS NULL OR s.status <> 'finished')"""),
    (WARNING, "given_up_series",
     "finished series that failed --max-attempts times or more and are still not stored",
     """SELECT count(*) FROM {s}.listed_matches l
        JOIN {s}.scrape_status st USING (series_id)
        LEFT JOIN {s}.series s USING (series_id)
        WHERE l.status = 'finished' AND st.attempts >= %(max_attempts)s
          AND (s.series_id IS NULL OR s.status <> 'finished')"""),
    (ERROR, "game_player_count",
     "games stored with some player lines but not exactly 10 (a parser or storage fault)",
     """SELECT count(*) FROM {s}.games g
        WHERE (SELECT count(*) FROM {s}.game_players p WHERE p.map_id = g.map_id) NOT IN (0, 10)"""),
    (WARNING, "duplicate_player_lines",
     "games where one DLTV player id is on more than one line (never stored that way since 2026-12-03)",
     """SELECT count(*) FROM (SELECT map_id FROM {s}.game_players WHERE player_id IS NOT NULL
                              GROUP BY map_id, player_id HAVING count(*) > 1) d"""),
    (WARNING, "games_without_stats",
     f"games still without player lines {MISSING_STATS_RECHECK} after the series ended "
     "(DLTV never published that game's stats; rechecked until then)",
     f"""SELECT count(*) FROM {{s}}.games g JOIN {{s}}.series s USING (series_id)
        WHERE NOT EXISTS (SELECT 1 FROM {{s}}.game_players p WHERE p.map_id = g.map_id)
          AND COALESCE(s.ended_at, s.scraped_at) < %(now)s - interval '{MISSING_STATS_RECHECK}'"""),
    (WARNING, "zero_game_series",
     f"finished series stored without any game, ended more than {ZERO_GAME_RECHECK} ago "
     "(forfeit, or DLTV never filled the maps in)",
     f"""SELECT count(*) FROM {{s}}.series s
        WHERE s.status = 'finished'
          AND NOT EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = s.series_id)
          AND COALESCE(s.ended_at, s.scraped_at) < %(now)s - interval '{ZERO_GAME_RECHECK}'"""),
    (WARNING, "draft_null_hero",
     "draft picks/bans whose hero could not be named",
     "SELECT count(*) FROM {s}.draft WHERE hero IS NULL"),
    (WARNING, "stale_ranking",
     "no DLTV ranking stored, or the latest is more than 8 days old",
     """SELECT CASE WHEN max(ranked_on) IS NULL
                     OR max(ranked_on) < (%(now)s AT TIME ZONE 'UTC')::date - 8 THEN 1 ELSE 0 END
        FROM {s}.rankings"""),
    (WARNING, "stuck_upcoming",
     "listed series still 'upcoming' more than 12 hours after their start time",
     """SELECT count(*) FROM {s}.listed_matches
        WHERE status = 'upcoming' AND scheduled_at < %(now)s - interval '12 hours'"""),
]


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _row(severity: str, check: str, count: int, ok: bool, description: str) -> dict:
    return {"severity": severity, "check": check, "count": int(count), "ok": bool(ok),
            "description": description}


def _scalar(store, sql: str, params: dict):
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q(sql), params)
        row = cur.fetchone()
        return row[0] if row else None


def _age(t: datetime | None, now: datetime) -> str:
    if t is None:
        return "never"
    hours = (now - t).total_seconds() / 3600
    return f"{t:%Y-%m-%d %H:%M} UTC, {hours:.1f} h ago"


def health_check(store, stale_hours: float = 6, max_attempts: int = 5, backlog_limit: int = 50,
                 now: datetime | None = None) -> list[dict]:
    """All checks against ``store`` (a DotaStore). ``now`` is for tests."""
    now = now or datetime.now(timezone.utc)
    stale = timedelta(hours=stale_hours)
    report = []

    last_ok = _parse_time(store.get_state(UPDATE_OK_STATE_KEY))
    report.append(_row(
        ERROR, "stale_update", int(last_ok is None or now - last_ok > stale),
        last_ok is not None and now - last_ok <= stale,
        f"last successful update cycle older than {stale_hours:g} h (last: {_age(last_ok, now)})"))

    listed_at = _parse_time(store.get_state(LISTING_STATE_KEY))
    seen = _scalar(store, "SELECT max(last_seen) FROM {s}.listed_matches", {})
    if seen is not None and (listed_at is None or seen > listed_at):
        listed_at = seen
    report.append(_row(
        ERROR, "stale_listing", int(listed_at is None or now - listed_at > stale),
        listed_at is not None and now - listed_at <= stale,
        f"/matches + /results not stored for {stale_hours:g} h (last: {_age(listed_at, now)})"))

    params = {"now": now, "max_attempts": max_attempts}
    for severity, check, description, sql in SQL_CHECKS[:2]:
        n = _scalar(store, sql, params) or 0
        report.append(_row(severity, check, n, n == 0, description))

    due = len(store.due_series(max_attempts=max_attempts))
    report.append(_row(WARNING, "due_backlog", due, due <= backlog_limit,
                       f"series pages waiting to be scraped (more than {backlog_limit} is a backlog)"))

    for severity, check, description, sql in SQL_CHECKS[2:]:
        n = _scalar(store, sql, params) or 0
        report.append(_row(severity, check, n, n == 0, description))

    # The six-month backfill never fails a cycle (update() swallows its errors), so a page it
    # cannot get past would otherwise go unnoticed. A warning, not an error: live work is fine.
    failing = _parse_time(store.get_state(HISTORY_ERROR_SINCE_KEY))
    stalled = failing is not None and now - failing > HISTORY_STALL
    report.append(_row(
        WARNING, "history_stalled", int(stalled), not stalled,
        f"six-month history backfill failing for more than {HISTORY_STALL.days * 24} h "
        f"(failing since: {_age(failing, now)})"))

    # OpenDota enrichment never fails a cycle either: warn when games wait for it and no match
    # was fetched for a day (with no fetch ever: games stored more than a day ago still wait).
    od_ok = _parse_time(store.get_state(OPENDOTA_OK_STATE_KEY))
    if od_ok is not None:
        waiting = store.opendota_waiting() if now - od_ok > OPENDOTA_STALL else 0
    else:
        waiting = store.opendota_waiting(first_seen_before=now - OPENDOTA_STALL)
    report.append(_row(
        WARNING, "opendota_stalled", waiting, waiting == 0,
        f"games waiting for OpenDota data while no OpenDota match was fetched for "
        f"{OPENDOTA_STALL.days * 24} h (last fetch: {_age(od_ok, now)})"))

    # The one-year player backfill (dota.backfill): only once it has queued something.
    pending, last_done, oldest = _backfill_queue(store)
    since = last_done or oldest
    stalled = bool(pending) and since is not None and now - since > BACKFILL_STALL
    report.append(_row(
        WARNING, "backfill_stalled", pending if stalled else 0, not stalled,
        f"series queued by the player backfill while none was done for {BACKFILL_STALL.days * 24} h "
        f"(last done: {_age(last_done, now)})"))

    # Early-game numbers from the DLTV charts (games.radiant_gold_lead_10): listed only when some
    # recent game with a Valve match id lacks them (stored before the columns, or DLTV's chart
    # never reached 9:00). `dota-collector early-refill` fills what the page archive still has, the
    # backfill's early refetch the rest; series it is done with are not counted.
    missing = _early_game_missing(store, now)
    if missing:
        report.append(_row(
            WARNING, "early_game_missing", missing, False,
            f"finished games of the last {EARLY_GAME_DAYS} days with a Valve match id but no "
            "early-game numbers and no finished early refetch (radiant_gold_lead_10; try "
            "`dota-collector early-refill`, the player backfill refetches the rest)"))
    return report


EARLY_GAME_DAYS = 365


def _early_game_missing(store, now: datetime) -> int:
    """Finished games of series started in the last EARLY_GAME_DAYS days with a steam_match_id and
    all three early-game columns NULL, except series the early refetch is done with (dota/backfill.py); 0 when
    the column does not exist (a schema from before it)."""
    if not _scalar(store, """SELECT EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_schema = %(schema)s AND table_name = 'games'
                        AND column_name = 'radiant_gold_lead_10')""", {"schema": store.schema}):
        return 0
    # a series the backfill's early refetch has finished with (filled, or DLTV has no 10-minute
    # data for it) is not counted: nothing more can be fetched for it
    refetched = ("AND NOT EXISTS (SELECT 1 FROM {s}.early_refetch e WHERE e.series_id = g.series_id "
                 "AND e.done_at IS NOT NULL)"
                 if _scalar(store, "SELECT to_regclass('{s}.early_refetch') IS NOT NULL", {}) else "")
    # the same games the early refetch queues (all three columns NULL, series started within the
    # window): a game DLTV only has part of the numbers for (gold chart gap) is not refetchable and
    # must not warn forever
    return _scalar(store, f"""
        SELECT count(*) FROM {{s}}.games g JOIN {{s}}.series s USING (series_id)
        WHERE s.status = 'finished' AND g.steam_match_id IS NOT NULL
          AND g.radiant_gold_lead_10 IS NULL AND g.radiant_kills_10 IS NULL
          AND g.dire_kills_10 IS NULL {refetched}
          AND s.started_at > %(now)s - interval '{EARLY_GAME_DAYS} days'
          AND s.started_at <= %(now)s""", {"now": now}) or 0


def _backfill_queue(store) -> tuple[int, datetime | None, datetime | None]:
    """(pending, last done, oldest pending added) of the backfill queue; zeros when the table is
    missing (a schema from before the backfill) or empty."""
    if not _scalar(store, "SELECT to_regclass('{s}.backfill_queue') IS NOT NULL", {}):
        return 0, None, None
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            SELECT count(*) FILTER (WHERE done_at IS NULL AND attempts < %(m)s), max(done_at),
                   min(added_at) FILTER (WHERE done_at IS NULL AND attempts < %(m)s)
            FROM {s}.backfill_queue"""), {"m": BACKFILL_MAX_ATTEMPTS})
        return cur.fetchone()


def failed(report: list[dict], severity: str | None = None) -> list[dict]:
    return [r for r in report if not r["ok"] and (severity is None or r["severity"] == severity)]


def summary_line(report: list[dict]) -> str:
    errors, warnings = len(failed(report, ERROR)), len(failed(report, WARNING))
    if not errors and not warnings:
        return f"All {len(report)} checks passed."
    return (f"{errors} error{'s' if errors != 1 else ''}, {warnings} warning{'s' if warnings != 1 else ''} "
            f"out of {len(report)} checks.")


def _status(r: dict) -> str:
    return "ok" if r["ok"] else r["severity"]


def text_table(report: list[dict]) -> str:
    width = max(len(r["check"]) for r in report) if report else 5
    lines = [f"{'status':<8} {'check':<{width}} {'count':>6}  description"]
    lines += [f"{_status(r):<8} {r['check']:<{width}} {r['count']:>6}  {r['description']}" for r in report]
    return "\n".join(lines)


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def markdown(report: list[dict], failures: list[tuple] | None = None) -> str:
    """'# Dota collector health', the table, a summary line and (optionally) the latest
    series the collector gave up on as (series_id, attempts, last_error) rows."""
    icon = {"ok": "✅", ERROR: "❌", WARNING: "⚠️"}
    lines = ["# Dota collector health", "",
             "| | Check | Count | What it means |", "|---|---|---|---|"]
    lines += [f"| {icon[_status(r)]} | `{r['check']}` | {r['count']} | {_cell(r['description'])} |"
              for r in report]
    lines += ["", summary_line(report)]
    if failures:
        lines += ["", "Latest series past --max-attempts:", "",
                  "| Series | Attempts | Last error |", "|---|---|---|"]
        lines += [f"| [{sid}](https://dltv.org/matches/{sid}) | {attempts} | {_cell((error or '')[:200])} |"
                  for sid, attempts, error in failures]
    return "\n".join(lines) + "\n"


def recent_failures(store, max_attempts: int = 5, limit: int = 10) -> list[tuple]:
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("""
            SELECT st.series_id, st.attempts, st.last_error FROM {s}.scrape_status st
            LEFT JOIN {s}.series s USING (series_id)
            WHERE st.attempts >= %s AND (s.series_id IS NULL OR s.status <> 'finished')
            ORDER BY st.last_attempt_at DESC NULLS LAST LIMIT %s
        """), (max_attempts, limit))
        return [tuple(r) for r in cur.fetchall()]
