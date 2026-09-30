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
        MATCH_URL: load("match_tyloo_9z.html"),
        **extra,
    }


def test_results_url():
    assert pipeline.results_url(0) == "https://www.hltv.org/results"
    assert pipeline.results_url(2) == "https://www.hltv.org/results?offset=200"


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


class FakeDb:
    def __init__(self, known=()):
        self.known = set(known)
        self.rankings = []
        self.matches = []

    def save_rankings(self, teams):
        self.rankings = teams

    def known_match_ids(self):
        return self.known

    def save_match(self, match):
        self.matches.append(match)


def test_update_end_to_end_records_failures():
    # the bo1 page is missing -> reported as failed, the rest still saved
    fetcher = FakeFetcher(pages())
    db = FakeDb()
    report = pipeline.update(db, lambda: fetcher, top=4, max_pages=1, workers=2)
    assert len(db.rankings) == 4
    assert [m.match_id for m in db.matches] == [2394892]
    assert report.scraped == [2394892]
    assert list(report.failed) == [2394890]


def test_update_top_n():
    fetcher = FakeFetcher(pages())
    db = FakeDb()
    report = pipeline.update(db, lambda: fetcher, top=2, workers=1)  # Vitality + Spirit only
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
