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


@dataclass
class ScrapeReport:
    scraped: list[int] = field(default_factory=list)
    failed: dict[int, str] = field(default_factory=dict)


def scrape_matches(
    results: Iterable[Result],
    fetcher_factory: Callable[[], Fetcher],
    on_match: Callable[[Match, str, str], None],
    workers: int = 1,
    retries: int = 3,
    backoff: float = 10.0,
    on_failure: Callable[[int, str], None] | None = None,
) -> ScrapeReport:
    """Scrape match pages in parallel; each worker thread owns one browser.

    A failed page is retried ``retries`` times with a fresh browser and a
    growing pause. ``on_match(match, html, url)`` and ``on_failure(match_id,
    error)`` are called from the calling thread only, so they may use a
    database connection that is not thread-safe.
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

    def work(result: Result) -> tuple[Match, str]:
        for attempt in range(retries + 1):
            try:
                if getattr(local, "fetcher", None) is None:
                    local.fetcher = fresh_fetcher()
                html = local.fetcher.get(result.url, wait_for=".teamsBox")
                return build_match(html, result), html
            except Exception as e:
                if attempt == retries:
                    raise
                log.info("%s: %s - retry %d/%d with a fresh browser", result.match_id, e, attempt + 1, retries)
                with lock:
                    if local.fetcher in fetchers:
                        fetchers.remove(local.fetcher)
                try:
                    local.fetcher.__exit__(None, None, None)
                except Exception:
                    pass
                local.fetcher = None
                time.sleep(backoff * (attempt + 1))
        raise AssertionError("unreachable")

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(results)))) as pool:
            futures = {pool.submit(work, r): r for r in results}
            for i, future in enumerate(as_completed(futures), 1):
                result = futures[future]
                try:
                    match, html = future.result()
                    on_match(match, html, result.url)
                    report.scraped.append(result.match_id)
                    log.info("[%d/%d] %s %s vs %s", i, len(results), match.match_id, match.team1.name, match.team2.name)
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
) -> ScrapeReport:
    """Incremental update: rankings -> results -> queue -> match pages -> database.

    New results are queued first, then everything still pending in the queue
    (including failures and leftovers from interrupted runs, up to
    ``max_attempts`` runs each) is scraped.
    """
    with fetcher_factory() as fetcher:
        rankings = scrape_rankings(fetcher)
        db.save_rankings(rankings)
        log.info("saved %d ranked teams", len(rankings))

        team_names = None
        if top:
            team_names = {t.name.lower() for t in rankings if t.rank <= top}
        known = db.known_match_ids() | db.queued_match_ids()
        found = collect_results(fetcher, team_names, known, max_pages, stop_when_caught_up, start, end)
        log.info("queued %d new matches", db.enqueue(found))

    todo = db.pending(max_attempts=max_attempts, limit=limit)
    log.info("%d matches to scrape (new + retries)", len(todo))
    report = scrape_matches(todo, fetcher_factory, db.save_match, workers,
                            retries=retries, backoff=backoff, on_failure=db.mark_failed)
    log.info("done: %d scraped, %d failed", len(report.scraped), len(report.failed))
    return report


def reparse(db, match_ids: list[int] | None = None) -> ScrapeReport:
    """Re-extract every archived match page into the database (no network)."""
    report = ScrapeReport()
    for match_id, url, html in db.raw_pages(match_ids):
        result = Result(match_id, "", 0, "", 0, "", url)
        try:
            db.save_match(build_match(html, result))
            report.scraped.append(match_id)
        except Exception as e:
            report.failed[match_id] = f"{type(e).__name__}: {e}"
            log.warning("reparse %s failed: %s", match_id, e)
    log.info("reparsed %d pages, %d failed", len(report.scraped), len(report.failed))
    return report
