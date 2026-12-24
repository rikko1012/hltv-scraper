"""Pages HLTV refuses while the rest of the site opens (2026-12-21: the map-stats pages): asked for once, left alone for a
growing number of hours, counted as refused, everything else goes on, and read again by themselves when they open."""
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from conftest import FakeFetcher, load

from hltv_scraper import browser, pipeline
from hltv_scraper.browser import BlockedError, BrowserOptions, NoBrowserError, NotFoundError, SkippedError

T0 = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
OVERVIEW = "mapstats_k27_metizport_nuke.html"


class Door:
    """A fetcher whose map-stats pages are refused while ``shut``; it counts every question."""

    def __init__(self, shut=True):
        self.shut, self.asked = shut, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def get_gently(self, url, wait_for=None, tries=1):
        self.asked.append((url, tries))
        if self.shut is True or (self.shut and url in self.shut):
            raise BlockedError("HTTP 403 / Cloudflare challenge")
        return "<html>page</html>"

    def get(self, url, wait_for=None):
        raise AssertionError("a page HLTV may refuse went through the retrying path")


class StubDb:
    def __init__(self, n=5):
        self.todo = [(100 + i, 900 + i, f"/stats/matches/mapstatsid/{900 + i}/a-vs-b", 1) for i in range(n)]
        self.state, self.failed, self.stored, self.released = {}, [], [], []

    def get_state(self, key):
        return self.state.get(key)

    def set_state(self, key, value):
        self.state[key] = value

    def mapstats_todo(self, kind, **k):
        return [t for t in self.todo if (kind, t[1]) not in self.stored]

    def mark_mapstats_failed(self, sid, kind, error, minutes=60):
        self.failed.append((sid, kind))

    def release_refused(self, kind):
        self.released.append(kind)

    def stamp_regulation_overview(self):
        return 0

    def clear_stale_failures(self, kind):
        return 0

    def mapstats_coverage(self):
        return {"maps": len(self.todo)}

    def maps_without_headshots(self):
        return len(self.todo)


@pytest.fixture
def clock(monkeypatch):
    now = [T0]
    init = pipeline.Refusals.__init__
    monkeypatch.setattr(pipeline.Refusals, "__init__",
                        lambda self, db, kind, limit=pipeline.REFUSED_LIMIT, now_=None: init(self, db, kind, limit, lambda: now[0]))
    monkeypatch.setattr(pipeline, "self_check_and_save",
                        lambda db, kind, mid, sid, map_id, page: db.stored.append((kind, sid)) or 1)
    return now


def scan(db, door):
    return [pipeline.scrape_mapstats(db, lambda: door, kind) for kind in ("overview", "economy")]


def test_refused_pages_are_asked_once_and_left_alone_longer_each_time(clock):
    db, door = StubDb(), Door()
    assert scan(db, door) == [(0, 2), (0, 0)]                    # two pages in a row, one question each; economy not at all
    assert [tries for _, tries in door.asked] == [1, 1] and not db.failed
    waits = []
    for _ in range(6):                                           # then one single question after each pause
        until = datetime.fromisoformat(json.loads(db.state["refused:overview"])["until"])
        waits.append((until - clock[0]).total_seconds() / 3600)
        n = len(door.asked)
        clock[0] = until - timedelta(minutes=1)
        assert scan(db, door) == [(0, 0), (0, 0)] and len(door.asked) == n
        clock[0] = until
        scan(db, door)
        assert len(door.asked) == n + 1
    assert waits == [2, 4, 8, 12, 12, 12]
    assert len({u for u, _ in door.asked[1:6]}) == 5             # another page each time: one bad page never stands for all
    st = json.loads(db.state["refused:overview"])
    assert st["refused"] == 8 and st["since"] == T0.isoformat()


def test_it_starts_again_by_itself_when_the_pages_open(clock):
    db, door = StubDb(), Door()
    scan(db, door)
    clock[0] += timedelta(hours=2)
    door.shut = False
    assert scan(db, door) == [(5, 0), (5, 0)]
    assert json.loads(db.state["refused:overview"]) == {"refused": 0, "since": None, "until": None}
    assert db.released == ["overview"]


def test_one_refused_page_among_open_ones_waits_alone(clock):
    db = StubDb()
    door = Door(shut={pipeline.HLTV + db.todo[0][2]})
    assert pipeline.scrape_mapstats(db, lambda: door, "overview") == (4, 1)
    assert db.failed == [(900, "overview")]                      # its own wait, as before
    assert not pipeline.Refusals(db, "overview").paused


