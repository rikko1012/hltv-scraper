"""dota.collector: listings paging, series scraping, the update cycle and the CLI, with fixture
pages served by a fake fetcher and (except for one Postgres test) a fake in-memory store."""

import json
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from conftest import FakeFetcher, load
from dota import collector, dltv
from dota.hltv_bridge import BlockedError, NotFoundError

UTC = timezone.utc
MATCHES = "https://dltv.org/matches"
RESULTS = "https://dltv.org/results"
RESULTS_OLDER = "https://dltv.org/results/2026-11-28"  # the page's "Go to <day>" link
RANKING = "https://dltv.org/ranking"
S1, S2 = 429156, 429135
S1_URL = "https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4"
S2_URL = "https://dltv.org/matches/429135/zero-tenacity-vs-potn9ki-esports-pro-circuit-season-4"
UPCOMING_URL = "https://dltv.org/matches/429164/xtreme-gaming-vs-team-nemesis-dreamleague-season-30"


def dota(name):
    return load(f"dota/{name}.html")


@pytest.fixture(autouse=True)
def no_block_cooldown(monkeypatch):
    """The 90 s pause before a fresh browser after DLTV's bot check is not waited in tests."""
    monkeypatch.setattr(collector, "BLOCK_COOLDOWN", 0.0)


def site():
    return {
        MATCHES: dota("matches"),
        RESULTS: dota("results"),
        RESULTS_OLDER: dota("results_p2"),
        RANKING: dota("ranking"),
        S1_URL: dota("match_finished"),
        S2_URL: dota("match_finished2"),
        UPCOMING_URL: dota("match_upcoming"),
        "https://dltv.org/matches/429156": dota("match_finished"),
        "https://dltv.org/events/dreamleague-season-30": dota("event"),
        "https://dltv.org/teams/aurora": dota("team"),
    }


class FakeStore:
    """Duck-typed DotaStore: just enough bookkeeping to drive collector.update()."""

    def __init__(self):
        self.listed = {}
        self.series = {}
        self.html = {}
        self.failures = {}
        self.successes = []
        self.rankings = {}
        self.state = {}
        self.init_calls = 0

    def init_schema(self):
        self.init_calls += 1

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def stored_finished_ids(self):
        return {sid for sid, s in self.series.items() if s.finished and s.games}

    def save_listing(self, matches):
        for m in matches:
            self.listed[m.series_id] = m
        return len({m.series_id for m in matches})

    def due_series(self, limit=None, max_attempts=5):
        done = self.stored_finished_ids()
        due = [(sid, m.url) for sid, m in self.listed.items()
               if m.status in ("finished", "live") and sid not in done
               and self.failures.get(sid, 0) < max_attempts]
        return due[:limit] if limit is not None else due

    def save_series(self, series, html=None):
        self.series[series.series_id] = series
        self.html[series.series_id] = html

    def mark_success(self, sid):
        self.successes.append(sid)
        self.failures.pop(sid, None)

    def mark_failure(self, sid, error, at_least=1):
        self.failures[sid] = max(self.failures.get(sid, 0) + 1, at_least)

    def save_ranking(self, teams, on):
        self.rankings[on] = list(teams)
        return len(teams)

    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value):
        self.state[key] = value


def factory_for(pages, made=None):
    def make():
        f = FakeFetcher(pages)
        if made is not None:
            made.append(f)
        return f
    return make


class ListingStore(FakeStore):
    """Remembers only the listed rows whose series pages exist as fixtures (and the live one)."""

    def __init__(self, keep):
        super().__init__()
        self.keep = set(keep)

    def save_listing(self, matches):
        n = super().save_listing(matches)
        self.listed = {k: v for k, v in self.listed.items() if k in self.keep}
        return n


# --------------------------------------------------------------------------- listings


def test_collect_listings_follows_date_link_and_stops_when_nothing_new():
    f = FakeFetcher(site())
    rows = collector.collect_listings(f, pages=5)
    # page 2 (DLTV served the same results again) adds nothing -> stop there
    assert f.requested == [MATCHES, RESULTS, RESULTS_OLDER]
    by_id = {m.series_id: m for m in rows}
    assert len(by_id) == len(rows) == 117 + 40
    assert by_id[S1].status == "finished"
    assert by_id[S1].time == datetime(2026, 12, 1, 18, 11, 19, tzinfo=UTC)  # series END time
    assert by_id[429149].status == "live"
    assert {m.status for m in rows} == {"live", "upcoming", "finished"}


