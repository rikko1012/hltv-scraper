import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from hltv_scraper.browser import BlockedError, BrowserOptions, make_fetcher


class FakeFlareSolverr(BaseHTTPRequestHandler):
    calls: list = []

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeFlareSolverr.calls.append(payload)
        if payload["cmd"] == "sessions.create":
            body = {"status": "ok", "session": "s1"}
        elif payload["cmd"] == "sessions.destroy":
            body = {"status": "ok"}
        elif "timeout" in payload["url"]:  # real FlareSolverr: HTTP 500 when a challenge times out
            data = json.dumps({"status": "error", "message": "Error solving the challenge. Timeout after 45.0 seconds."}).encode()
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        elif "blocked" in payload["url"]:
            body = {"status": "ok", "solution": {"status": 403, "response": "<title>Just a moment...</title>"}}
        else:
            body = {"status": "ok", "solution": {"status": 200, "response": "<html>ok</html>"}}
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def flaresolverr():
    server = HTTPServer(("127.0.0.1", 0), FakeFlareSolverr)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeFlareSolverr.calls = []
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


def test_flaresolverr_session_lifecycle(flaresolverr):
    opts = BrowserOptions(backend="flaresolverr", flaresolverr_url=flaresolverr, delay=(0, 0), challenge_retries=0)
    with make_fetcher(opts) as fetcher:
        assert fetcher.get("https://www.hltv.org/results") == "<html>ok</html>"
        with pytest.raises(BlockedError):
            fetcher.get("https://www.hltv.org/blocked")
    cmds = [c["cmd"] for c in FakeFlareSolverr.calls]
    assert cmds == ["sessions.create", "request.get", "request.get", "sessions.destroy"]
    assert FakeFlareSolverr.calls[1]["session"] == "s1"


def test_flaresolverr_session_is_replaced_every_n_pages(flaresolverr, monkeypatch):
    """Long backfill runs: the session's browser is replaced every SESSION_PAGES pages so its
    memory stays bounded (GitHub shut down 7 GB machines running three long-lived sessions)."""
    from hltv_scraper.browser import FlareSolverrFetcher

    monkeypatch.setattr(FlareSolverrFetcher, "SESSION_PAGES", 2)
    opts = BrowserOptions(backend="flaresolverr", flaresolverr_url=flaresolverr, delay=(0, 0), challenge_retries=0)
    with make_fetcher(opts) as fetcher:
        for _ in range(5):
            assert fetcher.get("https://www.hltv.org/results") == "<html>ok</html>"
    cmds = [c["cmd"].split(".")[-1] for c in FakeFlareSolverr.calls]
    assert cmds == ["create", "get", "get", "destroy", "create", "get", "get", "destroy", "create", "get", "destroy"]


def test_options_load(tmp_path):
    (tmp_path / "proxies.txt").write_text("1.2.3.4:8080:user:pa:ss\n# comment\n")
    (tmp_path / "ua.json").write_text(json.dumps([{"ua": "UA1"}, "UA2"]))
    opts = BrowserOptions.load(proxy_file=tmp_path / "proxies.txt", user_agents_file=tmp_path / "ua.json")
    assert opts.pick_proxy() == {"server": "http://1.2.3.4:8080", "username": "user", "password": "pa:ss"}
    assert opts.user_agents == ["UA1", "UA2"]


def test_unknown_backend():
    with pytest.raises(ValueError):
        make_fetcher(BrowserOptions(backend="nope"))


def test_blocked_pages_are_retried(flaresolverr, monkeypatch):
    monkeypatch.setattr("hltv_scraper.browser.time.sleep", lambda s: None)
    opts = BrowserOptions(backend="flaresolverr", flaresolverr_url=flaresolverr, delay=(0, 0), challenge_retries=2)
    with make_fetcher(opts) as fetcher:
        with pytest.raises(BlockedError):
            fetcher.get("https://www.hltv.org/blocked")
    assert [c["cmd"] for c in FakeFlareSolverr.calls].count("request.get") == 3


def test_auto_falls_back_to_the_next_backend(monkeypatch):
    from hltv_scraper import browser

    log = []

    class Blocked:
        def __init__(self, options): pass
        def __enter__(self): log.append("blocked:start"); return self
        def __exit__(self, *exc): log.append("blocked:close")
        def get(self, url, wait_for=None): raise BlockedError("challenge")

    class Missing:
        def __init__(self, options): raise ImportError("not installed")

    class Works:
        def __init__(self, options): pass
        def __enter__(self): log.append("works:start"); return self
        def __exit__(self, *exc): log.append("works:close")
        def get(self, url, wait_for=None): return f"<html>{url}</html>"

    monkeypatch.setattr(browser, "BACKENDS", {"a": Blocked, "b": Missing, "c": Works})
    fetcher = browser.FallbackFetcher(BrowserOptions(), order=["a", "b", "c"])
    with fetcher:
        assert fetcher.get("u1") == "<html>u1</html>"
        assert fetcher.get("u2") == "<html>u2</html>"
        assert fetcher.name == "c"
    assert log == ["blocked:start", "blocked:close", "works:start", "works:close"]

    everything_blocked = browser.FallbackFetcher(BrowserOptions(), order=["a"])
    with pytest.raises(BlockedError), everything_blocked:
        everything_blocked.get("u")


def test_auto_skips_flaresolverr_when_not_running():
    from hltv_scraper import browser

    fetcher = browser.FallbackFetcher(BrowserOptions(flaresolverr_url="http://127.0.0.1:9/v1"))
    assert not fetcher._available("flaresolverr") and fetcher._available("scrapling")


