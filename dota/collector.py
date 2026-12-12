"""Dota 2 collector for dltv.org: ``dota-collector <command>`` (or ``python -m dota``).

Mirrors the hltv-scraper CLI: the same browser flags (through dota.hltv_bridge, which reuses the
HLTV fetchers unchanged), but its own database (``DOTA_DB_DSN``) and its own Postgres schema
(default ``dota``), so nothing set up for HLTV is touched.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlparse

from . import dltv
from .hltv_bridge import BlockedError, PageGone, add_browser_args, options_from_args
from .hltv_bridge import fetcher_factory as _bridge_factory
from .models import BASE_URL, Heroes, ListedMatch, RankedTeam, Series
from .store import (
    LISTING_STATE_KEY,
    UPDATE_OK_STATE_KEY,
    UPDATE_STATE_KEY,
    UPDATE_SUMMARY_STATE_KEY,
    ConfigError,
)

log = logging.getLogger("dota")

RANKING_URL = f"{BASE_URL}/ranking"
RANKING_STATE_KEY = "ranking_scraped_at"
ENRICH_LIMIT = 40        # OpenDota requests at the end of an update / watch cycle (--enrich)
ENRICH_SECONDS = 180.0   # ... and at most this long, so the scan keeps its time budget
ENRICH_LIMIT_KEYED = 300  # with the OpenDota API key (0.1 s pacing): still well inside ENRICH_SECONDS

BLOCKED_HINT = (
    "DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: "
    "try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser "
    "after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend"
)


# --------------------------------------------------------------------------- urls


def event_url(slug_or_url: str) -> str:
    return _page_url(slug_or_url, "events")


def team_url(slug_or_url: str) -> str:
    return _page_url(slug_or_url, "teams")


def _page_url(value: str, kind: str) -> str:
    """A slug ("aurora") or a full/relative URL, as an absolute dltv.org URL."""
    value = value.strip()
    if value.startswith(("http://", "https://")):
        return value
    if value.startswith("/"):
        return urljoin(BASE_URL + "/", value)
    return f"{BASE_URL}/{kind}/{value.strip('/')}"


def series_page_url(value) -> str:
    """A series id (int or "429156") or a match URL, as an absolute series page URL."""
    text = str(value).strip()
    if text.isdigit():
        return dltv.series_url(int(text))
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("/"):
        return urljoin(BASE_URL + "/", text)
    sid = dltv.series_id_from_url(text)
    if sid is None:
        raise ValueError(f"not a DLTV series id or match URL: {value!r}")
    return dltv.series_url(sid)


# --------------------------------------------------------------------------- scraping


def _next_results_url(html: str, page: int) -> str | None:
    """DLTV ignores ?page=N and pages results by date ("Go to <day>" -> /results/YYYY-MM-DD),
    so follow that link; ?page=N is only a fallback should the link helper be missing."""
    next_page = getattr(dltv, "next_page_url", None)
    if next_page is not None:
        return next_page(html)
    return dltv.results_url(page + 1) if dltv.has_next_page(html) else None


def collect_results(fetcher, pages: int = 1, known: set[int] | None = None) -> list[ListedMatch]:
    """Finished series from up to ``pages`` result pages, newest first.

    Stops early when a page adds nothing new: nothing not seen on an earlier page (DLTV can
    serve the same page twice) and nothing outside ``known`` (series already stored)."""
    known = known or set()
    out: dict[int, ListedMatch] = {}
    url: str | None = dltv.results_url(1)
    for page in range(1, max(pages, 0) + 1):
        if url is None:
            break
        html = fetcher.get(url)
        rows = dltv.parse_listing(html)
        new = [m for m in rows if m.series_id not in out and m.series_id not in known]
        for m in rows:
            out.setdefault(m.series_id, m)
        log.info("results page %d: %d rows, %d new", page, len(rows), len(new))
        if not new:
            break
        url = _next_results_url(html, page)
    return list(out.values())


def collect_listings(fetcher, pages: int = 3, known: set[int] | None = None) -> list[ListedMatch]:
    """Live + upcoming (/matches) and finished (/results, up to ``pages`` pages) series.

    One row per series; a finished row wins over a live one (the series just ended)."""
    rows: dict[int, ListedMatch] = {}
    upcoming = dltv.parse_listing(fetcher.get(dltv.matches_url()))
    for m in upcoming:
        rows[m.series_id] = m
    log.info("matches: %d live/upcoming", len(upcoming))
    if pages > 0:
        for m in collect_results(fetcher, pages, known):
            rows[m.series_id] = m
    return list(rows.values())


def scrape_series(fetcher, url, heroes: Heroes | None = None) -> tuple[Series, str]:
    """Fetch and parse one series page; returns the series and the raw HTML (for archiving)."""
    url = series_page_url(url)
    html = fetcher.get(url)
    return dltv.parse_series(html, url=url, heroes=heroes), html


def scrape_ranking(fetcher) -> tuple[list[RankedTeam], date]:
    """The DLTV world ranking and the week it is for (today, UTC, if the page does not say)."""
    html = fetcher.get(RANKING_URL)
    return dltv.parse_ranking(html), _ranking_date(html) or datetime.now(timezone.utc).date()


def _ranking_date(html: str) -> date | None:
    m = re.search(r'calendar__head-date.{0,400}?data-datetime-source="(\d{4}-\d{2}-\d{2})', html, re.S)
    try:
        return date.fromisoformat(m.group(1)) if m else None
    except ValueError:
        return None


# --------------------------------------------------------------------------- update


def _merge_heroes(target: Heroes, html: str) -> None:
    """Grow the run's hero table from any page; best effort (names only help draft output)."""
    try:
        found = dltv.parse_heroes(html)
    except Exception as e:
        log.debug("no hero table: %s", e)
        return
    for k, v in found.by_dltv_id.items():
        target.by_dltv_id.setdefault(k, v)
    for k, v in found.by_steam_id.items():
        target.by_steam_id.setdefault(k, v)


