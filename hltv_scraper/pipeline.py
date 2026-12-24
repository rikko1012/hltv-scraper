"""Scraping workflows: rankings -> results -> match pages -> database."""

from __future__ import annotations

import json
import logging
import threading
import time
import re
from datetime import date, datetime, timedelta, timezone
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .browser import BlockedError, Fetcher, NoBrowserError, NotFoundError, SkippedError
from .models import MapScore, Match, RankedTeam, Result, UpcomingMatch
from .parsers import parse_events, parse_match, parse_rankings, parse_results, parse_upcoming
from .parsers.common import match_id_from_url
from .parsers.weapons import WeaponsParseError, parse_weapons
from .parsers import MAPSTATS_VERSIONS, parse_economy, parse_mapstats_detail
from .parsers.mapchances import parse_map_chances
from .validate import ERROR, RETRY, validate_match

log = logging.getLogger(__name__)

RANKINGS_URL = "https://www.hltv.org/valve-ranking/teams/"
RESULTS_URL = "https://www.hltv.org/results"
RESULTS_PER_PAGE = 100
MATCHES_URL = "https://www.hltv.org/matches"
EVENTS_URL = "https://www.hltv.org/events"


def results_url(page: int, start: date | None = None, end: date | None = None) -> str:
    params = []
    if start:
        params.append(f"startDate={start:%Y-%m-%d}")
    if end:
        params.append(f"endDate={end:%Y-%m-%d}")
    if page:
        params.append(f"offset={page * RESULTS_PER_PAGE}")
    return RESULTS_URL + ("?" + "&".join(params) if params else "")


def parse_match_id(url: str) -> int:
    match_id = match_id_from_url(url)
    if match_id is None:
        raise ValueError(f"not an HLTV match URL: {url}")
    return match_id


def scrape_rankings(fetcher: Fetcher) -> list[RankedTeam]:
    teams = parse_rankings(fetcher.get(RANKINGS_URL, wait_for=".ranked-team, .bg-holder"))
    if not teams:
        raise RuntimeError("no teams found on the rankings page - has the HLTV layout changed?")
    return teams


def scrape_upcoming(fetcher: Fetcher, save_html: str | None = None) -> list[UpcomingMatch]:
    html = fetcher.get(MATCHES_URL, wait_for='a[href*="/matches/"]')
    if save_html:
        with open(save_html, "w", encoding="utf-8") as f:
            f.write(html)
    matches = parse_upcoming(html)
    if not matches:
        raise RuntimeError("no matches found on hltv.org/matches - has the HLTV layout changed?")
    return matches


def scrape_results_page(fetcher: Fetcher, page: int, start: date | None = None, end: date | None = None) -> list[Result]:
    return parse_results(fetcher.get(results_url(page, start, end), wait_for=".result-con"))


def scrape_match(fetcher: Fetcher, result: Result) -> Match:
    return build_match(fetcher.get(result.url, wait_for=".teamsBox"), result)


def build_match(html: str, result: Result) -> Match:
    match = parse_match(html, result.match_id)
    if not any(s.map == "All" for s in match.scores):
        # Scores are missing in the header for some old/odd matches; use the results list.
        match.scores += [
            MapScore(match.team1.team_id, "All", "total", result.score1),
            MapScore(match.team2.team_id, "All", "total", result.score2),
        ]
    if not match.event:
        match.event = result.event
    return match


def relevant(result: Result, team_names: set[str] | None, known_ids: set[int]) -> bool:
    """A listed result we still need. With no team filter (the default since 2026-10-13) that is
    every match HLTV lists: board players play tier 3/4 and online matches against teams ranked
    201+ or unranked, which a "both teams in the top N" rule dropped. When a filter is set (to
    limit load), a match is kept when either team qualifies. The results listing carries team
    names only, no HLTV team ids."""
    if result.match_id in known_ids or result.is_forfeit:
        return False
    if team_names is None:
        return True
    return result.team1.lower() in team_names or result.team2.lower() in team_names


# Results pages a scan may read (100 matches each, every tier): it goes on to older pages only
# while a page still has matches we have not stored, so a normal scan reads one or two pages and
# a scan after an outage (database down, GitHub skipping schedules) catches up on up to about a
# week of matches instead of losing whatever had dropped off the first page.
CATCH_UP_PAGES = 10

# Queued matches one scan reads, newest first (the queue is ordered by match id, newest on top).
# HLTV lists about 50 matches a day across every tier, so a scan every two hours stays well
# ahead; a history backfill can queue tens of thousands, which its own machines read while the
# scans keep taking the newest matches first instead of getting stuck in the backlog.
SCAN_QUEUE_LIMIT = 150


def collect_results(
    fetcher: Fetcher,
    team_names: set[str] | None,
    known_ids: set[int],
    max_pages: int = 1,
    stop_when_caught_up: bool = True,
    start: date | None = None,
    end: date | None = None,
    record_defaults=None,
) -> list[Result]:
    """Walk the results pages and return new matches between tracked teams.

    ``max_pages=0`` reads until the results run out (full history / date range).
    """
    todo: dict[int, Result] = {}
    page = 0
    while not max_pages or page < max_pages:
        try:
            results = scrape_results_page(fetcher, page, start, end)
        except Exception as e:
            if page == 0:
                raise
            # an older page failing (Cloudflare) must not throw away the newer ones already read;
            # the next scan carries on from there
            log.warning("results page %d failed (%s); keeping the %d matches found so far", page, _short(e), len(todo))
            break
        page += 1
        if not results:
            break
        if record_defaults is not None:
            record_defaults(results)
        new = [r for r in results if relevant(r, team_names, known_ids) and r.match_id not in todo]
        for r in new:
            todo[r.match_id] = r
        already_stored = sum(r.match_id in known_ids for r in results)
        log.info("results page %d: %d results, %d new relevant, %d already known",
                 page - 1, len(results), len(new), already_stored)
        if stop_when_caught_up and already_stored and not new:
            break
    return list(todo.values())


class NotReady(Exception):
    """The page loaded fine but HLTV has not published all data yet."""


@dataclass
class ScrapeReport:
    scraped: list[int] = field(default_factory=list)
    failed: dict[int, str] = field(default_factory=dict)
    waiting: dict[int, str] = field(default_factory=dict)
    issues: dict[int, list] = field(default_factory=dict)