def test_a_lone_page_refused_once_is_no_pause_yet(clock):
    db, door = StubDb(1), Door()
    assert scan(db, door) == [(0, 1), (0, 1)] and not pipeline.Refusals(db, "overview").paused
    scan(db, door)
    assert pipeline.Refusals(db, "overview").paused              # the count goes on from scan to scan


@pytest.mark.parametrize("error", [SkippedError("whole runner blocked"), NoBrowserError("FlareSolverr unreachable")])
def test_a_scan_that_never_asked_hltv_counts_nothing(clock, error):
    class Down(Door):
        def get_gently(self, url, wait_for=None, tries=1):
            self.asked.append(url)
            raise error

    db, door = StubDb(), Down()
    assert pipeline.scrape_mapstats(db, lambda: door, "overview") == (0, 0)
    assert len(door.asked) == 1 and not db.failed and "refused:overview" not in db.state
    result = json.loads(db.state["map-scan:overview"])
    assert result["unread"] == 5 and result["reason"] == type(error).__name__
    assert result["stored"] == result["refused"] == result["failed"] == 0


def test_the_count_is_told_as_refused(clock, caplog):
    db = StubDb()
    pipeline.log_coverage(db)
    assert "refused" not in caplog.text
    scan(db, Door())
    with caplog.at_level("WARNING"):
        pipeline.log_coverage(db)
    assert "mapstats refused: 5 maps have no headshot count: HLTV refused 2 times in a row since 2026-12-24T12:00" in caplog.text


def test_unreadable_state_is_no_pause():
    db = StubDb()
    for bad in ("{", "[]", '{"until": "soon"}', '{"refused": "x"}'):
        db.state["refused:overview"] = bad
        assert not pipeline.Refusals(db, "overview").paused


def test_weapon_pages_follow_the_same_rule(clock):
    class Weapons(StubDb):
        def weapons_todo(self, **k):
            return [(i, f"p{i}") for i in range(1, 9)]

        def played_within(self, days):
            return set()

        def mark_weapons_failed(self, *a, **k):
            self.failed.append(a)

        def save_weapons(self, pid, kills, start, end):
            self.stored.append(pid)

        def awp_summary(self):
            return []

    db, door = Weapons(), Door()
    kw = dict(today=date(2026, 12, 24))
    assert pipeline.scrape_weapons(db, lambda: door, **kw) == (0, 3) and not db.failed
    assert pipeline.scrape_weapons(db, lambda: door, **kw) == (0, 0) and len(door.asked) == 3
    clock[0] += timedelta(hours=2)
    assert pipeline.scrape_weapons(db, lambda: door, **kw) == (0, 1) and door.asked[-1][1] == 1
    clock[0] += timedelta(hours=4)
    pages = FakeFetcher({pipeline.weapons_url(i, f"p{i}", date(2026, 9, 25), date(2026, 12, 24)): load("weapons_karrigan.html")
                         for i in range(1, 9)})
    assert pipeline.scrape_weapons(db, lambda: pages, **kw) == (8, 0) and db.released == ["weapons"]


# ------------------------------------------------------------------------------------------------- the browsers
def _backend(answers, log, name):
    class B(browser._BaseFetcher):
        def start(self): log.append(f"{name}:start")
        def close(self): log.append(f"{name}:close")

        def _get(self, url, wait_for=None):
            log.append(f"{name}:{url}")
            a = answers.pop(0)
            if isinstance(a, Exception):
                raise a
            return a
    return B


def _auto(monkeypatch, **backends):
    monkeypatch.setattr(browser, "BACKENDS", backends)
    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    return browser.FallbackFetcher(BrowserOptions(), order=list(backends))


def test_a_refused_page_is_loaded_once_by_one_browser_and_stops_nothing_else(monkeypatch):
    log = []
    f = _auto(monkeypatch, a=_backend([BlockedError("403")] * 3 + ["<html>match</html>"], log, "a"), b=_backend([], log, "b"))
    with f:
        for page in ("s1", "s2", "s3"):
            with pytest.raises(BlockedError, match="403"):
                f.get_gently(page)
        assert not browser.RUN_BLOCK.active
        assert f.get("match") == "<html>match</html>"            # the pages after them are still read
    assert log == ["a:start", "a:s1", "a:s2", "a:s3", "a:match", "a:close"]