def test_collect_results_stops_when_everything_is_known():
    f = FakeFetcher(site())
    known = {m.series_id for m in dltv.parse_listing(dota("results"))}
    assert collector.collect_results(f, pages=3, known=known) != []
    assert f.requested == [RESULTS]


def test_collect_results_respects_page_count_and_zero_pages():
    f = FakeFetcher(site())
    assert len(collector.collect_results(f, pages=1)) == 40
    assert f.requested == [RESULTS]
    f = FakeFetcher(site())
    collector.collect_listings(f, pages=0)
    assert f.requested == [MATCHES]


def test_next_results_url_falls_back_to_query_page(monkeypatch):
    monkeypatch.delattr(dltv, "next_page_url")
    monkeypatch.setattr(dltv, "has_next_page", lambda html: True)
    assert collector._next_results_url(dota("results"), 1) == "https://dltv.org/results?page=2"


# --------------------------------------------------------------------------- urls / series


def test_series_page_url_variants():
    assert collector.series_page_url(429156) == "https://dltv.org/matches/429156"
    assert collector.series_page_url("429156") == "https://dltv.org/matches/429156"
    assert collector.series_page_url(S1_URL) == S1_URL
    assert collector.series_page_url("/matches/429156/x") == "https://dltv.org/matches/429156/x"
    assert collector.series_page_url("matches/429156") == "https://dltv.org/matches/429156"
    with pytest.raises(ValueError):
        collector.series_page_url("l/p-12/banner_matches/429156")
    assert collector.event_url("dreamleague-season-30") == "https://dltv.org/events/dreamleague-season-30"
    assert collector.team_url("https://dltv.org/teams/aurora") == "https://dltv.org/teams/aurora"


def test_scrape_series_by_id_and_url():
    f = FakeFetcher(site())
    series, html = collector.scrape_series(f, "429156")
    assert series.series_id == S1 and series.finished and len(series.games) == 3
    assert html == dota("match_finished")
    series2, _ = collector.scrape_series(f, S2_URL)
    assert (series2.series_id, series2.score1, series2.score2) == (S2, 2, 1)


def test_scrape_ranking_reads_the_ranking_week():
    teams, on = collector.scrape_ranking(FakeFetcher(site()))
    assert len(teams) == 50 and teams[0].rank == 1
    assert on == date(2026, 11, 30)


# --------------------------------------------------------------------------- update


@pytest.mark.parametrize("workers", [1, 3])
def test_update_stores_listing_series_and_ranking(workers):
    store = ListingStore({S1, S2, 429149})  # 429149 is live, its page is not a fixture
    made = []
    now = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
    summary = collector.update(store, factory_for(site(), made), pages=3, ranking_every_hours=24,
                               workers=workers, retries=1, retry_wait=0, now=now, sleep=lambda s: None)
    assert summary["listed"] == 157
    assert summary["due"] == 3
    assert summary["scraped"] == 2 and summary["finished"] == 2
    assert set(summary["failed"]) == {429149}
    assert summary["ranking"] == 50 and summary["blocked"] is None
    assert set(store.series) == {S1, S2}
    assert store.html[S1] == dota("match_finished")
    assert sorted(store.successes) == sorted([S1, S2])
    assert store.failures == {429149: 1}
    assert store.rankings[date(2026, 11, 30)][0].name
    assert store.state[collector.RANKING_STATE_KEY] == now.isoformat()
    # retried once: the live page was requested twice, by whichever worker had it
    assert sum(f.requested.count("https://dltv.org/matches/429149/red-john-vs-hokori-esports-pro-circuit-season-4")
               for f in made) == 2


def test_second_update_skips_stored_series_and_fresh_ranking():
    store = ListingStore({S1, S2})
    now = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
    kw = dict(pages=3, retries=0, retry_wait=0, sleep=lambda s: None)
    collector.update(store, factory_for(site()), now=now, **kw)
    made = []
    summary = collector.update(store, factory_for(site(), made), now=now + timedelta(hours=1), **kw)
    assert summary["due"] == 0 and summary["scraped"] == 0 and summary["ranking"] is None
    # both fixture series are stored finished and the ranking is fresh: no page beyond listings
    requested = [u for f in made for u in f.requested]
    assert RANKING not in requested
    assert S1_URL not in requested and S2_URL not in requested
    # ranking is due again after a day
    summary = collector.update(store, factory_for(site()), now=now + timedelta(hours=25), **kw)
    assert summary["ranking"] == 50