def scrape_matches(
    results: Iterable[Result],
    fetcher_factory: Callable[[], Fetcher],
    on_match: Callable[..., None],
    workers: int = 1,
    retries: int = 3,
    backoff: float = 10.0,
    on_failure: Callable[[int, str], None] | None = None,
    on_waiting: Callable[[int, str], None] | None = None,
) -> ScrapeReport:
    """Scrape, validate and hand over match pages; each worker thread owns one browser.

    * a page that fails to load or parse is retried ``retries`` times with a
      fresh browser and a growing pause, then reported via ``on_failure``;
    * a page whose statistics are not published yet is reported via
      ``on_waiting`` (no in-run retry - they take minutes to appear);
    * otherwise ``on_match(match, html, url, issues)`` stores it.

    All callbacks run in the calling thread, so they may share one database
    connection.
    """
    results = list(results)
    report = ScrapeReport()
    if not results:
        return report

    local = threading.local()
    fetchers: list[Fetcher] = []
    lock = threading.Lock()

    def fresh_fetcher() -> Fetcher:
        fetcher = fetcher_factory().__enter__()
        with lock:
            fetchers.append(fetcher)
        return fetcher

    def drop_fetcher() -> None:
        with lock:
            if local.fetcher in fetchers:
                fetchers.remove(local.fetcher)
        try:
            local.fetcher.__exit__(None, None, None)
        except Exception:
            pass
        local.fetcher = None

    def work(result: Result):
        for attempt in range(retries + 1):
            try:
                if getattr(local, "fetcher", None) is None:
                    local.fetcher = fresh_fetcher()
                html = local.fetcher.get(result.url, wait_for=".teamsBox")
                match = build_match(html, result)
                break
            except Exception as e:
                # Blocked means every backend already retried the challenge (minutes each);
                # trying again right away rarely helps, so leave it for the next run.
                if attempt == retries or isinstance(e, BlockedError):
                    raise
                log.info("%s: %s - retry %d/%d with a fresh browser", result.match_id, e, attempt + 1, retries)
                drop_fetcher()
                time.sleep(backoff * (attempt + 1))
        issues = validate_match(match, today=date.today())
        not_ready = [i for i in issues if i.severity == RETRY]
        if not_ready:
            raise NotReady("; ".join(i.message for i in not_ready))
        return match, html, issues

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(results)))) as pool:
            futures = {pool.submit(work, r): r for r in results}
            for i, future in enumerate(as_completed(futures), 1):
                result = futures[future]
                try:
                    match, html, issues = future.result()
                    on_match(match, html, result.url, issues)
                    report.scraped.append(result.match_id)
                    if issues:
                        report.issues[result.match_id] = issues
                    log.info("[%d/%d] %s %s vs %s%s", i, len(results), match.match_id, match.team1.name,
                             match.team2.name, f" ({len(issues)} issues)" if issues else "")
                except NotReady as e:
                    report.waiting[result.match_id] = str(e)
                    log.info("[%d/%d] %s not ready: %s", i, len(results), result.match_id, e)
                    if on_waiting:
                        on_waiting(result.match_id, str(e))
                except Exception as e:  # keep going; one broken page must not stop the run
                    error = f"{type(e).__name__}: {e}"
                    report.failed[result.match_id] = error
                    log.warning("[%d/%d] %s failed: %s", i, len(results), result.url, e)
                    if on_failure:
                        on_failure(result.match_id, error)
    finally:
        for f in fetchers:
            try:
                f.__exit__(None, None, None)
            except Exception:
                log.debug("error closing browser", exc_info=True)
    return report


HLTV = "https://www.hltv.org"


class KillsMismatch(ValueError):
    """A map-stats page's kills differ from the stored match page."""


REGULATION_ROUNDS = 24  # HLTV's economy page stops at regulation time: overtime rounds are not on it


def economy_url(url: str) -> str:
    """The economy page of a map-stats page: /stats/matches/mapstatsid/ -> /stats/matches/economy/mapstatsid/."""
    return url.replace("/stats/matches/mapstatsid/", "/stats/matches/economy/mapstatsid/", 1)


# Pages HLTV refuses while the rest of the site opens (since 2026-12-21 its map-stats pages, behind a check the scans do not
# pass). They are asked for once, by the browser in use, and then left alone: after ``REFUSED_LIMIT`` refusals in a row
# for 2 hours, then 4, 8 and at most 12, across scans (the count is in the database: every scan is a new process). The first
# page that opens ends it, and every page that waited is due at once.
REFUSED_LIMIT = 2
REFUSED_PAUSE_H = (2, 4, 8, 12)


class Refusals:
    """How often in a row HLTV refused one kind of page (overview / economy / weapons), and until when it is left alone."""

    def __init__(self, db, kind: str, limit: int = REFUSED_LIMIT, now: Callable[[], datetime] | None = None):
        self.db, self.kind, self.limit = db, kind, limit
        self.now = now or (lambda: datetime.now(timezone.utc))
        try:
            state = json.loads(db.get_state(f"refused:{kind}") or "{}")
            self.count = int(state.get("refused") or 0)
            self.since = state.get("since")
            self.until = datetime.fromisoformat(state["until"]) if state.get("until") else None
        except (ValueError, TypeError, AttributeError):
            self.count, self.since, self.until = 0, None, None

    @property
    def paused(self) -> bool:
        return self.until is not None and self.now() < self.until

    def _save(self) -> None:
        self.db.set_state(f"refused:{self.kind}", json.dumps({
            "refused": self.count, "since": self.since, "until": self.until.isoformat() if self.until else None}))

    def refused(self) -> None:
        now = self.now()
        self.count += 1
        self.since = self.since or now.isoformat()
        step = self.count - self.limit
        self.until = now + timedelta(hours=REFUSED_PAUSE_H[min(step, len(REFUSED_PAUSE_H) - 1)]) if step >= 0 else None
        self._save()

    def opened(self) -> None:
        if not self.count:
            return
        log.info("%s: HLTV opens these pages again (refused %d times in a row since %s)", self.kind, self.count, self.since)
        self.count, self.since, self.until = 0, None, None
        self._save()
        self.db.release_refused(self.kind)

    def __str__(self) -> str:
        return (f"refused {self.count} times in a row since {(self.since or '')[:16]}"
                + (f", next try after {self.until:%Y-%m-%d %H:%M} UTC" if self.until else ""))