def test_a_browser_of_ours_that_died_is_replaced_and_is_no_refusal(monkeypatch):
    log = []
    f = _auto(monkeypatch, a=_backend([NoBrowserError("unreachable")], log, "a"), b=_backend(["ok"], log, "b"))
    with f:
        assert f.get_gently("s1") == "ok"
    f = _auto(monkeypatch, a=_backend([NoBrowserError("unreachable")], log, "a"))
    with f, pytest.raises(NoBrowserError):
        f.get_gently("s1")


@pytest.fixture
def service():
    """Our own FlareSolverr, on this machine: it opens a session and then answers, or never answers, ``hang``."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    orders, over = [], threading.Event()

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            order = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            orders.append(order["cmd"])
            if order["cmd"] in srv.hang:
                over.wait(10)
                return
            body = json.dumps({"status": "ok", "session": "s"}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.hang, srv.orders, srv.url = {"request.get"}, orders, f"http://127.0.0.1:{srv.server_port}/v1"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    over.set()
    srv.shutdown()
    srv.server_close()


def _solver(url):       # ``_call`` waits 30 s longer than ``timeout``: one second here
    return browser.FlareSolverrFetcher(BrowserOptions(flaresolverr_url=url, timeout=-29, delay=(0, 0)))


def test_a_solver_that_hangs_on_the_page_has_asked_hltv(service, monkeypatch):
    log = []
    f = _auto(monkeypatch, a=lambda o: _solver(service.url), b=_backend(["<html>"], log, "b"))
    with f:
        with pytest.raises(BlockedError) as e:
            f.get_gently("s1")
        assert pipeline.is_refusal(e.value)
    assert not log and service.orders.count("request.get") == 1      # no other browser asks for the same page again


def test_a_solver_that_opens_no_session_or_is_gone_has_asked_nothing(service, monkeypatch):
    service.hang = {"sessions.create"}
    with pytest.raises(NoBrowserError):
        _solver(service.url).start()
    assert "request.get" not in service.orders
    service.hang, log = set(), []
    f = _auto(monkeypatch, a=lambda o: _solver(service.url), b=_backend(["ok"], log, "b"))
    with f:
        f.current.options.flaresolverr_url = "http://127.0.0.1:9/v1"         # nobody listens there any more
        assert f.get_gently("s1") == "ok" and "b:s1" in log
    assert "request.get" not in service.orders


def test_nothing_is_asked_while_the_whole_runner_is_blocked(monkeypatch):
    log = []
    f = _auto(monkeypatch, a=_backend([], log, "a"))
    browser.RUN_BLOCK.failed(), browser.RUN_BLOCK.failed()
    with f, pytest.raises(SkippedError):
        f.get_gently("s1")
    assert log == ["a:start", "a:close"]


def test_what_counts_as_a_refusal():
    assert pipeline.is_refusal(BlockedError("403"))
    for e in (NotFoundError("404"), SkippedError("x"), NoBrowserError("x"), ValueError("x"), "<html>"):
        assert not pipeline.is_refusal(e)


# ------------------------------------------------------------------------------------------------- the database
def test_waiting_pages_are_due_when_the_door_opens_and_the_check_says_refused(db):
    from test_mapstats import _k27

    from hltv_scraper.validate import health_check

    m, nuke = _k27(db)
    count = lambda code: next(c for c in health_check(db) if c["check"] == code)["count"]      # noqa: E731
    assert count("mapstats_refused") == 0                        # not read yet is not refused
    db.mark_mapstats_failed(nuke.mapstats_id, "overview", "BlockedError: challenge")        # what earlier scans left behind
    assert len(db.mapstats_todo("overview")) == 2
    door = Door()
    assert pipeline.scrape_mapstats(db, lambda: door, "overview") == (0, 2)
    assert count("mapstats_refused") == db.maps_without_headshots() == 3
    assert pipeline.scrape_mapstats(db, lambda: door, "overview") == (0, 0) and len(door.asked) == 2
    gate = pipeline.Refusals(db, "overview")
    gate.opened()
    assert len(db.mapstats_todo("overview")) == 3 and count("mapstats_refused") == 0
    url = pipeline.HLTV + nuke.mapstats_url
    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)[0] == 1


def test_players_held_back_by_refusals_are_due_again(db):
    from test_mapstats import _k27

    _k27(db)
    for pid in db.frame("SELECT DISTINCT playerid FROM player_stats")["playerid"].tolist():
        for _ in range(6):
            db.mark_weapons_failed(int(pid), "BlockedError: skipped")
    assert db.weapons_todo(days=100000) == []
    assert db.release_refused("weapons") > 0 and db.weapons_todo(days=100000)