def test_update_records_cycle_state_for_the_health_check():
    from dota.store import (LISTING_STATE_KEY, UPDATE_OK_STATE_KEY, UPDATE_STATE_KEY,
                            UPDATE_SUMMARY_STATE_KEY)

    store = ListingStore({S1, S2})
    before = datetime.now(UTC)
    collector.update(store, factory_for(site()), ranking_every_hours=0, retries=0, retry_wait=0)
    ok = datetime.fromisoformat(store.state[UPDATE_OK_STATE_KEY])
    assert before <= ok <= datetime.now(UTC)
    assert store.state[UPDATE_STATE_KEY] == store.state[UPDATE_OK_STATE_KEY]
    assert datetime.fromisoformat(store.state[LISTING_STATE_KEY]) >= before
    summary = json.loads(store.state[UPDATE_SUMMARY_STATE_KEY])
    assert summary["scraped"] == 2 and summary["failed"] == 0


def test_blocked_or_all_failed_cycle_is_not_a_success():
    from dota.store import UPDATE_OK_STATE_KEY, UPDATE_STATE_KEY

    store = ListingStore({S1, S2})
    collector.update(store, lambda: BlockingFetcher(site()), ranking_every_hours=0, retries=0, retry_wait=0)
    assert UPDATE_STATE_KEY in store.state and UPDATE_OK_STATE_KEY not in store.state
    store = ListingStore({429149})  # the live series' page is missing: every page fails
    summary = collector.update(store, factory_for(site()), ranking_every_hours=0, retries=0, retry_wait=0)
    assert summary["failed"] and not summary["scraped"]
    assert UPDATE_OK_STATE_KEY not in store.state
    assert not collector.cycle_ok(summary)
    assert collector.cycle_ok({"blocked": None, "failed": {1: "x"}, "scraped": 1})
    # a bot check on the listing itself raises before anything is recorded
    store = FakeStore()
    with pytest.raises(BlockedError):
        collector.update(store, lambda: GateEverywhere({}), retries=0)
    assert store.state == {}


def test_update_limit_and_ranking_disabled():
    store = ListingStore({S1, S2})
    summary = collector.update(store, factory_for(site()), limit=1, ranking_every_hours=0,
                               retries=0, retry_wait=0)
    assert summary["due"] == 1 and summary["scraped"] == 1 and summary["ranking"] is None
    assert not store.rankings


class BlockingFetcher(FakeFetcher):
    def get(self, url, wait_for=None):
        if "/matches/4" in url:
            self.requested.append(url)
            raise BlockedError("DLTV bot check on " + url)
        return super().get(url, wait_for)


def test_update_stops_on_bot_check_without_using_up_attempts():
    store = ListingStore({S1, S2})
    summary = collector.update(store, lambda: BlockingFetcher(site()), retries=2, retry_wait=0)
    assert summary["blocked"] and summary["scraped"] == 0
    assert store.failures == {}  # not the page's fault


class DeletedPageInner(FakeFetcher):
    """HLTV's scrapling fetcher on a match DLTV deleted but still lists (runner, 2026-12-04):
    HTTP 404 with no challenge, reported as BlockedError like every status >= 400."""

    def get(self, url, wait_for=None):
        if url == S1_URL:
            self.requested.append(url)
            raise NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}",
                                "<html><head><title>404</title></head><body>Not found</body></html>")
        return super().get(url, wait_for)


def test_a_deleted_series_page_fails_alone_and_the_scan_goes_on():
    """A 404 is the page's own failure: counted once, not retried, no cool-down, and the other
    due series are still scraped (it used to end the whole scan as 'blocked')."""
    from dota.hltv_bridge import DltvFetcher

    store = ListingStore({S1, S2})
    inners = []

    def factory():
        inners.append(DeletedPageInner(site()))
        return DltvFetcher(inners[-1], retry_wait=0)

    slept = []
    summary = collector.update(store, factory, retries=2, retry_wait=0, sleep=slept.append)
    assert not summary.get("blocked")
    assert summary["scraped"] == 1 and list(summary["failed"]) == [S1]
    assert "HTTP 404" in summary["failed"][S1] and "PageGone" in summary["failed"][S1]
    assert store.failures == {S1: 5}  # given up at once (max_attempts), looked at again daily
    assert sum(f.requested.count(S1_URL) for f in inners) == 1  # no retry of a 404
    assert slept == []  # no backoff, no browser cool-down
    assert collector.cycle_ok(summary)