def is_refusal(e) -> bool:
    """HLTV answered this page with its check or a refusal. Not: a missing page, a scan blocked everywhere, a browser
    of ours that did not start."""
    return isinstance(e, BlockedError) and not isinstance(e, (NotFoundError, SkippedError, NoBrowserError))


def _gently(fetcher, url: str, wait_for: str, tries: int = 1) -> str:
    """One load of a page HLTV may refuse (see FallbackFetcher.get_gently)."""
    if hasattr(fetcher, "get_gently"):
        return fetcher.get_gently(url, wait_for, tries)
    return fetcher.get(url, wait_for=wait_for)


def _stamp_unchanged(db, kind: str) -> None:
    """Before reading pages: pages the new overview parser would read the same need no new read, and
    pages already read are not counted as failing."""
    if kind == "overview" and (marked := db.stamp_regulation_overview()):
        log.info("overview parser %d: %d regulation maps need no new read", MAPSTATS_VERSIONS[kind], marked)
    if cleared := db.clear_stale_failures(kind):
        log.info("%s: %d failure rows of pages already read cleared", kind, cleared)


def scrape_mapstats(db, fetcher_factory: Callable[[], Fetcher], kind: str = "overview", limit: int = 400,
                    days: int | None = None, give_up_after: int = 3, max_seconds: float = 600,
                    clock: Callable[[], float] = time.monotonic, oldest_first: bool = False,
                    shard: tuple[int, int] | None = None, workers: int = 1) -> tuple[int, int]:
    """Map-stats pages of every stored match (or the last ``days``), newest first; older matches
    fill in over the following scans: up to ``limit`` pages and ``max_seconds`` per call, so a
    scan stays short. A page that fails is retried on later scans (waiting longer each time, at
    most a day) - never dropped.

    ``overview``: the scoreboard (kills with headshots, opening kills, assists, traded deaths,
    multi-kills, clutches, KAST, ADR, swing, rating, per side) and the round history. Only stored
    when its kills match the match page exactly (same 10 players, same kills), so a half-loaded
    or changed page never writes wrong numbers; a mismatch queues the match page to be read
    again. ``economy``: each team's round start equipment per round; only stored when its rounds
    add up to the map's score. Stops early after ``give_up_after`` failures in a row. A page HLTV
    refuses is asked for once, and all of them are then left alone for hours (see ``Refusals``).
    ``workers`` browsers download pages side by side (a history backfill); checking and saving
    stay one page at a time, in order. Returns (stored, failed).
    """
    _stamp_unchanged(db, kind)
    todo = db.mapstats_todo(kind, limit=100_000, days=days, oldest_first=oldest_first, shard=shard)
    def record(stored=0, failed=0, refused=0, stopped=None):
        waiting = len(todo) - stored - failed
        if shard is None and not days and not oldest_first:
            db.set_state("map-scan:" + kind, json.dumps({
                "checked": datetime.now(timezone.utc).isoformat(), "stored": stored,
                "failed": failed, "refused": refused, "unread": waiting, "reason": stopped,
            }))
        log.info("%s: %d maps stored, %d failed, %d of them refused, %d unread (%s)",
                 kind, stored, failed, refused, waiting, stopped or "finished")

    if not todo:
        record()
        return 0, 0
    gate = Refusals(db, kind)
    # the economy page of a map lies behind the same door: one question is enough for both
    for g in (gate,) if kind == "overview" else (Refusals(db, "overview"), gate):
        if g.paused:
            record(stopped="cooldown")
            log.warning("%s: %d map-stats pages wait, left alone: HLTV %s", kind, len(todo), g)
            return 0, 0
    log.info("%s: %d map-stats pages ready to read; reading up to %d", kind, len(todo), limit)
    if gate.count:      # another page each time: one page that never opens must not stand for all of them
        first = gate.count % len(todo)
        todo = [todo[first], *todo[:first], *todo[first + 1:]]
    stopped = "limit" if len(todo) > limit else None
    stored = failed = streak = 0
    refused: list[tuple[int, str]] = []
    opened = False
    deadline = clock() + max_seconds
    workers = max(1, workers)
    page_url = (lambda u: u) if kind == "overview" else economy_url
    wait_for = ".stats-table" if kind == "overview" else ".equipment-categories"
    with _FetcherPool(fetcher_factory, workers) as pool:
        start, stop = 0, False
        while start < min(limit, len(todo)) and not stop:
            if clock() > deadline:
                stopped = "time budget"
                log.info("%s: time budget used - the rest wait for the next scan", kind)
                break
            batch = todo[start:min(limit, start + (1 if gate.count else workers))]      # refused last time: one page asks, not one per browser
            start += len(batch)
            pages = pool.get_all([page_url(u if u.startswith("http") else HLTV + u) for _, _, u, _ in batch], wait_for)
            for (match_id, mapstats_id, url, map_id), page in zip(batch, pages):
                if isinstance(page, (SkippedError, NoBrowserError)):     # HLTV was not asked: nothing to learn about the page
                    stopped = type(page).__name__
                    log.warning("%s: stopping for this scan: %s", kind, _short(page))
                    stop = True
                    break
                if is_refusal(page):
                    failed += 1
                    refused.append((mapstats_id, _short(page)))
                    gate.refused()
                    log.info("%s %s (match %s) refused: %s", kind, mapstats_id, match_id, _short(page))
                    if gate.paused:
                        stopped = "refused"
                        log.warning("%s: %d map-stats pages wait, now left alone: HLTV %s", kind, len(todo) - stored, gate)
                        stop = True
                        break
                    continue
                if not isinstance(page, Exception):
                    opened = True
                    gate.opened()
                try:
                    stored += self_check_and_save(db, kind, match_id, mapstats_id, map_id, page)
                    streak = 0
                except Exception as e:
                    failed += 1
                    streak += 1
                    db.mark_mapstats_failed(mapstats_id, kind, _short(e))
                    log.info("%s %s (match %s) not stored: %s", kind, mapstats_id, match_id, _short(e))
                    if isinstance(e, KillsMismatch) and db.requeue_for_correction(match_id, _short(e)):
                        # HLTV corrected the match after we stored it: the match page is read again
                        # (next queue pass), then this map-stats page is tried again right away
                        log.info("match %s queued to be read again (stats changed on HLTV)", match_id)
                    if streak >= give_up_after:
                        stopped = "failed"
                        log.warning("%s: %d failures in a row - stopping for this cycle", kind, streak)
                        stop = True
                        break
    if opened:      # others opened, so it was this page and not the door: it waits by itself, like any page that failed
        for mapstats_id, why in refused:
            db.mark_mapstats_failed(mapstats_id, kind, why)
    record(stored, failed, len(refused), stopped)
    return stored, failed


