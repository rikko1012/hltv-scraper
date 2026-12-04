"""dota.live_check against fixture pages (no browser, no network)."""

import json

from conftest import FakeFetcher, load
from dota import live_check
from dota.hltv_bridge import BlockedError, NotFoundError

MATCHES = "https://dltv.org/matches"
RESULTS = "https://dltv.org/results"
RANKING = "https://dltv.org/ranking"
S1_URL = "https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4"


def site():
    return {
        MATCHES: load("dota/matches.html"),
        RESULTS: load("dota/results.html"),
        RANKING: load("dota/ranking.html"),
        S1_URL: load("dota/match_finished.html"),
    }


def test_live_check_passes_on_the_fixture_pages(tmp_path, capsys):
    fetcher = FakeFetcher(site())
    assert live_check.main(["--out", str(tmp_path)], fetcher=fetcher) == 0
    assert "passed" in capsys.readouterr().out
    assert fetcher.requested == [MATCHES, RESULTS, RANKING, S1_URL]
    for name in ("matches", "results", "ranking", "series"):
        assert (tmp_path / f"{name}.html").exists()
        json.loads((tmp_path / f"{name}.json").read_text(encoding="utf-8"))
    series = json.loads((tmp_path / "series.json").read_text(encoding="utf-8"))
    assert series["series_id"] == 429156 and len(series["games"][0]["players"]) == 10


def test_live_check_tries_the_next_series_when_one_has_no_games():
    pages = site()
    pages[S1_URL] = "<html><title>x</title><body>nothing</body></html>"  # not a match page
    # parses, but has no finished games
    pages["https://dltv.org/matches/429152/red-john-vs-troll-division-esports-pro-circuit-season-4"] = \
        load("dota/match_upcoming.html")
    fetcher = FakeFetcher(pages)
    problems = live_check.run(fetcher, series_tries=2)
    assert len(problems) == 1 and "10 players" in problems[0]
    assert len([u for u in fetcher.requested if "/matches/" in u]) == 2


def test_live_check_reports_a_layout_change(capsys):
    pages = site()
    pages[RANKING] = "<html><head><title>Ranking</title></head><body><p>redesigned</p></body></html>"
    assert live_check.main([], fetcher=FakeFetcher(pages)) == 1
    assert "ranking" in capsys.readouterr().out


def test_live_check_reports_too_few_rows(monkeypatch):
    monkeypatch.setattr(live_check, "MIN_RANKING", 60)
    problems = live_check.run(FakeFetcher(site()))
    assert problems == ["ranking: only 50 teams (expected >= 60)"]


def test_live_check_blocked_exits_2():
    class Blocked(FakeFetcher):
        def get(self, url, wait_for=None):
            raise BlockedError("gate")

    assert live_check.main([], fetcher=Blocked({})) == 2


NOT_FOUND_PAGE = "<html><head><title>404</title></head><body>Not found</body></html>"
S2_URL = "https://dltv.org/matches/429152/red-john-vs-troll-division-esports-pro-circuit-season-4"


class DeletedFirst(FakeFetcher):
    """The newest finished series is one DLTV deleted but still lists (2026-12-04)."""

    def get(self, url, wait_for=None):
        if url == S1_URL:
            self.requested.append(url)
            raise NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}", NOT_FOUND_PAGE)
        return super().get(url, wait_for)


def test_live_check_skips_a_deleted_series_and_passes_on_the_next(capsys):
    from dota.hltv_bridge import DltvFetcher

    pages = site()
    pages[S2_URL] = load("dota/match_finished.html")
    inner = DeletedFirst(pages)
    assert live_check.main([], fetcher=DltvFetcher(inner, retry_wait=0)) == 0
    assert "passed" in capsys.readouterr().out
    assert inner.requested[-2:] == [S1_URL, S2_URL]


def test_live_check_reports_a_404_listing_page_as_a_problem():
    from dota.hltv_bridge import DltvFetcher

    class RankingGone(FakeFetcher):
        def get(self, url, wait_for=None):
            if url == RANKING:
                raise NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}", NOT_FOUND_PAGE)
            return super().get(url, wait_for)

    problems = live_check.run(DltvFetcher(RankingGone(site()), retry_wait=0))
    assert len(problems) == 1 and problems[0].startswith("ranking: ") and "HTTP 404" in problems[0]