def _ranking_due(store, every_hours: float, now: datetime) -> bool:
    if not every_hours or every_hours <= 0:
        return False
    get_state = getattr(store, "get_state", None)
    last = get_state(RANKING_STATE_KEY) if get_state else None
    if not last:
        return True
    try:
        then = datetime.fromisoformat(last)
    except ValueError:
        return True
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return now - then >= timedelta(hours=every_hours)


class _Stopped(Exception):
    """A fetch failed after a stop was requested. A terminal Ctrl+C also kills the browser
    (same process group), so such errors say nothing about the page: no retry, no attempt used."""


def _scrape_with_retries(fetcher, url: str, heroes: Heroes, lock: threading.Lock,
                         retries: int, retry_wait: float, sleep: Callable[[float], None],
                         stop: threading.Event | None = None):
    """A bot-check block is not retried here (the backend has already given up on it)."""
    for attempt in range(retries + 1):
        with lock:  # parse_series copies the table; never while another thread grows it
            snapshot = Heroes(dict(heroes.by_dltv_id), dict(heroes.by_steam_id))
        try:
            series, html = scrape_series(fetcher, url, snapshot)
            with lock:
                _merge_heroes(heroes, html)
            return series, html
        except (BlockedError, PageGone):  # PageGone: a removed page stays removed, no retry
            raise
        except Exception as e:
            if stop is not None and stop.is_set():
                raise _Stopped(f"{type(e).__name__}: {e}") from e
            if attempt >= retries:
                raise
            wait = retry_wait * (attempt + 1)
            log.warning("%s: %s - retrying in %.0fs (%d/%d)", url, e, wait, attempt + 1, retries)
            sleep(wait)
            if stop is not None and stop.is_set():
                raise _Stopped(f"stopped while waiting to retry after {type(e).__name__}: {e}") from e


_DONE = object()


BLOCK_COOLDOWN = 90.0   # seconds before a fresh browser after DLTV's bot check (see _scrape_due)
BLOCK_COOLDOWNS = 2     # fresh browsers tried per worker and cycle before the cycle counts as blocked


def _recovery_page(series: Series, html: str) -> str | None:
    """Keep a temporary replay page only when the structured result may still need repairs."""
    if os.getenv("DOTA_STATS_ONLY") != "1" or not series.finished or not series.games:
        return html
    if series.score1 is None or series.score2 is None or len(series.games) != series.score1 + series.score2:
        return html
    for game in series.games:
        if None in (game.radiant_gold_lead_10, game.radiant_kills_10, game.dire_kills_10):
            return html
        if len(game.players) != 10 or len({p.player_id for p in game.players}) != 10:
            return html
        if any(None in (p.player_id, p.kills, p.deaths, p.assists) for p in game.players):
            return html
    return None


def _scrape_due(store, fetcher_factory, due, summary: dict, heroes: Heroes, workers: int,
                retries: int, retry_wait: float, sleep: Callable[[float], None],
                stop: threading.Event | None = None, max_attempts: int = 5) -> None:
    """Fetch/parse in ``workers`` threads (one fetcher each); every database write stays on
    this thread, because the store's single connection is not meant to be shared."""
    workers = max(1, min(workers, len(due)))
    results: queue.Queue = queue.Queue()
    blocked = threading.Event()
    lock = threading.Lock()

    def work(chunk):
        # DLTV flags a browser session after a long run of pages (GitHub runner, 2026-12-01: about
        # 60 series pages in 8 minutes, then every backend got the bot check) while a fresh browser
        # a minute later goes straight through. So a block closes the browser, waits
        # BLOCK_COOLDOWN and goes on with a new one; only BLOCK_COOLDOWNS blocks in a row end the
        # cycle as blocked.
        pending = list(chunk)
        cooldowns = 0
        try:
            while pending:
                if blocked.is_set() or (stop is not None and stop.is_set()):
                    return
                cool_down = False
                with fetcher_factory() as fetcher:
                    while pending:
                        if blocked.is_set() or (stop is not None and stop.is_set()):
                            return
                        sid, url = pending[0]
                        try:
                            series, html = _scrape_with_retries(fetcher, url, heroes, lock, retries,
                                                                retry_wait, sleep, stop)
                            results.put((sid, url, series, html, None))
                            cooldowns = 0
                        except _Stopped as e:
                            results.put((sid, url, None, None, e))
                            return
                        except BlockedError as e:
                            if cooldowns >= BLOCK_COOLDOWNS:
                                blocked.set()
                                results.put((sid, url, None, None, e))
                                return
                            cooldowns += 1
                            log.warning("DLTV bot check on %s - closing the browser, trying a fresh one "
                                        "in %.0f s (%d/%d)", url, BLOCK_COOLDOWN, cooldowns, BLOCK_COOLDOWNS)
                            cool_down = True
                            break
                        except PageGone as e:
                            # The server answered (404), so this is not a block: the cool-down
                            # count starts again. But DLTV challenges a browser on the page after
                            # a 404 (2026-12-04: HTTP 503 and the gate on the next page, while a
                            # fresh browser went straight through), so go on with a new one.
                            results.put((sid, url, None, None, e))
                            cooldowns = 0
                            pending.pop(0)
                            break
                        except Exception as e:
                            results.put((sid, url, None, None, e))
                        pending.pop(0)
                if cool_down:
                    sleep(BLOCK_COOLDOWN)
        except Exception as e:  # the fetcher itself could not start (missing package, ...)
            results.put((None, None, None, None, e))
        finally:
            results.put(_DONE)

    threads = [threading.Thread(target=work, args=(due[i::workers],), daemon=True) for i in range(workers)]
    for t in threads:
        t.start()
    fatal: Exception | None = None
    done = 0
    while done < len(threads):
        item = results.get()
        if item is _DONE:
            done += 1
            continue
        sid, url, series, html, error = item
        if sid is None:
            fatal = fatal or error
            continue
        ensure_open = getattr(store, "ensure_open", None)
        if ensure_open is not None:  # minutes may have passed since the last write
            ensure_open()
        if isinstance(error, BlockedError):
            summary["blocked"] = str(error)  # not the page's fault: attempts are not used up
            continue
        if isinstance(error, _Stopped):
            summary["stopped"] = True
            log.info("series %s not finished: stop requested (%s)", sid, error)
            continue
        if error is None:
            try:
                store.save_series(series, _recovery_page(series, html))
                store.mark_success(sid)
                summary["scraped"] += 1
                summary["finished"] += int(series.finished)
                log.info("series %s: %s %s-%s %s [%s, %d games]", sid, series.team1.name,
                         series.score1, series.score2, series.team2.name, series.status, len(series.games))
                continue
            except Exception as e:
                error = e
                rollback = getattr(getattr(store, "con", None), "rollback", None)
                if rollback:
                    rollback()
        message = f"{type(error).__name__}: {error}"
        if isinstance(error, PageGone):
            # DLTV removed or renamed the page: this series fails (and is given up, below), the
            # cycle goes on, and it does not count towards "every series page failed"
            summary["gone"] = summary.get("gone", 0) + 1
            log.warning("series %s (%s): %s", sid, url, message)
        else:
            log.error("series %s (%s) failed: %s", sid, url, message)
        summary["failed"][sid] = message
        if isinstance(error, PageGone):  # given up at once; looked at again once a day
            store.mark_failure(sid, message, max_attempts)
        else:
            store.mark_failure(sid, message)
    for t in threads:
        t.join()
    if fatal is not None and not summary["scraped"]:
        raise fatal