class _FetcherPool:
    """``size`` fetchers that download a batch of pages side by side (one page each). Each fetcher
    lives on a thread of its own, from opening to closing: a browser driven through Playwright's
    sync API only works on the thread that started it (2026-10-23: the backup browser failed 474
    pages in a row with "Cannot switch to a different thread" when any free thread used it)."""

    def __init__(self, factory: Callable[[], Fetcher], size: int):
        self.factory, self.size = factory, size
        self.fetchers: list = []
        self.threads: list[ThreadPoolExecutor] = []

    def _run(self, i: int, fn, *args):
        return self.threads[i].submit(fn, *args).result() if self.threads else fn(*args)

    def __enter__(self):
        if self.size > 1:
            self.threads = [ThreadPoolExecutor(1) for _ in range(self.size)]
        for i in range(self.size):
            self.fetchers.append(self._run(i, lambda: self.factory().__enter__()))
        return self

    def __exit__(self, *exc):
        for i, f in enumerate(self.fetchers):
            try:
                self._run(i, f.__exit__, None, None, None)
            except Exception as e:  # closing one browser must not hide the others
                log.debug("closing a fetcher failed: %s", e)
        for t in self.threads:
            t.shutdown(wait=True)

    def get_all(self, urls: list[str], wait_for: str) -> list:
        """The pages in order; a failed download comes back as its exception."""
        def get(i, url):
            try:
                return _gently(self.fetchers[i], url, wait_for)
            except Exception as e:
                return e
        if not self.threads:
            return [get(i, u) for i, u in enumerate(urls)]
        futures = [self.threads[i].submit(get, i, u) for i, u in enumerate(urls)]
        return [f.result() for f in futures]


class RoundsMismatch(ValueError):
    pass


def check_rounds(db, mapstats_id: int, match_id: int, detail) -> None:
    """The round history must add up to the map's final score on the match page (overtime
    included): each team's round wins, so a half-read or changed history is never stored."""
    if not detail.rounds:
        return
    scores = db.map_team_scores(mapstats_id)
    if len(scores) != 2:
        return    # score not on the match page (forfeit, not read yet): nothing to compare with
    team_of = db._team_lookup(db.match_teams(match_id))
    wins: dict = {}
    for r in detail.rounds:
        wins[team_of(r.winner)] = wins.get(team_of(r.winner), 0) + 1
    if any(wins.get(t, 0) != s for t, s in scores.items()) or set(wins) - set(scores):
        raise RoundsMismatch(f"round history {'-'.join(map(str, wins.values()))} does not match the map score "
                             f"{'-'.join(map(str, scores.values()))}")


def self_check_and_save(db, kind: str, match_id: int, mapstats_id: int, map_id: int, page) -> int:
    """Check one downloaded map-stats page against the match page and store it (returns 1), or
    raise: a failed download, kills that differ from the match page (overview), or rounds that
    do not add up to the score (economy)."""
    if isinstance(page, Exception):
        raise page
    html = page
    if kind == "overview":
        detail = parse_mapstats_detail(html)
        kills = db.map_kills(match_id, map_id)
        got = {r.player_id: r.k for r in detail.headshots}
        if not kills or got != kills:
            raise KillsMismatch(f"kills differ from the match page ({len(got)} vs {len(kills)} players)")
        check_rounds(db, mapstats_id, match_id, detail)
        db.save_mapstats_overview(match_id, mapstats_id, detail, html)
    else:
        rows = parse_economy(html)
        rounds = len({r.round for r in rows})
        played = db.map_rounds_played(match_id, map_id)
        overtime = rounds == REGULATION_ROUNDS and played > REGULATION_ROUNDS
        if played and rounds != played and not overtime:
            raise ValueError(f"{rounds} rounds on the economy page, {played} on the match page")
        db.save_economy(match_id, mapstats_id, rows, html)
    return 1


def scrape_headshots(db, fetcher_factory: Callable[[], Fetcher], **kw) -> tuple[int, int]:
    """Headshots come with the map-stats overview page (see ``scrape_mapstats``)."""
    return scrape_mapstats(db, fetcher_factory, "overview", **kw)


def reparse_mapstats(db, kind: str = "overview", max_seconds: float | None = None,
                     clock: Callable[[], float] = time.monotonic) -> tuple[int, int]:
    """Re-read archived map-stats pages stored by an older parser version (no network)."""
    done = failed = 0
    _stamp_unchanged(db, kind)
    deadline = clock() + max_seconds if max_seconds else None
    for match_id, mapstats_id, html in db.archived_mapstats(kind):
        if deadline and clock() > deadline:
            log.info("reparse %s: time budget used - the rest next cycle", kind)
            break
        try:
            if kind == "overview":
                detail = parse_mapstats_detail(html)
                check_rounds(db, mapstats_id, match_id, detail)
                db.save_mapstats_overview(match_id, mapstats_id, detail)
            else:
                db.save_economy(match_id, mapstats_id, parse_economy(html))
            done += 1
        except Exception as e:
            failed += 1
            log.warning("reparse %s %s failed: %s", kind, mapstats_id, _short(e))
    if done or failed:
        log.info("re-read %d archived %s pages with parser version %d, %d failed", done, kind, MAPSTATS_VERSIONS[kind], failed)
    return done, failed


def weapons_url(player_id: int, nickname: str, start: date, end: date) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", nickname.lower()).strip("-") or "player"
    return f"{HLTV}/stats/players/weapon/{player_id}/{slug}?startDate={start}&endDate={end}"