def test_flaresolverr_challenge_timeout_is_a_block_and_gets_a_fresh_session(flaresolverr, monkeypatch):
    # seen live: FlareSolverr answers HTTP 500 on a challenge timeout; that must count as
    # "blocked" (retry / switch backend), not crash the scan
    monkeypatch.setattr("hltv_scraper.browser.time.sleep", lambda s: None)
    opts = BrowserOptions(backend="flaresolverr", flaresolverr_url=flaresolverr, delay=(0, 0), challenge_retries=1)
    with make_fetcher(opts) as fetcher:
        with pytest.raises(BlockedError, match="Timeout after 45"):
            fetcher.get("https://www.hltv.org/matches?timeout")
        assert fetcher.get("https://www.hltv.org/results") == "<html>ok</html>"
    cmds = [c["cmd"] for c in FakeFlareSolverr.calls]
    assert cmds.count("request.get") == 3
    assert cmds.count("sessions.create") == 3  # start + a new session after each failed solve


def test_auto_starts_over_after_every_backend_failed(monkeypatch):
    from hltv_scraper import browser

    pages = iter([BlockedError("challenge"), "<html>ok</html>"])

    class Flaky:
        def __init__(self, options): pass
        def __enter__(self): return self
        def __exit__(self, *exc): pass
        def get(self, url, wait_for=None):
            page = next(pages)
            if isinstance(page, Exception):
                raise page
            return page

    monkeypatch.setattr(browser, "BACKENDS", {"a": Flaky})
    fetcher = browser.FallbackFetcher(BrowserOptions(), order=["a"])
    with fetcher:
        with pytest.raises(BlockedError):
            fetcher.get("https://www.hltv.org/matches")
        assert fetcher.get("https://www.hltv.org/results") == "<html>ok</html>"  # not stuck


def test_flaresolverr_gives_up_on_a_page_after_the_solve_timeout(flaresolverr):
    """2026-12-04: unsolvable challenges held each slow scan for 45 s, 15-19 times; solved ones
    took 20 s at most. The page limit sent to FlareSolverr is the shorter of the two settings."""
    def sent(**options):
        FakeFlareSolverr.calls.clear()
        with make_fetcher(BrowserOptions(backend="flaresolverr", flaresolverr_url=flaresolverr,
                                         delay=(0, 0), **options)) as fetcher:
            fetcher.get("https://www.hltv.org/results")
        return next(c["maxTimeout"] for c in FakeFlareSolverr.calls if c["cmd"] == "request.get")

    assert sent() == 30000                              # default: 30 s, not the 45 s page timeout
    assert sent(timeout=90) == 30000                    # a longer page timeout does not lengthen it
    assert sent(timeout=10) == 10000                    # a shorter one still applies
    assert sent(timeout=90, solve_timeout=60) == 60000  # and it can be raised on purpose



def test_a_runner_cloudflare_blocks_everywhere_stops_trying_every_page(monkeypatch):
    """2026-12-08: an IP ban made every page cost ~6.5 min (three backends, their retries) and the
    scan hit its 60-minute limit. After two pages on which every backend failed, later pages fail
    at once; one page is tried every probe interval and the first success ends the block."""
    from hltv_scraper import browser

    tried, now, blocked = [], [0.0], [True]

    class Backend:
        def __init__(self, options): pass
        def __enter__(self): return self
        def __exit__(self, *exc): pass
        def get(self, url, wait_for=None):
            tried.append(url)
            if blocked[0]:
                raise BlockedError("Cloudflare has blocked this request")
            return "<html>ok</html>"

    monkeypatch.setattr(browser, "BACKENDS", {"a": Backend, "b": Backend})
    monkeypatch.setattr(browser, "RUN_BLOCK", browser.RunBlock(threshold=2, probe_every=600, clock=lambda: now[0]))
    for page in ("p1", "p2"):
        with pytest.raises(BlockedError, match="no browser backend"):
            browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get(page)
    assert tried == ["p1", "p1", "p2", "p2"] and browser.RUN_BLOCK.active
    for page in ("p3", "p4", "p5"):  # a fresh fetcher (another worker / step) is skipped as well
        with pytest.raises(BlockedError, match="blocking every backend"):
            browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get(page)
    assert tried == ["p1", "p1", "p2", "p2"]  # nothing fetched, no waiting

    now[0] = 601  # probe time: one page is tried for real, the next is skipped again
    with pytest.raises(BlockedError, match="no browser backend"):
        browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get("p6")
    with pytest.raises(BlockedError, match="blocking every backend"):
        browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get("p7")
    assert tried[-1] == "p6" and "p7" not in tried

    blocked[0], now[0] = False, 1202  # the block lifted: the probe gets through, everything reads again
    assert browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get("p8") == "<html>ok</html>"
    assert not browser.RUN_BLOCK.active
    assert browser.FallbackFetcher(BrowserOptions(), order=["a", "b"]).get("p9") == "<html>ok</html>"


def test_one_blocked_page_between_good_ones_does_not_start_the_run_block(monkeypatch):
    from hltv_scraper import browser

    results = iter(["ok", "blocked", "ok", "blocked", "ok"])

    class Backend:
        def __init__(self, options): pass
        def __enter__(self): return self
        def __exit__(self, *exc): pass
        def get(self, url, wait_for=None):
            r = next(results)
            if r == "blocked":
                raise BlockedError("challenge")
            return r

    monkeypatch.setattr(browser, "BACKENDS", {"a": Backend})
    f = browser.FallbackFetcher(BrowserOptions(), order=["a"])
    got = []
    for page in range(5):
        try:
            got.append(f.get(f"p{page}"))
        except BlockedError:
            got.append("blocked")
    assert got == ["ok", "blocked", "ok", "blocked", "ok"] and not browser.RUN_BLOCK.active