def test_more_removed_pages_than_tolerated_with_nothing_scraped_is_a_failed_cycle():
    """A few removed matches are fine; every due page 404 is a URL change or an outage."""
    n = collector.NOT_FOUND_TOLERATED
    few = {"blocked": None, "failed": dict.fromkeys(range(n), "PageGone"), "gone": n, "scraped": 0}
    many = {"blocked": None, "failed": dict.fromkeys(range(n + 1), "PageGone"), "gone": n + 1, "scraped": 0}
    assert collector.cycle_ok(few) and not collector.cycle_ok(many)
    assert collector.cycle_ok({**many, "scraped": 1})
    from dota.hltv_bridge import DltvFetcher

    store = ListingStore({S1})
    summary = collector.update(store, lambda: DltvFetcher(DeletedPageInner(site()), retry_wait=0),
                               retries=2, retry_wait=0, sleep=lambda s: None)
    assert summary["scraped"] == 0 and summary["gone"] == 1 and collector.cycle_ok(summary)


def test_cli_page_gone_is_a_clean_error(monkeypatch, caplog):
    from dota.hltv_bridge import PageGone

    def boom(args):
        raise PageGone("HTTP 404: DLTV has no page at https://dltv.org/teams/x (removed or renamed)")

    monkeypatch.setattr(collector, "cmd_update", boom)  # build_parser binds it at call time
    assert collector.main(["update"]) == 2
    assert "HTTP 404" in caplog.text


class TiredSessionFetcher(FakeFetcher):
    """DLTV flags a browser after many pages; a fresh browser goes through (runner, 2026-12-01)."""

    def __init__(self, pages, blocked):
        super().__init__(pages)
        self.blocked = blocked

    def get(self, url, wait_for=None):
        if self.blocked:
            self.requested.append(url)
            raise BlockedError("DLTV bot check on " + url)
        return super().get(url, wait_for)


def test_bot_check_mid_cycle_cools_down_and_goes_on_with_a_fresh_browser():
    store = ListingStore({S1, S2})
    made = []

    def factory():
        # the listing browser and the first series browser are fine until the first series page
        f = TiredSessionFetcher(site(), blocked=len(made) == 1)
        made.append(f)
        return f

    slept = []
    summary = collector.update(store, factory, retries=0, retry_wait=0, sleep=slept.append)
    assert summary["scraped"] == 2 and not summary.get("blocked")
    assert slept.count(collector.BLOCK_COOLDOWN) == 1  # one pause, then a new browser
    assert store.failures == {}


def test_bot_check_on_every_fresh_browser_ends_the_cycle_as_blocked():
    store = ListingStore({S1, S2})
    made = []

    def factory():
        f = TiredSessionFetcher(site(), blocked=len(made) >= 1)
        made.append(f)
        return f

    slept = []
    summary = collector.update(store, factory, retries=0, retry_wait=0, sleep=slept.append)
    assert summary["blocked"] and summary["scraped"] == 0
    assert slept.count(collector.BLOCK_COOLDOWN) == collector.BLOCK_COOLDOWNS
    assert store.failures == {}


class DyingBrowserFetcher(FakeFetcher):
    """A terminal Ctrl+C: the stop event is set and the browser (same process group) dies."""

    def __init__(self, pages, stop):
        super().__init__(pages)
        self.stop = stop

    def get(self, url, wait_for=None):
        if "/matches/4" in url:
            self.requested.append(url)
            self.stop.set()
            raise RuntimeError("Connection closed while reading from the driver")
        return super().get(url, wait_for)


def test_update_stop_starts_no_new_series_and_uses_no_attempts():
    import threading

    stop = threading.Event()
    store = ListingStore({S1, S2, 429149})
    made, slept = [], []

    def factory():
        f = DyingBrowserFetcher(site(), stop)
        made.append(f)
        return f

    summary = collector.update(store, factory, retries=2, retry_wait=10, sleep=slept.append, stop=stop)
    assert summary["due"] == 3 and summary["stopped"] is True
    assert summary["scraped"] == 0 and summary["failed"] == {}
    assert store.failures == {} and slept == []  # no backoff, no attempt used up
    assert sum("/matches/4" in u for f in made for u in f.requested) == 1


def test_update_with_stop_already_set_skips_series():
    import threading

    stop = threading.Event()
    stop.set()
    store = ListingStore({S1, S2})
    made = []
    summary = collector.update(store, factory_for(site(), made), retries=0, retry_wait=0, stop=stop)
    assert summary["due"] == 2 and summary["stopped"] is True and summary["scraped"] == 0
    assert not any("/matches/4" in u for f in made for u in f.requested)