def scrape_weapons(db, fetcher_factory: Callable[[], Fetcher], limit: int = 300, days: int = 90,
                   refresh_days: int = 7, give_up_after: int = 3, max_seconds: float = 900,
                   today: date | None = None, clock: Callable[[], float] = time.monotonic,
                   recent_days: int = 7) -> tuple[int, int]:
    """Kills per weapon (AWP kills above all) over the last ``days`` for players seen in that
    window, from their HLTV weapon stats pages: up to ``limit`` per call and ``max_seconds``
    (so a scan stays short), never-read players first, each refreshed every ``refresh_days``.
    After each player's page, the same page over the last ``recent_days`` (this week: a role change
    shows there first, 2026-12-05); a failed recent page keeps the 90-day read and is logged only.
    Returns (stored, failed)."""
    todo = db.weapons_todo(limit=limit, days=days, refresh_days=refresh_days)
    if not todo:
        return 0, 0
    gate = Refusals(db, "weapons", limit=give_up_after)
    if gate.paused:
        log.warning("weapons: %d player pages wait, left alone: HLTV %s", len(todo), gate)
        return 0, 0
    if gate.count:      # another player each time, as in scrape_mapstats
        first = gate.count % len(todo)
        todo = [todo[first], *todo[:first], *todo[first + 1:]]
    end = today or date.today()
    start = end - timedelta(days=days)
    log.info("weapons: %d player weapon pages to read", len(todo))
    try:   # the last-7-days page only for players who played in it (an idle player's page has no rows to wait for)
        week_ids = db.played_within(recent_days) if recent_days else set()
    except Exception as e:
        log.info("weapons: this week's players not read (%s) - no 7-day pages this scan", _short(e))
        week_ids = set()
    stored = failed = streak = 0
    deadline = clock() + max_seconds
    with fetcher_factory() as fetcher:
        for player_id, nickname in todo:
            if clock() > deadline:
                log.info("weapons: time budget used - the rest wait for the next scan")
                break
            try:
                html = _gently(fetcher, weapons_url(player_id, nickname, start, end), ".stats-row",
                               tries=1 if gate.count else 2)
                gate.opened()
                kills = parse_weapons(html)
                db.save_weapons(player_id, kills, start, end)
                stored += 1
                streak = 0
                if recent_days and player_id in week_ids and clock() <= deadline:
                    read_recent_weapons(db, fetcher, player_id, nickname, end, recent_days)
            except (SkippedError, NoBrowserError) as e:      # HLTV was not asked
                log.warning("weapons: stopping for this scan: %s", _short(e))
                break
            except Exception as e:
                failed += 1
                if is_refusal(e):
                    gate.refused()
                    log.info("weapons for %s (%s) refused: %s", nickname, player_id, _short(e))
                    if gate.paused:
                        log.warning("weapons: %d player pages wait, now left alone: HLTV %s", len(todo) - stored, gate)
                        break
                    continue
                streak += 1
                db.mark_weapons_failed(player_id, _short(e))
                log.info("weapons for %s (%s) not stored: %s", nickname, player_id, _short(e))
                if streak >= give_up_after:
                    log.warning("weapons: %d failures in a row - stopping for this cycle", streak)
                    break
    log.info("weapons: %d players stored, %d failed", stored, failed)
    try:  # how the measured AWP share lines up with Liquipedia's AWPer role (None = no matched page)
        log.info("weapons: AWP share vs Liquipedia AWPer: %s",
                 "; ".join(f"{band} {awper}: {n}" for band, awper, n in db.awp_summary()))
    except Exception as e:
        log.info("weapons: no summary (%s)", _short(e))
    return stored, failed


def read_recent_weapons(db, fetcher, player_id: int, nickname: str, end: date, recent_days: int) -> bool:
    """This week's weapon page (player_weapon_kills_recent). A page with no weapon rows = no kills in the
    window (rows cleared); anything else that fails keeps the stored rows. Never raises."""
    start = end - timedelta(days=recent_days)
    try:
        html = _gently(fetcher, weapons_url(player_id, nickname, start, end), ".stats-row", tries=2)
    except Exception as e:
        log.info("weapons (last %d days) for %s (%s) not read: %s", recent_days, nickname, player_id, _short(e))
        return False
    try:
        kills = parse_weapons(html)
    except WeaponsParseError as e:
        if "no weapon rows" not in str(e):
            log.info("weapons (last %d days) for %s (%s) not stored: %s", recent_days, nickname, player_id, _short(e))
            return False
        kills = {}
    try:
        db.save_weapons_recent(player_id, kills, start, end)
        return True
    except Exception as e:
        log.info("weapons (last %d days) for %s (%s) not saved: %s", recent_days, nickname, player_id, _short(e))
        return False


ROLES_KEY = "roles_refreshed_at"


def refresh_roles(db, client=None, days: int = 90, every_hours: float = 20, force: bool = False) -> int:
    """IGL / AWPer roles from Liquipedia for every player seen in the last ``days``, at most
    once per ``every_hours``. Returns the number of players looked up (0 when not due)."""
    from .sources.liquipedia import LiquipediaClient, same_team

    last = db.get_state(ROLES_KEY)
    now = datetime.now(timezone.utc)
    if not force and last and now - datetime.fromisoformat(last) < timedelta(hours=every_hours):
        return 0
    players = db.recent_players(days=days)
    if not players:
        return 0
    client = client or LiquipediaClient()
    teams = {nick: team for _, nick, team in players}
    found = client.players([nick for _, nick, _ in players], teams=teams)
    rows = [(pid, nick, team, r, r.status == "ok" and same_team(team, r.wiki_team))
            for (pid, nick, team), r in zip(players, found)]
    db.save_roles(rows)
    db.set_state(ROLES_KEY, now.isoformat())
    matched = sum(1 for row in rows if row[4])
    log.info("roles: %d players looked up on Liquipedia, %d matched their team, %d IGLs, %d AWPers",
             len(rows), matched, sum(1 for row in rows if row[4] and "igl" in row[3].roles),
             sum(1 for row in rows if row[4] and "awp" in row[3].roles))
    return len(rows)