def update(store, fetcher_factory, pages: int = 3, limit: int | None = None,
           ranking_every_hours: float = 24, *, workers: int = 1, retries: int = 2,
           retry_wait: float = 10.0, max_attempts: int = 5, now: datetime | None = None,
           sleep: Callable[[float], None] | None = None,
           stop: threading.Event | None = None, enrich_limit: int = 0,
           enrich_seconds: float = ENRICH_SECONDS, opendota_client=None) -> dict:
    """One collection cycle.

    1. /matches and /results (until a results page has nothing new) -> listed_matches;
    2. the ranking, when the last one is older than ``ranking_every_hours`` (0 = never);
    3. every due series page (finished but not stored finished, or live) -> series tables,
       retried ``retries`` times with backoff; failures count towards ``max_attempts``.

    4. OpenDota data for up to ``enrich_limit`` finished games (0 = off; the CLI's update and
       watch default to ENRICH_LIMIT), at most ``enrich_seconds`` long. Its errors never fail
       the cycle: they are logged and kept in opendota_status / scraper_state.

    Setting ``stop`` (watch's Ctrl+C) starts no further series and does not count errors raised
    after it as failures.

    Returns a summary dict; ``blocked`` is set when DLTV's bot check stopped the run, ``stopped``
    when ``stop`` cut the series phase short."""
    now = now or datetime.now(timezone.utc)
    sleep = sleep or time.sleep
    summary: dict = {"listed": 0, "saved_listing": 0, "due": 0, "scraped": 0, "finished": 0,
                     "failed": {}, "gone": 0, "ranking": None, "blocked": None,
                     "stopped": False}
    heroes = Heroes()
    with fetcher_factory() as fetcher:
        known = store.stored_finished_ids()
        listed = collect_listings(fetcher, pages, known=known)
        summary["listed"] = len(listed)
        summary["saved_listing"] = store.save_listing(listed)
        _set_state(store, LISTING_STATE_KEY, _utcnow().isoformat())
        if _ranking_due(store, ranking_every_hours, now):
            try:
                teams, on = scrape_ranking(fetcher)
                summary["ranking"] = store.save_ranking(teams, on)
                if hasattr(store, "set_state"):
                    store.set_state(RANKING_STATE_KEY, now.isoformat())
            except BlockedError:
                raise
            except Exception as e:  # the ranking is a side dish: never lose the cycle over it
                log.error("ranking failed: %s", e)

        if getattr(store, "automatic_history", False):
            from .history import ERROR_SINCE_KEY, history_step
            try:
                summary["history"] = history_step(store, fetcher, now, stop=stop)
                failing_since = None
            except Exception as exc:
                # Leave the historical cursor in place; today's normal work still
                # runs. The next scheduled cycle retries the same historical page.
                store.con.rollback()
                summary["history"] = {"error": str(exc)[:300]}
                log.warning("automatic history paused: %s", exc)
                failing_since = now.isoformat()
            # Remember since when history keeps failing (health: history_stalled); never let
            # this bookkeeping fail the cycle.
            try:
                previous = store.get_state(ERROR_SINCE_KEY)
                if failing_since is None and previous:
                    store.set_state(ERROR_SINCE_KEY, "")
                elif failing_since is not None and not previous:
                    store.set_state(ERROR_SINCE_KEY, failing_since)
            except Exception as e:
                log.warning("could not record history state: %s", e)
                store.con.rollback()

    due = store.due_series(limit=limit, max_attempts=max_attempts)
    summary["due"] = len(due)
    log.info("%d listed, %d series due", summary["listed"], len(due))
    if due and stop is not None and stop.is_set():
        summary["stopped"] = True
    elif due:
        _scrape_due(store, fetcher_factory, due, summary, heroes, workers, retries, retry_wait, sleep, stop,
                    max_attempts=max_attempts)
    prune = getattr(store, "prune_raw_pages", None)
    if prune is not None:  # bounded archive: the database may be shared with HLTV
        try:
            pruned = prune()
            if pruned:
                log.info("pruned %d archived pages older than the keep window", pruned)
        except Exception as e:  # housekeeping only; never fails the cycle
            log.warning("could not prune archived pages: %s", e)
            rollback = getattr(getattr(store, "con", None), "rollback", None)
            if rollback:
                rollback()
    if (enrich_limit > 0 and hasattr(store, "opendota_due")
            and not (stop is not None and stop.is_set())):
        from . import opendota
        if opendota_client is None and opendota.key_configured():
            enrich_limit = max(enrich_limit, ENRICH_LIMIT_KEYED)  # bounded by opendota's monthly ceiling
        summary["opendota"] = _enrich_step(store, enrich_limit, enrich_seconds, opendota_client)
    _record_cycle(store, summary)
    return summary