class GateEverywhere(FakeFetcher):
    def get(self, url, wait_for=None):
        raise BlockedError("DLTV bot check on " + url)


def test_update_bot_check_on_listing_raises():
    with pytest.raises(BlockedError):
        collector.update(FakeStore(), lambda: GateEverywhere({}), retries=0)


def test_update_raises_when_fetcher_cannot_start():
    store = ListingStore({S1})
    calls = []

    def factory():
        calls.append(1)
        if len(calls) > 1:
            raise ImportError("scrapling is not installed")
        return FakeFetcher(site())

    with pytest.raises(ImportError):
        collector.update(store, factory, ranking_every_hours=0)


def test_watch_runs_cycles_and_survives_failures():
    store = ListingStore({S1})
    ran, failed = collector.watch(store, factory_for(site()), interval=0, cycles=2,
                                  ranking_every_hours=0, retries=0, retry_wait=0)
    assert (ran, failed) == (2, 0)
    ran, failed = collector.watch(FakeStore(), lambda: GateEverywhere({}), interval=0, cycles=1)
    assert (ran, failed) == (1, 1)


def test_watch_counts_a_cycle_whose_every_series_page_failed_as_failed():
    """A layout change that breaks every series page must make `watch --once` exit 1."""
    pages = {k: v for k, v in site().items() if "/matches/" not in k or k == MATCHES}
    store = ListingStore({S1})
    ran, failed = collector.watch(store, factory_for(pages), interval=0, cycles=1,
                                  ranking_every_hours=0, retries=0, retry_wait=0)
    assert (ran, failed) == (1, 1)


# --------------------------------------------------------------------------- CLI


COMMANDS = {
    "init-db": [],
    "upcoming": ["--save", "--output", "x.csv", "--tz", "Europe/Berlin", "--no-tbd"],
    "results": ["--pages", "2", "--save"],
    "series": ["429156", S2_URL, "--save", "--json"],
    "ranking": ["--save"],
    "event": ["dreamleague-season-30", "--save"],
    "team": ["aurora", "--save"],
    "fetch": [MATCHES, "--out", "pages"],
    "update": ["--pages", "3", "--workers", "2", "--limit", "10", "--ranking-every", "12"],
    "watch": ["--interval", "5", "--once", "--duration", "60"],
    "check": ["--markdown", "health.md", "--stale-hours", "6", "--max-attempts", "5"],
    "export": ["--out", "csv"],
    "enrich": ["--limit", "5"],
}
NO_BROWSER = {"init-db", "check", "export", "enrich"}


@pytest.mark.parametrize("command", sorted(COMMANDS))
def test_every_subcommand_parses(command):
    parser = collector.build_parser()
    args = parser.parse_args([command, *COMMANDS[command]])
    assert args.func.__name__ == "cmd_" + command.replace("-", "_")
    assert args.schema == "dota" and args.config is None
    if command not in NO_BROWSER:
        assert args.browser == "auto" and args.delay == (1.0, 2.5) and args.timeout == 45
    with pytest.raises(SystemExit) as e:
        parser.parse_args([command, "--help"])
    assert e.value.code == 0


def test_global_options_before_or_after_the_command():
    parser = collector.build_parser()
    a = parser.parse_args(["--schema", "dota2", "--config", "db.ini", "-v", "update"])
    assert (a.schema, a.config, a.verbose) == ("dota2", "db.ini", True)
    a = parser.parse_args(["update", "--schema", "dota3", "--browser", "scrapling", "--delay", "2", "3"])
    assert (a.schema, a.browser, a.delay, a.verbose) == ("dota3", "scrapling", [2.0, 3.0], False)
    a = parser.parse_args(["update"])
    assert (a.pages, a.workers, a.limit, a.ranking_every, a.enrich) == (3, 1, None, 24, 40)
    a = parser.parse_args(["watch"])
    assert (a.interval, a.once, a.duration, a.enrich) == (5, False, None, 40)
    assert parser.parse_args(["watch", "--enrich", "0"]).enrich == 0
    assert parser.parse_args(["enrich"]).limit == 60
    a = parser.parse_args(["check"])
    assert (a.markdown, a.stale_hours, a.max_attempts, a.backlog) == (None, 6, 5, 50)
    a = parser.parse_args(["--config", "dota.ini", "export", "-d", "out"])
    assert (a.config, a.out) == ("dota.ini", "out")
    with pytest.raises(SystemExit):
        parser.parse_args(["export"])  # --out is required
    with pytest.raises(SystemExit):
        collector.main(["--help"])