def scrape_map_chances(db, fetcher_factory: Callable[[], Fetcher], hours_ahead: float = 48,
                       give_up_after: int = 3, max_seconds: float = 180,
                       clock: Callable[[], float] = time.monotonic) -> tuple[int, int, int]:
    """HLTV's veto simulation ("Map chances" and the likeliest vetoes) for every upcoming match
    with both teams known that starts within ``hours_ahead``, from its match page: refreshed every
    scan for matches starting soon, every few hours for later ones (see ``Database.map_chances_todo``),
    within ``max_seconds`` so a scan stays short. Returns (stored, without a simulation, failed)."""
    todo = db.map_chances_todo(hours_ahead=hours_ahead)
    if not todo:
        return 0, 0, 0
    log.info("map chances: %d upcoming match pages to read", len(todo))
    stored = missing = failed = streak = moved = 0
    deadline = clock() + max_seconds
    with fetcher_factory() as fetcher:
        for match_id, url in todo:
            if clock() > deadline:
                log.info("map chances: time budget used - the rest wait for the next scan")
                break
            try:
                chances = parse_map_chances(fetcher.get(url, wait_for=".teamsBox"), match_id)
                if chances is None:
                    db.mark_map_chances(match_id)
                    missing += 1
                else:
                    moved += db.save_map_chances(chances)
                    stored += 1
                streak = 0
            except Exception as e:
                failed += 1
                streak += 1
                db.mark_map_chances(match_id, _short(e))
                log.info("map chances for match %s not stored: %s", match_id, _short(e))
                if streak >= give_up_after:
                    log.warning("map chances: %d failures in a row - stopping for this cycle", streak)
                    break
    log.info("map chances: %d matches stored (%d map chances changed), %d without a simulation yet, %d failed",
             stored, moved, missing, failed)
    log.info("map chances coverage: %s", ", ".join(f"{k} {v}" for k, v in db.map_chances_coverage().items()))
    return stored, missing, failed


def log_coverage(db) -> None:
    """How complete the map-stats data is, and in plain words when HLTV refuses the pages."""
    coverage = db.mapstats_coverage()
    log.info("mapstats coverage: %s", ", ".join(f"{k} {v}" for k, v in coverage.items()))
    gate = Refusals(db, "overview")
    if gate.count:
        missing = (coverage["maps"] - coverage["maps_with_headshots"]
                   if "maps_with_headshots" in coverage else db.maps_without_headshots())
        log.warning("mapstats refused: %d maps have no headshot count: HLTV %s", missing, gate)


def scrape_extras(db, fetcher_factory: Callable[[], Fetcher]) -> None:
    """Map-stats pages (scoreboard detail, rounds, economy), weapon kills and roles: extra data
    that never fails a pass or cycle; each step has a time budget so a scan stays short."""
    for name, step in (("overview", lambda: scrape_mapstats(db, fetcher_factory, "overview", max_seconds=360)),
                       ("economy", lambda: scrape_mapstats(db, fetcher_factory, "economy", max_seconds=300)),
                       ("mapstats coverage", lambda: log_coverage(db)),
                       ("map chances", lambda: scrape_map_chances(db, fetcher_factory, max_seconds=180)),
                       ("weapons", lambda: scrape_weapons(db, fetcher_factory, max_seconds=360)),
                       ("roles", lambda: refresh_roles(db))):
        try:
            step()
        except Exception as e:
            log.warning("%s failed: %s", name, _short(e))


class Failsafe:
    """Backup data source (the Cito API) for when HLTV cannot be scraped.

    Paced for a small quota: listings (rankings, schedule, results) at most every
    ``every_minutes``, at most ``max_matches`` match backfills per run, and the
    client itself stops at its reserve. Matches stored from it stay queued and
    are replaced by HLTV data once HLTV works again.
    """

    def __init__(self, db, client, every_minutes: float = 240, max_matches: int = 5):
        self.db, self.client = db, client
        self.every = every_minutes * 60
        self.max_matches = max_matches
        self.matches_used = 0

    def due(self, what: str) -> bool:
        last = self.db.get_state(f"failsafe:{what}")
        return last is None or time.time() - float(last) >= self.every

    def listings(self, top: int | None, known: set[int]) -> bool:
        """Refresh rankings, schedule and results from the backup. False when not due / unavailable."""
        from .sources.cito import CitoError

        if not self.due("listings") or not self.client.has_budget:
            log.warning("HLTV unreachable; failsafe listings not due yet (paced to save quota)")
            return False
        # each part on its own, so one failing endpoint does not lose the others
        names, ok = None, False
        try:
            rankings = self.client.rankings(limit=max(top or 0, 100))
            self.db.save_rankings(rankings)
            names = {t.name.lower() for t in rankings if t.rank <= top} if top else None
            ok = True
        except (CitoError, KeyError, TypeError) as e:
            log.error("failsafe rankings failed: %s", e)
        try:
            self.db.save_upcoming(self.client.upcoming())
            ok = True
        except (CitoError, KeyError, TypeError) as e:
            log.error("failsafe schedule failed: %s", e)
        if names is not None or not top:
            try:
                found = [r for r in self.client.results() if relevant(r, names, known)]
                log.warning("HLTV unreachable - used the failsafe API: %d new results queued "
                            "(%s requests left this month)", self.db.enqueue(found), self.client.monthly_remaining)
                ok = True
            except (CitoError, KeyError, TypeError) as e:
                log.error("failsafe results failed: %s", e)
        if ok:
            self.db.set_state("failsafe:listings", str(time.time()))
        return ok

    def match(self, match_id: int) -> bool:
        """Store one match from the backup. False when not possible."""
        from .sources.cito import CitoError

        if self.matches_used >= self.max_matches or not self.client.has_budget:
            return False
        self.matches_used += 1
        try:
            match = self.client.match(match_id)
        except (CitoError, KeyError, TypeError, ValueError, AttributeError) as e:  # unexpected response shape
            log.warning("failsafe API could not provide match %s: %s", match_id, e)
            return False
        issues = validate_match(match, today=date.today())
        if any(i.severity in (RETRY, ERROR) for i in issues):
            # not complete there either (2026-10-14: every player row without kills, deaths or
            # rating): the match waits for HLTV instead of handing the graders a match with no kills
            log.warning("failsafe API data for match %s is incomplete - waiting for HLTV", match_id)
            return False
        self.db.save_match(match, issues=issues, source="cito")
        log.warning("match %s stored from the failsafe API (will be replaced by HLTV data later)", match_id)
        return True


def _on_failure(db, failsafe: Failsafe | None):
    def on_failure(match_id: int, error: str) -> None:
        if db.match_source(match_id) == "cito":
            db.mark_fallback(match_id, error)  # already have backup data; retry HLTV later
        elif failsafe is not None and failsafe.match(match_id):
            pass
        else:
            db.mark_failed(match_id, error)
    return on_failure