def _enrich_step(store, limit: int, seconds: float, client=None) -> dict:
    """OpenDota enrichment inside a cycle: time-capped, and nothing it raises fails the cycle."""
    from . import opendota

    try:
        return opendota.enrich(store, limit=limit, time_budget=seconds, client=client)
    except Exception as e:
        log.warning("OpenDota enrichment failed: %s", opendota.redact(e))
        rollback = getattr(getattr(store, "con", None), "rollback", None)
        if rollback:
            rollback()
        try:
            store.set_state(opendota.SUMMARY_STATE_KEY, json.dumps(
                {"error": opendota.redact(e)[:300], "at": _utcnow().isoformat()}))
        except Exception:
            if rollback:
                rollback()
        return {"error": opendota.redact(e)[:300]}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _set_state(store, key: str, value: str) -> None:
    set_state = getattr(store, "set_state", None)
    if set_state:
        set_state(key, value)


def cycle_ok(summary: dict) -> bool:
    """Not blocked, and not a cycle whose every series page failed. Pages DLTV has removed
    (HTTP 404, ``gone``) are not counted: they say nothing about the parser or a block."""
    failed = summary.get("failed") or 0
    broken = (failed if isinstance(failed, int) else len(failed)) - (summary.get("gone") or 0)
    return not summary.get("blocked") and not (broken > 0 and not summary.get("scraped"))


def _record_cycle(store, summary: dict) -> None:
    """Remember when a cycle ended (and when one last went well) for ``dota-collector check``."""
    at = _utcnow().isoformat()
    _set_state(store, UPDATE_STATE_KEY, at)
    _set_state(store, UPDATE_SUMMARY_STATE_KEY, json.dumps(
        {**summary, "failed": len(summary["failed"]), "at": at}, default=str))
    if cycle_ok(summary):
        _set_state(store, UPDATE_OK_STATE_KEY, at)


def watch(store, fetcher_factory, interval: float = 300, cycles: int | None = None,
          duration: float | None = None, stop: threading.Event | None = None,
          **update_kwargs) -> tuple[int, int]:
    """Run ``update`` every ``interval`` seconds until ``stop`` is set, ``cycles`` ran or
    ``duration`` seconds passed. A failing cycle is logged and the loop goes on.
    Returns (cycles run, cycles failed)."""
    stop = stop or threading.Event()
    started = time.monotonic()
    ran = failed = 0
    while not stop.is_set():
        ran += 1
        try:
            summary = update(store, fetcher_factory, stop=stop, **update_kwargs)
            if summary.get("blocked"):
                failed += 1
                log.error("cycle %d: %s (%s)", ran, BLOCKED_HINT, summary["blocked"])
            elif not cycle_ok(summary):  # every series page failed: a layout change, most likely
                failed += 1
                log.error("cycle %d: every series page failed - %s", ran, _summary_line(summary))
            else:
                log.info("cycle %d: %s", ran, _summary_line(summary))
        except BlockedError as e:
            failed += 1
            log.error("cycle %d: %s (%s)", ran, BLOCKED_HINT, e)
        except Exception as e:
            failed += 1
            log.exception("cycle %d failed: %s", ran, e)
        if cycles is not None and ran >= cycles:
            break
        if duration is not None and time.monotonic() - started + interval > duration:
            break
        stop.wait(interval)
    return ran, failed


def _summary_line(s: dict) -> str:
    od = s.get("opendota") or {}
    return (f"listed {s['listed']}, due {s['due']}, scraped {s['scraped']} "
            f"({s['finished']} finished), failed {len(s['failed'])}"
            + (f" ({s['gone']} removed by DLTV)" if s.get("gone") else "")
            + (f", ranking {s['ranking']} teams" if s.get("ranking") else "")
            + (f", OpenDota {od['fetched']} games ({od['parsed']} parsed)" if "fetched" in od else "")
            + (", OpenDota failed" if "error" in od else ""))


# --------------------------------------------------------------------------- CLI helpers


def _factory(args) -> Callable[[], object]:
    return _bridge_factory(options_from_args(args))


def _store(args):
    from .store import DotaStore

    return DotaStore.from_config(args.config, schema=args.schema)


def _write(df, output: str | None) -> None:
    import pandas as pd

    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output, index=False)
        log.info("wrote %d rows to %s", len(df), output)
    else:
        with pd.option_context("display.max_rows", 500, "display.width", 200):
            print(df.to_string(index=False) if len(df) else "(nothing)")


def _fmt_time(t: datetime | None, tz) -> str:
    return t.astimezone(tz).strftime("%Y-%m-%d %H:%M") if t else ""


def _tz(args):
    if getattr(args, "tz", None):
        from zoneinfo import ZoneInfo

        return ZoneInfo(args.tz)
    return timezone.utc