@pytest.fixture
def cli(monkeypatch):
    """main() with fixture pages instead of a browser and a fake store instead of Postgres."""
    store = FakeStore()
    monkeypatch.setattr(collector, "_factory", lambda args: factory_for(site()))
    monkeypatch.setattr(collector, "_store", lambda args: store)
    monkeypatch.setattr(collector.time, "sleep", lambda s: None)  # retry backoff
    return store


def test_cli_upcoming_prints_and_saves(cli, capsys):
    assert collector.main(["upcoming", "--save", "--no-tbd"]) == 0
    out = capsys.readouterr().out
    assert "LIVE" in out and "Red John vs Hokori" in out and "TBD vs" not in out
    assert 429149 in cli.listed and cli.init_calls == 1


def test_cli_results_csv(cli, tmp_path):
    out = tmp_path / "results.csv"
    assert collector.main(["results", "--output", str(out)]) == 0
    text = out.read_text()
    assert text.splitlines()[0] == "ended,match,score,format,stage,event,series_id,url"
    assert "2026-12-01 18:11,old blood vs Troll Division,1-2" in text


def test_cli_series_json_and_save(cli, capsys):
    assert collector.main(["series", "429156", "--json", "--save"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["series_id"] == S1 and len(data["games"]) == 3
    assert S1 in cli.series and cli.successes == [S1]


def test_cli_series_text_and_unknown_page(cli, capsys):
    assert collector.main(["series", S1_URL, "999"]) == 1  # 999 is not served -> error, exit 1
    out = capsys.readouterr().out
    assert "old blood 1-2 Troll Division  [finished, bo3]" in out
    assert "game 1:" in out and "game 3:" in out


def test_cli_ranking_event_team(cli, capsys):
    assert collector.main(["ranking", "--save"]) == 0
    assert "Team Yandex" in capsys.readouterr().out
    assert len(cli.rankings[date(2026, 11, 30)]) == 50
    saved = []
    cli.save_event = saved.append
    cli.save_team = saved.append
    assert collector.main(["event", "dreamleague-season-30", "--save"]) == 0
    assert "DreamLeague Season 30" in capsys.readouterr().out
    assert collector.main(["team", "aurora", "--save", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["team"]["name"] == "Aurora"
    assert [type(x).__name__ for x in saved] == ["EventPage", "TeamPage"]


def test_cli_fetch_writes_files(cli, tmp_path):
    assert collector.main(["fetch", MATCHES, "/matches/429156", "--out", str(tmp_path)]) == 0
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["matches.html", "matches_429156.html"]
    assert (tmp_path / "matches.html").read_text() == dota("matches")


def test_cli_update_and_watch(cli, capsys):
    assert collector.main(["update", "--ranking-every", "0", "--limit", "2"]) == 0
    # the live series (listed first) has no fixture page and fails; the finished one is stored
    assert "due 2, scraped 1 (1 finished), failed 1" in capsys.readouterr().out
    assert collector.main(["watch", "--once", "--ranking-every", "0", "--limit", "0"]) == 0


def test_cli_blocked_gives_hint(monkeypatch, caplog):
    monkeypatch.setattr(collector, "_factory", lambda args: (lambda: GateEverywhere({})))
    monkeypatch.setattr(collector, "_store", lambda args: FakeStore())
    assert collector.main(["series", "429156"]) == 2
    assert "--cookies" in caplog.text


def test_cli_without_dota_database_never_falls_back_to_hltv(monkeypatch, caplog):
    for var in ("DOTA_DB_DSN", "DB_HOST"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("HLTV_DB_DSN", "host=hltv-db dbname=hltv")
    for command in (["init-db"], ["check"], ["export", "--out", "x"]):
        caplog.clear()
        assert collector.main(command) == 2
        assert "set DOTA_DB_DSN" in caplog.text


def test_cli_parse_error_on_gate_page(monkeypatch, caplog):
    gate = "<html><head><title>Checking your browser...</title></head><body></body></html>"
    monkeypatch.setattr(collector, "_factory", lambda args: factory_for({RANKING: gate}))
    assert collector.main(["ranking"]) == 2
    assert "unexpected page" in caplog.text


def test_failing_history_is_recorded_for_the_health_check(monkeypatch):
    from types import SimpleNamespace

    from dota import history

    class HistoryStore(ListingStore):
        automatic_history = True
        con = SimpleNamespace(rollback=lambda: None)

    calls = []

    def step(store, fetcher, now, stop=None):
        calls.append(now)
        if len(calls) <= 2:
            raise ValueError("History page contains non-final results; cursor retained")
        return {"index_complete": False}

    monkeypatch.setattr(history, "history_step", step)
    store = HistoryStore({S1, S2})
    t0 = datetime(2026, 12, 1, 12, tzinfo=UTC)
    summary = collector.update(store, factory_for(site()), ranking_every_hours=0, retries=0,
                               retry_wait=0, now=t0)
    # the normal cycle is untouched, the failure is remembered from its first time on
    assert summary["scraped"] == 2 and collector.cycle_ok(summary) and "error" in summary["history"]
    assert store.state[history.ERROR_SINCE_KEY] == t0.isoformat()
    collector.update(store, factory_for(site()), ranking_every_hours=0, retries=0, retry_wait=0,
                     now=t0 + timedelta(hours=2))
    assert store.state[history.ERROR_SINCE_KEY] == t0.isoformat()
    collector.update(store, factory_for(site()), ranking_every_hours=0, retries=0, retry_wait=0,
                     now=t0 + timedelta(hours=4))
    assert store.state[history.ERROR_SINCE_KEY] == ""


# --------------------------------------------------------------------------- with Postgres


def test_update_with_real_store_in_own_schema():
    dsn = os.environ.get("HLTV_TEST_DSN")
    if not dsn:
        pytest.skip("set HLTV_TEST_DSN to run database tests")
    from dota.store import DotaStore

    schema = f"dota_test_{uuid.uuid4().hex[:8]}"
    store = DotaStore({"dsn": dsn}, schema=schema)
    try:
        store.init_schema()
        now = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
        pages = site()
        summary = collector.update(store, factory_for(pages), pages=3, limit=None, now=now,
                                   retries=0, retry_wait=0, max_attempts=1)
        # every finished series except the two fixtures fails (no page) and is marked
        assert summary["scraped"] == 2 and summary["ranking"] == 50
        assert store.stored_finished_ids() == {S1, S2}
        assert store.frame("SELECT count(*) AS n FROM games")["n"][0] == 6
        # failed ones hit max_attempts=1, the fixtures are stored: nothing is due any more
        # (except the live series, whose page is missing and has failed once as well)
        assert store.due_series(max_attempts=1) == []
        again = collector.update(store, factory_for(pages), now=now, retries=0, retry_wait=0,
                                 max_attempts=1)
        assert again["due"] == 0 and again["ranking"] is None
        public = store.frame("SELECT count(*) AS n FROM information_schema.tables "
                             "WHERE table_schema = 'public' AND table_name = 'listed_matches'")
        assert public["n"][0] == 0
    finally:
        store.con.rollback()
        with store.con, store.con.cursor() as cur:
            cur.execute(f"DROP SCHEMA {schema} CASCADE")
        store.close()


@pytest.mark.parametrize("schema", ["public", "pg_catalog", "Bad-Name"])
def test_cli_rejects_reserved_schema(schema, capsys):
    with pytest.raises(SystemExit) as e:
        collector.main(["--schema", schema, "init-db"])
    assert e.value.code == 2
    with pytest.raises(SystemExit):
        collector.main(["init-db", "--schema", schema])


@pytest.fixture(autouse=True)
def no_real_opendota_key(monkeypatch):
    """A key in the developer's environment never changes these tests."""
    monkeypatch.delenv("OPENDOTA_API_KEY", raising=False)


@pytest.mark.parametrize("keyed", [False, True])
def test_scan_enrichment_rises_only_with_the_api_key(monkeypatch, keyed):
    class EnrichingStore(ListingStore):
        def opendota_due(self, limit=None):
            return []

    if keyed:
        monkeypatch.setenv("OPENDOTA_API_KEY", "k")
    seen = []
    monkeypatch.setattr(collector, "_enrich_step",
                        lambda st, limit, seconds, client=None: seen.append(limit) or {"requests": 0})
    store = EnrichingStore({S1, S2})
    collector.update(store, factory_for(site(), []), pages=1, ranking_every_hours=0, retries=0,
                     retry_wait=0, now=datetime(2026, 12, 1, 20, 0, tzinfo=UTC), sleep=lambda s: None,
                     enrich_limit=40)
    assert seen == [collector.ENRICH_LIMIT_KEYED if keyed else 40]


class RemovedPageFetcher(FakeFetcher):
    """DLTV answers 404 for one series page (removed between two scans)."""

    def __init__(self, pages, gone):
        super().__init__(pages)
        self.gone = gone

    def get(self, url, wait_for=None):
        if any(f"/matches/{sid}/" in url for sid in self.gone):
            from dota.hltv_bridge import PageGone
            self.requested.append(url)
            raise PageGone(f"HTTP 404: DLTV has no page at {url} (removed or renamed)")
        return super().get(url, wait_for)


def test_a_removed_series_page_fails_alone_and_the_cycle_goes_on():
    """2026-12-04: the first due series page was a 404; the scan ended as blocked twice and
    scraped nothing. The removed page uses an attempt, is not retried, and the rest is scraped."""
    from dota.store import UPDATE_OK_STATE_KEY

    store = ListingStore({S1, S2})
    made = []

    def make():
        made.append(RemovedPageFetcher(site(), {S1}))
        return made[-1]

    summary = collector.update(store, make, ranking_every_hours=0, retries=2, retry_wait=0)
    assert not summary["blocked"] and summary["scraped"] == 1 and summary["gone"] == 1
    assert list(summary["failed"]) == [S1] and "HTTP 404" in summary["failed"][S1]
    assert store.failures == {S1: 5}  # given up at once (--max-attempts): not fetched every scan
    assert sum(u == S1_URL for f in made for u in f.requested) == 1  # no retries, no cool-downs
    assert UPDATE_OK_STATE_KEY in store.state and collector.cycle_ok(summary)
    assert "1 removed by DLTV" in collector._summary_line(summary)


def test_a_cycle_whose_only_failures_are_removed_pages_is_not_a_failed_cycle():
    store = ListingStore({S1})
    summary = collector.update(store, lambda: RemovedPageFetcher(site(), {S1}), ranking_every_hours=0,
                               retries=0, retry_wait=0)
    assert summary["scraped"] == 0 and summary["gone"] == 1 and collector.cycle_ok(summary)
    # a page that fails for another reason still makes an all-failed cycle a failure
    assert not collector.cycle_ok({"blocked": None, "failed": {1: "x", 2: "404"}, "gone": 1, "scraped": 0})
    assert not collector.cycle_ok({"blocked": None, "failed": 2, "gone": 1, "scraped": 0})


def test_the_store_connection_is_checked_before_each_series_is_saved():
    class CheckingStore(ListingStore):
        checks = 0

        def ensure_open(self):
            CheckingStore.checks += 1

    store = CheckingStore({S1, S2})
    summary = collector.update(store, lambda: RemovedPageFetcher(site(), {S1}), ranking_every_hours=0,
                               retries=0, retry_wait=0)
    assert summary["scraped"] == 1 and summary["gone"] == 1 and CheckingStore.checks == 2


class ChallengedAfter404Fetcher(FakeFetcher):
    """DLTV as seen on 2026-12-04: a removed page answers 404, and the same browser is then
    challenged on its next page; a fresh browser is not."""

    def __init__(self, pages, gone):
        super().__init__(pages)
        self.gone, self.flagged = gone, False

    def get(self, url, wait_for=None):
        from dota.hltv_bridge import PageGone
        if "/matches/4" in url:
            self.requested.append(url)
            if self.flagged:
                raise BlockedError("DLTV bot check on " + url)
            if any(f"/matches/{sid}/" in url for sid in self.gone):
                self.flagged = True
                raise PageGone(f"HTTP 404: DLTV has no page at {url} (removed or renamed)")
        return super().get(url, wait_for)


def test_removed_pages_in_a_row_do_not_end_the_cycle_as_blocked():
    """Run 47286280580: six pages of one qualifier were removed; each 404 got the browser
    challenged on the next page, and after two cool-downs the cycle ended as blocked."""
    gone = [429251, 429253, 429255, 429258]
    pages = site()

    class RemovedFirst(ListingStore):  # listed earlier, removed since: still due, ahead of the rest
        def due_series(self, limit=None, max_attempts=5):
            removed = [(sid, f"https://dltv.org/matches/{sid}/removed-qualifier-match") for sid in gone
                       if self.failures.get(sid, 0) < max_attempts]
            return removed + super().due_series(limit, max_attempts)

    store = RemovedFirst({S1, S2})
    waits, made = [], []

    def make():
        made.append(ChallengedAfter404Fetcher(pages, set(gone)))
        return made[-1]

    summary = collector.update(store, make, ranking_every_hours=0, retries=0, retry_wait=0, sleep=waits.append)
    assert not summary["blocked"] and summary["gone"] == 4 and summary["scraped"] == 2
    assert collector.BLOCK_COOLDOWN not in waits  # a fresh browser after each 404, no cool-down
    assert all(store.failures[sid] == 5 for sid in gone)