def _store(db):
    def on_match(match, html, url, issues):
        db.save_match(match, html, url, issues)
    return on_match


def scrape_queue(db, fetcher_factory, workers=2, retries=3, backoff=10.0, max_attempts=5, limit=None,
                 wait_minutes: float = 10, failsafe: Failsafe | None = None,
                 shard: tuple[int, int] | None = None) -> ScrapeReport:
    """Scrape everything due in the queue: new matches, retries and matches waiting for stats."""
    todo = db.pending(max_attempts=max_attempts, limit=limit, **({"shard": shard} if shard else {}))
    if todo:
        log.info("%d matches to scrape (new, retries and waiting for stats)", len(todo))
    return scrape_matches(
        todo, fetcher_factory, _store(db), workers, retries=retries, backoff=backoff,
        on_failure=_on_failure(db, failsafe), on_waiting=lambda mid, why: db.mark_waiting(mid, why, wait_minutes),
    )


def update(
    db,
    fetcher_factory: Callable[[], Fetcher],
    top: int | None = 100,
    max_pages: int = 1,
    workers: int = 2,
    stop_when_caught_up: bool = True,
    start: date | None = None,
    end: date | None = None,
    retries: int = 3,
    backoff: float = 10.0,
    max_attempts: int = 5,
    limit: int | None = None,
    upcoming: bool = True,
    failsafe: Failsafe | None = None,
    scrape: bool = True,
) -> ScrapeReport:
    """One full pass: rankings, upcoming schedule, results -> queue -> match pages.

    New results are queued first, then everything due in the queue (including
    failures, matches waiting for stats and leftovers from interrupted runs)
    is scraped. Matches extracted by an older parser are re-extracted from
    the archive.
    """
    reparse_outdated(db)
    revalidate(db)
    try:
        with fetcher_factory() as fetcher:
            rankings = scrape_rankings(fetcher)
            db.save_rankings(rankings)
            log.info("saved %d ranked teams", len(rankings))
            if upcoming:
                refresh_upcoming(db, fetcher)
                try:
                    refresh_events(db, fetcher)
                except Exception as e:      # the event list never blocks a run
                    log.warning("events (hltv.org/events) failed: %s", _short(e))

            team_names = {t.name.lower() for t in rankings if t.rank <= top} if top else None
            known = db.known_match_ids() | db.queued_match_ids()
            found = collect_results(fetcher, team_names, known, max_pages, stop_when_caught_up, start, end,
                                    record_defaults=lambda rows: _remember(db, rows, results=True))
            log.info("queued %d new matches", db.enqueue(found))
    except Exception:
        if failsafe is None or not failsafe.listings(top, db.known_match_ids() | db.queued_match_ids()):
            raise
        log.exception("HLTV listings failed; continued with the failsafe API")

    if not scrape:  # listing only (e.g. before sharded parallel scraping)
        return ScrapeReport()
    report = scrape_queue(db, fetcher_factory, workers, retries, backoff, max_attempts, limit, failsafe=failsafe)
    log.info("done: %d scraped, %d waiting for stats, %d failed",
             len(report.scraped), len(report.waiting), len(report.failed))
    scrape_extras(db, fetcher_factory)
    return report


def _short(e: Exception) -> str:
    return f"{type(e).__name__}: {e}"[:300]


def _stored_top_names(db, top: int) -> set[str] | None:
    """Top-N team names from the last stored rankings (when HLTV rankings fail)."""
    try:
        names = {str(n).lower() for n in db.latest_ranking(top)["name"]}
    except Exception:
        return None
    return names or None


def refresh_events(db, fetcher: Fetcher) -> int:
    """hltv.org/events -> events (LAN / online for every listed event). Returns how many."""
    html = fetcher.get(EVENTS_URL, wait_for='a[href*="/events/"]')
    events = parse_events(html)
    if not events:
        raise RuntimeError("no events found on hltv.org/events - has the HLTV layout changed?")
    db.save_events(events)
    log.info("events: %d (%d LAN, %d online)", len(events), sum(e.lan is True for e in events),
             sum(e.lan is False for e in events))
    return len(events)


def _remember(db, rows, results=False):
    """A ledger failure must never prevent the normal scan from publishing."""
    if not hasattr(db, "con"):
        return
    try:
        from .hs_fixtures import remember, mark_defaults
        (mark_defaults if results else remember)(db, rows)
    except Exception:
        log.exception("Could not retain HLTV fixture identities for headshot reconciliation")


def refresh_upcoming(db, fetcher: Fetcher) -> list[UpcomingMatch]:
    matches = scrape_upcoming(fetcher)
    db.save_upcoming(matches)
    _remember(db, matches)
    log.info("upcoming: %d matches, %d live", len(matches), sum(m.live for m in matches))
    return matches


def revalidate(db) -> int:
    """Re-check stored matches that have open issues against the current rules,
    so flags clear themselves when a rule is corrected. Returns how many cleared."""
    cleared = 0
    for match_id in db.flagged_match_ids():
        issues = validate_match(db.load_match(match_id))
        db.replace_issues(match_id, issues)
        cleared += not issues
    if cleared:
        log.info("re-validation cleared the issues of %d matches", cleared)
    return cleared


def reparse_outdated(db, max_seconds: float = 360) -> ScrapeReport | None:
    """Re-extract matches stored by an older parser, up to ``max_seconds`` per cycle (the rest
    follow on the next cycles), then archived map-stats pages the same way."""
    for kind in ("overview", "economy"):
        try:
            reparse_mapstats(db, kind, max_seconds=max_seconds / 4)
        except Exception as e:
            log.warning("reparse %s failed: %s", kind, _short(e))
    ids = db.outdated_match_ids()
    if not ids:
        return None
    log.info("re-extracting %d matches parsed by an older parser version", len(ids))
    return reparse(db, ids, max_seconds=max_seconds)