def _listing_frame(matches: list[ListedMatch], tz, finished: bool):
    import pandas as pd

    rows = []
    for m in matches:
        score = f"{m.score1}-{m.score2}" if m.score1 is not None and m.score2 is not None else ""
        rows.append({
            "ended" if finished else "time": "LIVE" if m.status == "live" else _fmt_time(m.time, tz),
            "match": f"{m.team1} vs {m.team2}",
            "score": score + (f" (map {m.live_map})" if m.status == "live" and m.live_map else ""),
            "format": m.format,
            "stage": m.stage,
            "event": m.event,
            "series_id": m.series_id,
            "url": m.url,
        })
    cols = ["ended" if finished else "time", "match", "score", "format", "stage", "event", "series_id", "url"]
    return pd.DataFrame(rows, columns=cols)


def _json(obj) -> str:
    return json.dumps(obj, default=str, indent=2, ensure_ascii=False)


def _series_text(s: Series) -> str:
    lines = [
        f"{s.series_id}  {s.team1.name} {s.score1 if s.score1 is not None else '-'}"
        f"-{s.score2 if s.score2 is not None else '-'} {s.team2.name}  [{s.status}"
        + (f", bo{s.best_of}" if s.best_of else "") + "]",
        f"  event: {s.event.name}" + (f" - {s.event.stage}" if s.event.stage else ""),
        f"  start: {_fmt_time(s.started_at, timezone.utc)} UTC" + (
            f"   end: {_fmt_time(s.ended_at, timezone.utc)} UTC" if s.ended_at else ""),
        f"  url:   {s.url}",
    ]
    names = {s.team1.team_id: s.team1.name, s.team2.team_id: s.team2.name}
    for g in s.games:
        mins = f"{g.duration_seconds // 60}:{g.duration_seconds % 60:02d}" if g.duration_seconds else "?"
        lines.append(
            f"  game {g.number}: {names.get(g.radiant_team_id, g.radiant_team_id)} (radiant) "
            f"{g.radiant_kills}-{g.dire_kills} {names.get(g.dire_team_id, g.dire_team_id)} (dire), "
            f"winner {names.get(g.winner_team_id, g.winner_team_id)}, {mins}"
            + (f", match {g.steam_match_id}" if g.steam_match_id else ""))
    if s.odds:
        lines.append(f"  odds:  {len(s.odds)} lines")
    return "\n".join(lines)


def _save(args, fn) -> None:
    """Open the store, make sure the dota schema exists, run ``fn(store)``."""
    with _store(args) as store:
        store.init_schema()
        fn(store)


# --------------------------------------------------------------------------- commands


def cmd_init_db(args) -> int:
    with _store(args) as store:
        store.init_schema()
    log.info("schema %r ready (HLTV tables untouched)", args.schema)
    return 0


def cmd_upcoming(args) -> int:
    with _factory(args)() as fetcher:
        matches = dltv.parse_listing(fetcher.get(dltv.matches_url()))
    tz = _tz(args)
    if args.event:
        matches = [m for m in matches if args.event.lower() in (m.event.lower(), m.event_slug.lower())]
    if args.no_tbd:
        matches = [m for m in matches if not m.tbd]
    df = _listing_frame(matches, tz, finished=False)
    if not args.output:
        df = df.drop(columns=["url"])
    log.info("%d live/upcoming series (times in %s)", len(matches), tz)
    _write(df, args.output)
    if args.save:
        _save(args, lambda st: log.info("stored %d listing rows", st.save_listing(matches)))
    return 0


def cmd_results(args) -> int:
    with _factory(args)() as fetcher:
        matches = collect_results(fetcher, args.pages)
    df = _listing_frame(matches, _tz(args), finished=True)
    if not args.output:
        df = df.drop(columns=["url"])
    _write(df, args.output)
    if args.save:
        _save(args, lambda st: log.info("stored %d listing rows", st.save_listing(matches)))
    return 0


def cmd_series(args) -> int:
    scraped: list[tuple[Series, str]] = []
    failed = 0
    with _factory(args)() as fetcher:
        for target in args.series:
            try:
                scraped.append(scrape_series(fetcher, target))
            except BlockedError:
                raise
            except Exception as e:
                log.error("%s: %s", target, e)
                failed += 1
    if args.json:
        data = [asdict(s) for s, _ in scraped]
        print(_json(data[0] if len(data) == 1 else data))
    else:
        for s, _ in scraped:
            print(_series_text(s))
    if args.save and scraped:
        def save(store):
            for s, html in scraped:
                store.save_series(s, html if args.archive else None)
                store.mark_success(s.series_id)
            log.info("stored %d series", len(scraped))
        _save(args, save)
    return 1 if failed else 0


def cmd_ranking(args) -> int:
    import pandas as pd

    with _factory(args)() as fetcher:
        teams, on = scrape_ranking(fetcher)
    log.info("DLTV ranking of %s: %d teams", on, len(teams))
    _write(pd.DataFrame([asdict(t) for t in teams]), args.output)
    if args.save:
        _save(args, lambda st: st.save_ranking(teams, on))
    return 0


def cmd_event(args) -> int:
    with _factory(args)() as fetcher:
        event = dltv.parse_event(fetcher.get(event_url(args.slug)))
    if args.json:
        print(_json(asdict(event)))
    else:
        print(f"{event.name} ({event.slug}, id {event.event_id}, tier {event.tier})")
        print(f"  dates: {event.start_date} - {event.end_date}   prize pool: {event.prize_pool_usd}"
              f"   location: {event.location}")
        print(f"  teams ({len(event.teams)}): " + ", ".join(t.name for t in event.teams))
        print(f"  series: {len(event.series_ids)}")
    if args.save:
        _save(args, lambda st: st.save_event(event))
    return 0


