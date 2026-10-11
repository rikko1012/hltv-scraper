import pandas as pd

from conftest import FakeFetcher, load
from hltv_scraper import pipeline
from hltv_scraper.analysis import performance_score, rating_to_points

MATCH_URL = "https://www.hltv.org/matches/2394892/tyloo-vs-9z-iem-cologne-major-2026-stage-2"
BO1_URL = "https://www.hltv.org/matches/2394890/vitality-vs-spirit-iem-cologne-major-2026-stage-2"


def pages(**extra):
    return {
        pipeline.RANKINGS_URL: load("rankings.html"),
        pipeline.results_url(0): load("results.html"),
        pipeline.MATCHES_URL: load("upcoming_old.html"),
        MATCH_URL: load("match_tyloo_9z.html"),
        **extra,
    }


def test_results_url():
    from datetime import date

    assert pipeline.results_url(0) == "https://www.hltv.org/results"
    assert pipeline.results_url(2) == "https://www.hltv.org/results?offset=200"
    assert pipeline.results_url(1, date(2025, 1, 1), date(2025, 12, 31)) == (
        "https://www.hltv.org/results?startDate=2025-01-01&endDate=2025-12-31&offset=100")


def test_collect_results_filters_teams_known_and_forfeits():
    fetcher = FakeFetcher(pages())
    teams = {"tyloo", "9z", "vitality", "spirit", "furia", "nobodies"}
    todo = pipeline.collect_results(fetcher, teams, known_ids=set(), max_pages=1)
    assert [r.match_id for r in todo] == [2394892, 2394890]  # forfeit dropped
    todo = pipeline.collect_results(fetcher, {"tyloo", "9z"}, known_ids=set())
    assert [r.match_id for r in todo] == [2394892]
    todo = pipeline.collect_results(fetcher, None, known_ids={2394892})
    assert [r.match_id for r in todo] == [2394890]


def test_collect_results_stops_when_caught_up():
    fetcher = FakeFetcher(pages())
    todo = pipeline.collect_results(fetcher, None, known_ids={2394892, 2394890}, max_pages=5)
    assert todo == []
    assert fetcher.requested == [pipeline.results_url(0)]


def newer_results():
    """A results page from after an outage: two matches we have not seen, on top of the old page."""
    return load("results.html").replace("/matches/2394892/", "/matches/2399992/").replace(
        "/matches/2394890/", "/matches/2399990/")


def test_scan_catches_up_on_matches_missed_during_an_outage(monkeypatch):
    """After scans were down, the matches we have not stored fill the first results page and the
    rest are on the next ones: the scan reads on until it reaches matches it already has."""
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)   # the new match pages are not served: no retry waits
    all_pages = pages(**{pipeline.results_url(0): newer_results(), pipeline.results_url(1): load("results.html")})
    db = FakeDb()
    ran, failed = pipeline.watch(db, lambda: FakeFetcher(all_pages), cycles=1, top=None, sleep=lambda s: None)
    assert {2399992, 2399990, 2394892, 2394890} <= set(db.queue)

    fetcher = FakeFetcher(all_pages)                     # caught up on page 1: page 2 is never asked for
    todo = pipeline.collect_results(fetcher, None, known_ids={2394892, 2394890}, max_pages=pipeline.CATCH_UP_PAGES)
    assert {r.match_id for r in todo} == {2399992, 2399990}
    assert fetcher.requested == [pipeline.results_url(0), pipeline.results_url(1)]


def test_an_older_results_page_failing_keeps_the_newer_ones():
    fetcher = FakeFetcher(pages(**{pipeline.results_url(0): newer_results()}))   # page 1: blocked
    todo = pipeline.collect_results(fetcher, None, known_ids=set(), max_pages=pipeline.CATCH_UP_PAGES)
    assert {r.match_id for r in todo} == {2399992, 2399990}