def reparse(db, match_ids: list[int] | None = None, max_seconds: float | None = None,
            clock: Callable[[], float] = time.monotonic) -> ScrapeReport:
    """Re-extract every archived match page into the database (no network)."""
    report = ScrapeReport()
    deadline = clock() + max_seconds if max_seconds else None
    for match_id, url, html in db.raw_pages(match_ids):
        if deadline and clock() > deadline:
            log.info("reparse: time budget used - the rest next cycle")
            break
        result = Result(match_id, "", 0, "", 0, "", url)
        try:
            match = build_match(html, result)
            db.save_match(match, issues=validate_match(match))
            report.scraped.append(match_id)
        except Exception as e:
            report.failed[match_id] = f"{type(e).__name__}: {e}"
            log.warning("reparse %s failed: %s", match_id, e)
    log.info("reparsed %d pages, %d failed", len(report.scraped), len(report.failed))
    return report


def watch(
    db,
    fetcher_factory: Callable[[], Fetcher],
    interval: float = 300,
    cycles: int | None = None,
    duration: float | None = None,
    top: int | None = 100,
    workers: int = 1,
    rankings_every: float = 6 * 3600,
    wait_minutes: float = 5,
    max_attempts: int = 5,
    stop: threading.Event | None = None,
    sleep: Callable[[float], None] = time.sleep,
    failsafe: Failsafe | None = None,
) -> tuple[int, int]:
    """Continuously follow HLTV: live/upcoming schedule, finished matches, stats.

    Every ``interval`` seconds:
      1. refresh hltv.org/matches (upcoming + live) into ``upcoming_matches``;
      2. queue matches that were live last cycle and are no longer (just finished);
      3. read the newest results page and queue new relevant results;
      4. scrape everything due in the queue - finished matches whose stats are
         not out yet are re-checked every ``wait_minutes``.
    Rankings refresh every ``rankings_every`` seconds. Returns the number of
    cycles that ran and how many of them failed.
    """
    stop = stop or threading.Event()
    started = time.monotonic()
    last_rankings = float("-inf")
    last_events = float("-inf")
    team_names: set[str] | None = None
    live_before: dict[int, UpcomingMatch] = {}
    done = failed = 0

    reparse_outdated(db)
    revalidate(db)
    while not stop.is_set():
        cycle_start = time.monotonic()
        if failsafe is not None:
            failsafe.matches_used = 0
        try:
            # Each listing step runs on its own: a page Cloudflare blocks this time
            # (say the schedule) must not stop results and stats from coming in.
            broken: list[str] = []
            try:
                with fetcher_factory() as fetcher:
                    if cycle_start - last_rankings >= rankings_every:
                        try:
                            rankings = scrape_rankings(fetcher)
                            db.save_rankings(rankings)
                            team_names = {t.name.lower() for t in rankings if t.rank <= top} if top else None
                            last_rankings = cycle_start
                        except Exception as e:
                            broken.append("rankings")
                            log.warning("rankings failed this cycle: %s", _short(e))
                            if top and team_names is None:
                                team_names = _stored_top_names(db, top)

                    if cycle_start - last_events >= 3600:   # the event list: hourly is plenty
                        try:
                            refresh_events(db, fetcher)
                            last_events = cycle_start
                        except Exception as e:
                            broken.append("events")
                            log.warning("events (hltv.org/events) failed this cycle: %s", _short(e))
                    finished: list[UpcomingMatch] = []
                    try:
                        upcoming = refresh_upcoming(db, fetcher)
                        live_now = {m.match_id: m for m in upcoming if m.live}
                        listed = {m.match_id for m in upcoming}
                        finished = [m for mid, m in live_before.items() if mid not in listed]
                        live_before = live_now
                    except Exception as e:
                        broken.append("schedule")
                        log.warning("schedule (hltv.org/matches) failed this cycle: %s", _short(e))

                    if top and team_names is None:
                        broken.append("results")
                        log.warning("no top-%d team list yet; skipping results this cycle", top)
                    else:
                        try:
                            known = db.known_match_ids() | db.queued_match_ids()
                            just_finished = [
                                Result(m.match_id, m.team1, 0, m.team2, 0, m.event, m.url, m.format)
                                for m in finished
                                if m.match_id not in known
                                and (team_names is None or {m.team1.lower(), m.team2.lower()} & team_names)
                            ]
                            if just_finished:
                                log.info("%d live matches just finished", db.enqueue(just_finished))
                            found = collect_results(fetcher, team_names,
                                                    known | {r.match_id for r in just_finished},
                                                    max_pages=CATCH_UP_PAGES,
                                                    record_defaults=lambda rows: _remember(db, rows, results=True))
                            if found:
                                log.info("queued %d new results", db.enqueue(found))
                        except Exception as e:
                            broken.append("results")
                            log.warning("results failed this cycle: %s", _short(e))
            except Exception as e:  # no browser backend could start / get through at all
                broken = ["rankings", "schedule", "results"]
                log.warning("HLTV unreachable this cycle: %s", _short(e))

            listings_down = None
            if broken:
                covered = failsafe is not None and failsafe.listings(
                    top, db.known_match_ids() | db.queued_match_ids())
                if covered:
                    log.warning("HLTV %s failed; used the failsafe API", "/".join(broken))
                elif "results" in broken and "schedule" in broken:
                    listings_down = f"HLTV listings failed this cycle ({', '.join(broken)})"
                else:  # partial: logged; the stale_* health checks alert if it keeps happening
                    log.warning("HLTV %s failed this cycle; will retry next cycle", "/".join(broken))

            if "schedule" not in broken and "results" not in broken and hasattr(db, "con"):
                try:
                    from .hs_fixtures import resume_live
                    resumed = resume_live(db)
                    if resumed:
                        log.info("queued %d previously live HLTV fixtures from earlier scans", resumed)
                except Exception:
                    log.exception("Could not resume previously live matches")
            report = scrape_queue(db, fetcher_factory, workers, max_attempts=max_attempts,
                                  wait_minutes=wait_minutes, failsafe=failsafe, limit=SCAN_QUEUE_LIMIT)
            scrape_extras(db, fetcher_factory)
            if report.failed and not report.scraped and failsafe is None:
                raise RuntimeError(f"every match page failed this cycle ({len(report.failed)})")
            if listings_down:
                raise RuntimeError(listings_down)
        except Exception:
            failed += 1
            log.exception("watch cycle failed; trying again next cycle")
        done += 1

        if cycles is not None and done >= cycles:
            break
        if duration is not None and time.monotonic() - started + interval > duration:
            break
        remaining = interval - (time.monotonic() - cycle_start)
        if remaining > 0:
            if sleep is time.sleep:
                stop.wait(remaining)
            else:
                sleep(remaining)
    return done, failed