def cmd_team(args) -> int:
    with _factory(args)() as fetcher:
        page = dltv.parse_team(fetcher.get(team_url(args.slug)))
    if args.json:
        print(_json(asdict(page)))
    else:
        t = page.team
        print(f"{t.name} ({t.slug}, id {t.team_id}, {t.country or '?'})")
        for p in page.roster:
            print(f"  pos {p.role or '?'}  {p.nickname}" + (f" ({p.full_name})" if p.full_name else "")
                  + (" [stand-in]" if p.stand_in else ""))
        print(f"  recent series: {len(page.recent_series_ids)}")
    if args.save:
        _save(args, lambda st: st.save_team(page))
    return 0


def _file_name(url: str) -> str:
    """dltv.org/matches/429156/foo?page=2 -> matches_429156_foo_page-2.html"""
    u = urlparse(url)
    name = "_".join(p for p in u.path.split("/") if p) or "index"
    if u.query:
        name += "_" + u.query.replace("=", "-").replace("&", "_")
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name)[:150] + ".html"


def cmd_fetch(args) -> int:
    """Save raw pages (parser fixtures / debugging what DLTV really serves)."""
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    with _factory(args)() as fetcher:
        for url in args.urls:
            url = _page_url(url, "matches") if not url.startswith("http") else url
            try:
                html = fetcher.get(url)
            except BlockedError:
                raise
            except Exception as e:
                log.error("%s: %s", url, e)
                failed += 1
                continue
            path = out / _file_name(url)
            path.write_text(html, encoding="utf-8")
            log.info("saved %s (%d bytes) -> %s", url, len(html), path)
    return 1 if failed else 0


def _update_kwargs(args) -> dict:
    return dict(pages=args.pages, limit=args.limit, ranking_every_hours=args.ranking_every,
                workers=args.workers, retries=args.retries, max_attempts=args.max_attempts,
                enrich_limit=args.enrich)


def cmd_enrich(args) -> int:
    from . import opendota

    with _store(args) as store:
        store.init_schema()
        summary = opendota.enrich(store, limit=args.limit)
    print(opendota.summary_line(summary))
    return 1 if summary["errors"] and not summary["fetched"] and not summary["missing"] else 0


def cmd_early_refill(args) -> int:
    from . import early

    with _store(args) as store:
        store.init_schema()
        summary = early.refill(store, limit=args.limit)
    print(early.summary_line(summary))
    return 0


def cmd_update(args) -> int:
    with _store(args) as store:
        store.init_schema()
        summary = update(store, _factory(args), **_update_kwargs(args))
    print(_summary_line(summary))
    if summary["blocked"]:
        log.error("%s (%s)", BLOCKED_HINT, summary["blocked"])
        return 2
    return 1 if summary["failed"] and not summary["scraped"] else 0


def cmd_watch(args) -> int:
    import signal

    stop = threading.Event()
    def on_signal(signum, frame):
        # First Ctrl+C / docker stop: start no new series and stop after this cycle (the browser
        # may already be dead, see _Stopped). A second one restores the default and exits now.
        if stop.is_set():
            signal.signal(signal.SIGINT, signal.default_int_handler)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            raise KeyboardInterrupt
        log.info("stopping: no new series, exiting after this cycle (signal again to force)")
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, on_signal)
    with _store(args) as store:
        store.init_schema()
        ran, failed = watch(
            store, _factory(args), interval=args.interval * 60, cycles=1 if args.once else None,
            duration=args.duration * 60 if args.duration else None, stop=stop, **_update_kwargs(args),
        )
    log.info("%d cycles, %d failed", ran, failed)
    return 1 if ran and failed == ran else 0


def cmd_check(args) -> int:
    from . import health

    with _store(args) as store:
        store.init_schema()
        report = health.health_check(store, stale_hours=args.stale_hours,
                                     max_attempts=args.max_attempts, backlog_limit=args.backlog)
        failures = health.recent_failures(store, args.max_attempts) if args.markdown else None
    print(health.text_table(report))
    print(health.summary_line(report))
    if args.markdown:
        Path(args.markdown).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown).write_text(health.markdown(report, failures), encoding="utf-8")
        log.info("wrote %s", args.markdown)
    return 1 if health.failed(report, health.ERROR) else 0


def cmd_backfill_players(args) -> int:
    from . import backfill

    shard = args.shard
    with _store(args) as store:
        store.init_schema()
        summary = backfill.backfill_players(
            store, _factory(args), days=args.days, active_days=args.active_days, shard=shard,
            max_minutes=args.max_minutes, max_players=args.max_players, max_series=args.max_series,
            enrich=args.enrich, refresh_after_days=args.refresh_after, run_tag=args.run_tag)
        print(backfill.summary_line(summary))
        try:
            text = backfill.status_text(backfill.status(store, args.active_days))
            log.info("backfill status:\n%s", text)
        except Exception as e:  # the report only; the run itself is recorded
            log.warning("could not read the backfill status: %s", e)
    if not summary["ok"]:
        log.error("%s (%s)", BLOCKED_HINT, summary.get("blocked"))
        return 2
    return 0


def cmd_backfill_status(args) -> int:
    from . import backfill

    with _store(args) as store:
        store.init_schema()
        print(backfill.status_text(backfill.status(store, args.active_days)))
        if not args.run_tag:
            return 0
        results = backfill.run_results(store, args.run_tag, args.shards)
    words = {True: "ok", False: "failed", None: "no record"}
    print(f"run {args.run_tag}: " + ", ".join(f"shard {i}/{args.shards} {words[r]}" for i, r in enumerate(results)))
    return 0 if any(r is True for r in results) else 1


