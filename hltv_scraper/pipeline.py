"""Scraping workflows: rankings -> results -> match pages -> database."""

from __future__ import annotations

import logging
import threading
import time
from datetime import date
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

from .browser import Fetcher
from .models import MapScore, Match, RankedTeam, Result, UpcomingMatch
from .parsers import parse_match, parse_rankings, parse_results, parse_upcoming
from .parsers.common import match_id_from_url
from .validate import RETRY, validate_match

log = logging.getLogger(__name__)

RANKINGS_URL = "https://www.hltv.org/valve-ranking/teams/"
RESULTS_URL = "https://www.hltv.org/results"
RESULTS_PER_PAGE = 100
MATCHES_URL = "https://www.hltv.org/matches"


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
    if result.match_id in known_ids or result.is_forfeit:
        return False
    if team_names is None:
        return True
    return result.team1.lower() in team_names and result.team2.lower() in team_names


def collect_results(
    fetcher: Fetcher,
    team_names: set[str] | None,
    known_ids: set[int],
    max_pages: int = 1,
    stop_when_caught_up: bool = True,
    start: date | None = None,
    end: date | None = None,
) -> list[Result]:
    """Walk the results pages and return new matches between tracked teams.

    ``max_pages=0`` reads until the results run out (full history / date range).
    """
    todo: dict[int, Result] = {}
    page = 0
    while not max_pages or page < max_pages:
        results = scrape_results_page(fetcher, page, start, end)
        page += 1
        if not results:
            break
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
                if attempt == retries:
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


def _store(db):
    def on_match(match, html, url, issues):
        db.save_match(match, html, url, issues)
    return on_match


def scrape_queue(db, fetcher_factory, workers=2, retries=3, backoff=10.0, max_attempts=5, limit=None,
                 wait_minutes: float = 10) -> ScrapeReport:
    """Scrape everything due in the queue: new matches, retries and matches waiting for stats."""
    todo = db.pending(max_attempts=max_attempts, limit=limit)
    if todo:
        log.info("%d matches to scrape (new, retries and waiting for stats)", len(todo))
    return scrape_matches(
        todo, fetcher_factory, _store(db), workers, retries=retries, backoff=backoff,
        on_failure=db.mark_failed, on_waiting=lambda mid, why: db.mark_waiting(mid, why, wait_minutes),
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
) -> ScrapeReport:
    """One full pass: rankings, upcoming schedule, results -> queue -> match pages.

    New results are queued first, then everything due in the queue (including
    failures, matches waiting for stats and leftovers from interrupted runs)
    is scraped. Matches extracted by an older parser are re-extracted from
    the archive.
    """
    reparse_outdated(db)
    revalidate(db)
    with fetcher_factory() as fetcher:
        rankings = scrape_rankings(fetcher)
        db.save_rankings(rankings)
        log.info("saved %d ranked teams", len(rankings))
        if upcoming:
            refresh_upcoming(db, fetcher)

        team_names = {t.name.lower() for t in rankings if t.rank <= top} if top else None
        known = db.known_match_ids() | db.queued_match_ids()
        found = collect_results(fetcher, team_names, known, max_pages, stop_when_caught_up, start, end)
        log.info("queued %d new matches", db.enqueue(found))

    report = scrape_queue(db, fetcher_factory, workers, retries, backoff, max_attempts, limit)
    log.info("done: %d scraped, %d waiting for stats, %d failed",
             len(report.scraped), len(report.waiting), len(report.failed))
    return report


def refresh_upcoming(db, fetcher: Fetcher) -> list[UpcomingMatch]:
    matches = scrape_upcoming(fetcher)
    db.save_upcoming(matches)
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


def reparse_outdated(db) -> ScrapeReport | None:
    ids = db.outdated_match_ids()
    if not ids:
        return None
    log.info("re-extracting %d matches parsed by an older parser version", len(ids))
    return reparse(db, ids)


def reparse(db, match_ids: list[int] | None = None) -> ScrapeReport:
    """Re-extract every archived match page into the database (no network)."""
    report = ScrapeReport()
    for match_id, url, html in db.raw_pages(match_ids):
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
    team_names: set[str] | None = None
    live_before: dict[int, UpcomingMatch] = {}
    done = failed = 0

    reparse_outdated(db)
    revalidate(db)
    while not stop.is_set():
        cycle_start = time.monotonic()
        try:
            with fetcher_factory() as fetcher:
                if cycle_start - last_rankings >= rankings_every:
                    rankings = scrape_rankings(fetcher)
                    db.save_rankings(rankings)
                    team_names = {t.name.lower() for t in rankings if t.rank <= top} if top else None
                    last_rankings = cycle_start

                upcoming = refresh_upcoming(db, fetcher)
                live_now = {m.match_id: m for m in upcoming if m.live}
                listed = {m.match_id for m in upcoming}
                finished = [m for mid, m in live_before.items() if mid not in listed]
                live_before = live_now

                known = db.known_match_ids() | db.queued_match_ids()
                just_finished = [
                    Result(m.match_id, m.team1, 0, m.team2, 0, m.event, m.url, m.format)
                    for m in finished
                    if m.match_id not in known
                    and (team_names is None or {m.team1.lower(), m.team2.lower()} <= team_names)
                ]
                if just_finished:
                    log.info("%d live matches just finished", db.enqueue(just_finished))
                found = collect_results(fetcher, team_names, known | {r.match_id for r in just_finished},
                                        max_pages=1)
                if found:
                    log.info("queued %d new results", db.enqueue(found))

            scrape_queue(db, fetcher_factory, workers, max_attempts=max_attempts, wait_minutes=wait_minutes)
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