class FakeDb:
    def __init__(self, known=()):
        self.known = set(known)
        self.rankings = []
        self.matches = []
        self.queue = {}
        self.failures = {}
        self.waiting = {}
        self.upcoming = []
        self.sources = {}
        self.fallback = {}
        self.state = {}

    def save_rankings(self, teams):
        self.rankings = teams

    def known_match_ids(self):
        return self.known

    def queued_match_ids(self):
        return set(self.queue)

    def enqueue(self, results):
        new = [r for r in results if r.match_id not in self.queue]
        self.queue.update({r.match_id: r for r in new})
        return len(new)

    def pending(self, max_attempts=5, limit=None):
        done = {m.match_id for m in self.matches}
        return [r for mid, r in sorted(self.queue.items(), reverse=True)
                if mid not in done and self.failures.get(mid, 0) < max_attempts][:limit]

    def mark_failed(self, match_id, error):
        self.failures[match_id] = self.failures.get(match_id, 0) + 1

    def mark_waiting(self, match_id, reason, minutes=10):
        self.waiting[match_id] = reason

    def save_match(self, match, html=None, url="", issues=(), source="hltv"):
        self.matches.append(match)
        self.sources[match.match_id] = source
        self.waiting.pop(match.match_id, None)

    def outdated_match_ids(self):
        return []

    def flagged_match_ids(self):
        return []

    def match_source(self, match_id):
        return self.sources.get(match_id)

    def mark_fallback(self, match_id, reason):
        self.fallback[match_id] = reason

    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value):
        self.state[key] = value

    def save_upcoming(self, matches):
        self.upcoming = matches


def test_blocked_page_is_left_for_the_next_run():
    # seen live: one page Cloudflare kept blocking cost ~21 minutes, because every in-run
    # retry re-ran all challenge retries; a blocked page now fails fast and is retried next run
    from hltv_scraper.browser import BlockedError

    class Blocked(FakeFetcher):
        def get(self, url, wait_for=None):
            self.requested.append(url)
            if url == MATCH_URL:
                raise BlockedError("challenge timeout")
            return super().get(url, wait_for)

    fetcher = Blocked(pages())
    db = FakeDb()
    db.enqueue([pipeline.Result(2394892, "TYLOO", 2, "9z", 1, "", MATCH_URL, "bo3")])
    report = pipeline.scrape_queue(db, lambda: fetcher, retries=3, backoff=0)
    assert list(report.failed) == [2394892] and db.failures == {2394892: 1}
    assert fetcher.requested.count(MATCH_URL) == 1  # no in-run retries


def test_update_end_to_end_records_failures():
    # the bo1 page is missing -> reported as failed, the rest still saved
    fetcher = FakeFetcher(pages())
    db = FakeDb()
    report = pipeline.update(db, lambda: fetcher, top=4, max_pages=1, workers=2, retries=1, backoff=0)
    assert len(db.rankings) == 4
    assert [m.match_id for m in db.matches] == [2394892]
    assert report.scraped == [2394892]
    assert list(report.failed) == [2394890]
    assert db.failures == {2394890: 1}
    assert fetcher.requested.count(BO1_URL) == 2  # first try + one retry


def test_failed_matches_are_retried_on_the_next_run():
    db = FakeDb()
    pipeline.update(db, lambda: FakeFetcher(pages()), top=4, retries=0, backoff=0)
    assert [m.match_id for m in db.matches] == [2394892]
    # next run: the page works again, nothing new on the results page -> the queue retry picks it up
    fixed = FakeFetcher(pages(**{BO1_URL: load("match_tyloo_9z.html")}))
    report = pipeline.update(db, lambda: fixed, top=4, retries=0, backoff=0)
    assert report.scraped == [2394890]
    assert fixed.requested.count(pipeline.results_url(0)) == 1


def test_gives_up_after_max_attempts():
    db = FakeDb()
    for _ in range(3):
        pipeline.update(db, lambda: FakeFetcher(pages()), top=4, retries=0, backoff=0, max_attempts=2)
    assert db.failures == {2394890: 2}


def test_update_top_n():
    fetcher = FakeFetcher(pages())
    db = FakeDb()
    report = pipeline.update(db, lambda: fetcher, top=2, workers=1, retries=0, backoff=0)  # Vitality + Spirit only
    assert report.scraped == [] and list(report.failed) == [2394890]


def test_rating_to_points():
    assert rating_to_points(pd.Series([1.2, 0.9, None])).round(6).tolist()[:2] == [10.0, -5.0]