# Exported tables: file name -> query. Arrays become "a|b|c" so the CSVs stay flat.
EXPORTS = {
    "upcoming.csv": """
        SELECT series_id, status, scheduled_at, team1, team2, score1, score2, live_map, format,
               stage, event, event_slug, url
        FROM {s}.listed_matches WHERE status IN ('live', 'upcoming')
        ORDER BY status = 'live' DESC, scheduled_at NULLS LAST, series_id""",
    "results.csv": """
        SELECT series_id, ended_at, team1, team2, score1, score2, format, stage, event,
               event_slug, url
        FROM {s}.listed_matches WHERE status = 'finished'
        ORDER BY ended_at DESC NULLS LAST, series_id DESC""",
    "series.csv": """
        SELECT series_id, status, best_of, team1_id, team1_name, team2_id, team2_name, score1,
               score2, event_id, event_slug, event_name, tier, stage, group_name, started_at,
               ended_at, scraped_at, url
        FROM {s}.series ORDER BY started_at DESC NULLS LAST, series_id DESC""",
    "games.csv": """
        SELECT series_id, map_id, number, steam_match_id, radiant_team_id, dire_team_id,
               winner_team_id, radiant_kills, dire_kills, duration_seconds, started_at,
               first_blood_team_id, mvp_player_id
        FROM {s}.games ORDER BY series_id DESC, number""",
    "game_players.csv": """
        SELECT series_id, map_id, slot, player_id, nickname, slug, team_id, hero, hero_id, role,
               level, kills, deaths, assists, net_worth, last_hits, denies, gpm, xpm, damage,
               heal, kill_participation, array_to_string(items, '|') AS items,
               array_to_string(backpack, '|') AS backpack, neutral_item, scepter, shard
        FROM {s}.game_players ORDER BY series_id DESC, map_id, slot""",
    "draft.csv": """
        SELECT series_id, map_id, pick_order, team_id, side, action, hero, hero_id
        FROM {s}.draft ORDER BY series_id DESC, map_id, pick_order""",
    "ranking.csv": """
        SELECT ranked_on, rank, name, slug, points, team_id, country
        FROM {s}.rankings WHERE ranked_on = (SELECT max(ranked_on) FROM {s}.rankings)
        ORDER BY rank""",
}


