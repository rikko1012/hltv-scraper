"""Scraping workflows: rankings -> results -> match pages -> database."""

from __future__ import annotations

import logging
import threading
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


def results_url(page: int) -> str:
    return RESULTS_URL if page == 0 else f"{RESULTS_URL}?offset={page * RESULTS_PER_PAGE}"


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


def scrape_results_page(fetcher: Fetcher, page: int) -> list[Result]:
    return parse_results(fetcher.get(results_url(page), wait_for=".result-con"))


def scrape_match(fetcher: Fetcher, result: Result) -> Match:
    match = parse_match(fetcher.get(result.url, wait_for=".teamsBox"), result.match_id)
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
) -> list[Result]:
    """Walk the results pages and return new matches between tracked teams."""
    todo: dict[int, Result] = {}
    for page in range(max_pages):
        results = scrape_results_page(fetcher, page)
        if not results:
            break
        new = [r for r in results if relevant(r, team_names, known_ids) and r.match_id not in todo]
        for r in new:
            todo[r.match_id] = r
        already_stored = sum(r.match_id in known_ids for r in results)
        log.info("results page %d: %d results, %d new relevant, %d already stored",
                 page, len(results), len(new), already_stored)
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
    on_match: Callable[[Match], None],
    workers: int = 1,
) -> ScrapeReport:
    """Scrape match pages in parallel; each worker thread owns one browser.

    ``on_match`` is called from the calling thread only, so it may use a
    database connection that is not thread-safe.
    """
    results = list(results)
    report = ScrapeReport()
    if not results:
        return report

    local = threading.local()
    fetchers: list[Fetcher] = []
    lock = threading.Lock()

    def work(result: Result) -> Match:
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher_factory().__enter__()
            with lock:
                fetchers.append(local.fetcher)
        return scrape_match(local.fetcher, result)

    try:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(results)))) as pool:
            futures = {pool.submit(work, r): r for r in results}
            for i, future in enumerate(as_completed(futures), 1):
                result = futures[future]
                try:
                    match = future.result()
                    on_match(match)
                    report.scraped.append(result.match_id)
                    log.info("[%d/%d] %s %s vs %s", i, len(results), match.match_id, match.team1.name, match.team2.name)
                except Exception as e:  # keep going; one broken page must not stop the run
                    report.failed[result.match_id] = f"{type(e).__name__}: {e}"
                    log.warning("[%d/%d] %s failed: %s", i, len(results), result.url, e)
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
) -> ScrapeReport:
    """The full incremental update that the original project ran on a cron job."""
    with fetcher_factory() as fetcher:
        rankings = scrape_rankings(fetcher)
        db.save_rankings(rankings)
        log.info("saved %d ranked teams", len(rankings))

        tracked = rankings if top is None else [t for t in rankings if t.rank <= top]
        team_names = {t.name.lower() for t in tracked}
        todo = collect_results(fetcher, team_names, db.known_match_ids(), max_pages, stop_when_caught_up)

    log.info("%d new matches to scrape", len(todo))
    report = scrape_matches(todo, fetcher_factory, db.save_match, workers)
    log.info("done: %d scraped, %d failed", len(report.scraped), len(report.failed))
    return report