def test_performance_score_weights():
    df = pd.DataFrame({
        "winrate": [100, 0], "kd_ratio": [2.0, 1.0], "rating": [1.3, 0.9], "round_swing": [5, -5],
    })
    assert performance_score(df).tolist() == [1.0, 0.0]
    df.loc[1, "winrate"] = 100  # equal winrates -> both get 0.5 of that weight
    assert performance_score(df).tolist() == [0.85, 0.15]


def test_update_stores_upcoming_schedule():
    db = FakeDb()
    pipeline.update(db, lambda: FakeFetcher(pages()), top=4, retries=0, backoff=0)
    assert [m.match_id for m in db.upcoming] == [2398900, 2398901, 2398902]


def test_match_without_stats_waits_instead_of_failing():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(load("match_tyloo_9z.html"), "html.parser")
    for tag in soup.select(".matchstats"):
        tag.decompose()  # as right after the match: scores are in, stats are not
    db = FakeDb()
    report = pipeline.update(db, lambda: FakeFetcher(pages(**{MATCH_URL: str(soup)})), top=4, retries=0, backoff=0)
    assert 2394892 in report.waiting and 2394892 not in report.failed
    assert "no player statistics" in db.waiting[2394892]
    assert db.failures.get(2394892) is None  # waiting does not burn attempts


def test_watch_picks_up_finished_live_match():
    """Cycle 1 sees Spirit vs Vitality live; in cycle 2 it is gone -> scraped right away."""
    live_page = load("upcoming_old.html")
    finished_page = live_page.replace("/matches/2398900/", "/matches/9/")  # no longer listed as live
    finished_page = finished_page.replace('<div class="matchTime matchLive">LIVE</div>', "")
    spirit_url = "https://www.hltv.org/matches/2398900/spirit-vs-vitality-blast-premier"
    cycle_pages = [
        pages(**{pipeline.MATCHES_URL: live_page}),
        pages(**{pipeline.MATCHES_URL: finished_page, spirit_url: load("match_tyloo_9z.html")}),
    ]
    sleeps = []

    def factory():
        return FakeFetcher(cycle_pages[min(len(sleeps), 1)])  # the page changes after the first pause

    db = FakeDb(known={2394892, 2394890})
    ran, failed = pipeline.watch(db, factory, interval=60, cycles=2, top=None, sleep=sleeps.append)
    assert (ran, failed) == (2, 0) and len(sleeps) == 1
    assert 2398900 in db.queue  # queued the moment it left the live list
    assert 2398900 in {m.match_id for m in db.matches}


def test_watch_blocked_schedule_does_not_stop_results(monkeypatch):
    # seen live: Cloudflare blocked hltv.org/matches only; results and stats must still come in
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)   # the BO1 page is not served: no retry waits
    all_pages = pages()
    del all_pages[pipeline.MATCHES_URL]
    db = FakeDb()
    ran, failed = pipeline.watch(db, lambda: FakeFetcher(all_pages), cycles=1, top=4, sleep=lambda s: None)
    assert (ran, failed) == (1, 0)
    assert 2394892 in {m.match_id for m in db.matches}


def test_watch_fails_the_cycle_when_schedule_and_results_are_both_down():
    only_rankings = {pipeline.RANKINGS_URL: load("rankings.html")}
    ran, failed = pipeline.watch(FakeDb(), lambda: FakeFetcher(only_rankings), cycles=1, top=4,
                                 sleep=lambda s: None)
    assert (ran, failed) == (1, 1)


def test_watch_without_rankings_uses_stored_top_teams():
    class DbWithRanking(FakeDb):
        def latest_ranking(self, top=None):
            return pd.DataFrame({"name": ["TYLOO", "9z"]})

    no_rankings = pages()
    del no_rankings[pipeline.RANKINGS_URL]
    db = DbWithRanking()
    ran, failed = pipeline.watch(db, lambda: FakeFetcher(no_rankings), cycles=1, top=4, sleep=lambda s: None)
    assert (ran, failed) == (1, 0)
    assert set(db.queue) == {2394892}  # only stored top teams, never "every team"


def test_watch_reports_failed_cycles():
    def blocked():
        raise RuntimeError("Cloudflare")

    assert pipeline.watch(FakeDb(), blocked, cycles=2, interval=0, sleep=lambda s: None) == (2, 2)