def export(store, out) -> dict[str, int]:
    """Write every EXPORTS file to ``out``; returns rows per file."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, sql in EXPORTS.items():
        df = store.frame(store._q(sql))
        df.to_csv(out / name, index=False)
        counts[name] = len(df)
    return counts


def cmd_export(args) -> int:
    with _store(args) as store:
        store.init_schema()
        counts = export(store, args.out)
    for name, n in counts.items():
        log.info("%s: %d rows", name, n)
    print(", ".join(f"{name} {n}" for name, n in counts.items()))
    return 0


# --------------------------------------------------------------------------- parser


def _common(p: argparse.ArgumentParser, browser: bool = True) -> None:
    """--config/--schema/-v also after the command; SUPPRESS keeps the global value otherwise."""
    p.add_argument("--config", default=argparse.SUPPRESS, help="ini file with a [postgresql] section (DOTA_DB_DSN wins)")
    p.add_argument("--schema", default=argparse.SUPPRESS, type=_schema_arg, help="Postgres schema for the Dota tables")
    p.add_argument("-v", "--verbose", action="store_true", default=argparse.SUPPRESS)
    if browser:
        add_browser_args(p)


def _update_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--pages", type=int, default=3, help="max result pages per cycle (default 3; stops early "
                                                        "when a page has nothing new)")
    p.add_argument("--workers", type=int, default=1, help="parallel browsers for series pages (default 1)")
    p.add_argument("--limit", type=int, default=None, help="at most N series pages per cycle")
    p.add_argument("--ranking-every", type=float, default=24, metavar="HOURS",
                   help="scrape the ranking when the last one is older (default 24; 0 = never)")
    p.add_argument("--retries", type=int, default=2, help="retries per series page (default 2)")
    p.add_argument("--max-attempts", type=int, default=5,
                   help="skip a series after this many failed cycles (default 5)")
    p.add_argument("--enrich", type=int, default=ENRICH_LIMIT, metavar="N",
                   help=f"then fetch OpenDota data for up to N finished games, at most "
                        f"{ENRICH_SECONDS / 60:g} min (default {ENRICH_LIMIT}; 0 = off)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dota-collector", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=None, help="ini file with a [postgresql] section for the Dota "
                                                       "database (DOTA_DB_DSN wins; HLTV's settings are never used)")
    parser.add_argument("--schema", default="dota", type=_schema_arg, help="Postgres schema for the Dota tables (default dota)")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="create the dota schema and its tables")
    _common(p, browser=False)
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("upcoming", help="live and upcoming series from dltv.org/matches")
    p.add_argument("--output", "-o", help="CSV file to write (default: print)")
    p.add_argument("--save", action="store_true", help="also store the listing")
    p.add_argument("--tz", help="time zone for display, e.g. Europe/Berlin (default UTC)")
    p.add_argument("--event", help="only this event (name or slug)")
    p.add_argument("--no-tbd", action="store_true", help="hide series whose teams are not decided")
    _common(p)
    p.set_defaults(func=cmd_upcoming)

    p = sub.add_parser("results", help="finished series from dltv.org/results")
    p.add_argument("--pages", type=int, default=1, help="result pages (days) to read (default 1)")
    p.add_argument("--output", "-o")
    p.add_argument("--save", action="store_true", help="also store the listing")
    p.add_argument("--tz")
    _common(p)
    p.set_defaults(func=cmd_results)

    p = sub.add_parser("series", help="scrape series pages (ids or dltv.org/matches/... URLs)")
    p.add_argument("series", nargs="+", metavar="ID_OR_URL")
    p.add_argument("--save", action="store_true", help="store them")
    p.add_argument("--archive", action="store_true", help="with --save: also keep the gzipped HTML")
    p.add_argument("--json", action="store_true", help="print everything parsed as JSON")
    _common(p)
    p.set_defaults(func=cmd_series)

    p = sub.add_parser("ranking", help="DLTV world ranking")
    p.add_argument("--output", "-o")
    p.add_argument("--save", action="store_true")
    _common(p)
    p.set_defaults(func=cmd_ranking)

    p = sub.add_parser("event", help="an event page (slug or URL)")
    p.add_argument("slug")
    p.add_argument("--save", action="store_true")
    p.add_argument("--json", action="store_true")
    _common(p)
    p.set_defaults(func=cmd_event)

    p = sub.add_parser("team", help="a team page (slug or URL)")
    p.add_argument("slug")
    p.add_argument("--save", action="store_true")
    p.add_argument("--json", action="store_true")
    _common(p)
    p.set_defaults(func=cmd_team)

    p = sub.add_parser("fetch", help="save raw pages to a folder (parser fixtures)")
    p.add_argument("urls", nargs="+")
    p.add_argument("--out", "--dir", "-d", dest="out", default="pages")
    _common(p)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("update", help="one cycle: listings, due series pages, ranking when due")
    _update_args(p)
    _common(p)
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("watch", help="run update in a loop (Ctrl+C / SIGTERM finish the cycle)")
    p.add_argument("--interval", type=float, default=5, help="minutes between cycles (default 5)")
    p.add_argument("--once", action="store_true", help="run one cycle and exit")
    p.add_argument("--duration", type=float, default=None, help="stop after this many minutes")
    _update_args(p)
    _common(p)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("enrich", help="OpenDota lanes / 10-minute numbers / patch for stored games")
    p.add_argument("--limit", type=int, default=60,
                   help="at most N OpenDota requests (default 60; the free tier allows ~60 a minute)")
    _common(p, browser=False)
    p.set_defaults(func=cmd_enrich)

    p = sub.add_parser("early-refill",
                       help="10-minute gold lead / kills for stored games, re-parsed from archived pages (no network)")
    p.add_argument("--limit", type=int, default=None, help="re-parse at most N archived pages (default: all)")
    _common(p, browser=False)
    p.set_defaults(func=cmd_early_refill)

    p = sub.add_parser("backfill-players",
                       help="store every series of the last year for every active player (resumable)")
    p.add_argument("--days", type=int, default=365, help="walk each player's history this far back (default 365)")
    p.add_argument("--active-days", type=int, default=60,
                   help="active: played a stored series this recently, or on the PrizePicks board (default 60)")
    p.add_argument("--shard", default=(0, 1), type=_shard_arg, metavar="I/N",
                   help="this run's share of players and series, e.g. 0/2 and 1/2 in parallel (default 0/1)")
    p.add_argument("--max-minutes", type=float, default=300, help="time budget of the whole run (default 300)")
    p.add_argument("--max-players", type=int, default=None, help="walk at most N players this run")
    p.add_argument("--max-series", type=int, default=None, help="scrape at most N series pages this run")
    p.add_argument("--enrich", type=int, default=0, metavar="N",
                   help="then OpenDota data, at most N requests per UTC day for all backfill runs (default 0 = off)")
    p.add_argument("--refresh-after", type=float, default=7, metavar="DAYS",
                   help="top up a completed player from page 1 after this many days (default 7)")
    p.add_argument("--run-tag", default=None, help="recorded with the outcome (see backfill-status --run-tag)")
    _common(p)
    p.set_defaults(func=cmd_backfill_players)

    p = sub.add_parser("backfill-status", help="progress of the one-year player backfill")
    p.add_argument("--active-days", type=int, default=60)
    p.add_argument("--run-tag", default=None,
                   help="also report the shards of this backfill run; exit 1 when none of them succeeded")
    p.add_argument("--shards", type=int, default=2, help="with --run-tag: how many shards ran (default 2)")
    _common(p, browser=False)
    p.set_defaults(func=cmd_backfill_status)

    p = sub.add_parser("check", help="health report of the stored data (exit 1 on any error)")
    p.add_argument("--markdown", metavar="FILE", help="also write the report as Markdown")
    p.add_argument("--stale-hours", type=float, default=6,
                   help="the last successful cycle / listing may be this old (default 6)")
    p.add_argument("--max-attempts", type=int, default=5,
                   help="as for update: series failing this often count as given up (default 5)")
    p.add_argument("--backlog", type=int, default=50,
                   help="warn when more series pages than this are due (default 50)")
    _common(p, browser=False)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("export", help="write the stored data as CSV files")
    p.add_argument("--out", "--dir", "-d", dest="out", required=True, help="folder for the CSVs")
    _common(p, browser=False)
    p.set_defaults(func=cmd_export)
    return parser


def _schema_arg(value: str) -> str:
    """Reject public / pg_* / malformed names as a usage error, before any connection."""
    from .store import _check_schema

    try:
        _check_schema(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return value


def _shard_arg(value: str) -> tuple[int, int]:
    from .backfill import parse_shard

    try:
        return parse_shard(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        return args.func(args)
    except BlockedError as e:
        log.error("%s - %s", e, BLOCKED_HINT)
    except ConfigError as e:
        log.error("%s", e)
    except dltv.ParseError as e:
        log.error("unexpected page: %s", e)
    except ImportError as e:
        log.error("%s - install the backend's package (see dota/COLLECTOR.md, 'Browser')", e)
    except OSError as e:  # connection refused, DNS, missing files
        log.error("%s", e)
    except Exception as e:
        if type(e).__module__.startswith("psycopg2"):
            log.error("database error: %s", str(e).strip())
        else:
            raise
    return 2


if __name__ == "__main__":
    sys.exit(main())
