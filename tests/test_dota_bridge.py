"""dota.hltv_bridge: DLTV's own bot gate counts as a block, without changing hltv_scraper."""

import argparse

import pytest

from dota import hltv_bridge
from dota.hltv_bridge import (
    DLTV_ORDER,
    BlockedError,
    BrowserOptions,
    DltvFallbackFetcher,
    DltvFetcher,
    add_browser_args,
    fetcher_factory,
    make_dltv_fetcher,
    options_from_args,
)
from hltv_scraper import browser

GATE = "<html><head><title>Checking your browser...</title></head><body><div id='challenge-data'></div></body></html>"
HUMAN = "<html><head><title>Please confirm you are human</title></head><body></body></html>"
PAGE = "<html><head><title>DLTV - Dota 2 matches</title></head><body>matches</body></html>"


class FakeBackend:
    """Stands in for an HLTV backend class: BACKENDS[name](options) -> fetcher."""

    pages: dict = {}
    log: list = []

    def __init__(self, options):
        self.options = options
        self.name = options.backend

    def __enter__(self):
        FakeBackend.log.append(("start", self.name))
        return self

    def __exit__(self, *exc):
        FakeBackend.log.append(("close", self.name))

    def get(self, url, wait_for=None):
        FakeBackend.log.append(("get", self.name))
        return FakeBackend.pages[self.name]


@pytest.fixture
def fake_backends(monkeypatch):
    FakeBackend.log = []
    for name in ("scrapling", "flaresolverr", "camoufox", "uc"):
        monkeypatch.setitem(browser.BACKENDS, name, FakeBackend)
    monkeypatch.setattr(DltvFallbackFetcher, "_available", lambda self, name: True)
    return FakeBackend


def test_gate_detection():
    assert hltv_bridge._is_gate(GATE)
    assert hltv_bridge._is_gate(HUMAN)
    assert not hltv_bridge._is_gate(PAGE)


def test_fallback_switches_backend_on_dltv_gate(fake_backends):
    fake_backends.pages = {"scrapling": GATE, "flaresolverr": HUMAN, "camoufox": PAGE, "uc": PAGE}
    with DltvFallbackFetcher(BrowserOptions(delay=(0, 0))) as f:
        assert f.get("https://dltv.org/matches") == PAGE
        assert f.name == "camoufox"
        assert f.get("https://dltv.org/results") == PAGE  # stays on the working backend
    starts = [n for kind, n in fake_backends.log if kind == "start"]
    assert starts == ["scrapling", "flaresolverr", "camoufox"]
    assert ("close", "scrapling") in fake_backends.log


def test_fallback_raises_when_every_backend_is_gated(fake_backends):
    fake_backends.pages = dict.fromkeys(DLTV_ORDER, GATE)
    with DltvFallbackFetcher(BrowserOptions(delay=(0, 0))) as f:
        with pytest.raises(BlockedError):
            f.get("https://dltv.org/matches")


def test_default_order_starts_with_scrapling(fake_backends):
    assert DLTV_ORDER[0] == "scrapling"
    f = DltvFallbackFetcher(BrowserOptions())
    assert f.all == DLTV_ORDER
    assert browser.AUTO_ORDER[0] == "flaresolverr"  # HLTV's own order is left alone


def test_dltv_fetcher_raises_on_gate():
    class Inner:
        def __init__(self, pages):
            self.pages, self.calls, self.entered = list(pages), 0, False

        def __enter__(self):
            self.entered = True
            return self

        def __exit__(self, *exc):
            self.entered = False

        def get(self, url, wait_for=None):
            self.calls += 1
            return self.pages.pop(0)

    inner = Inner([GATE, GATE])
    with DltvFetcher(inner, retries=1, retry_wait=0) as f:
        assert inner.entered
        with pytest.raises(BlockedError):
            f.get("https://dltv.org/matches")
    assert inner.calls == 2 and not inner.entered

    inner = Inner([GATE, PAGE])  # the gate clears on the retry
    assert DltvFetcher(inner, retries=1, retry_wait=0).get("https://dltv.org/matches") == PAGE


def test_make_dltv_fetcher_and_factory(fake_backends):
    assert isinstance(make_dltv_fetcher(BrowserOptions(backend="auto")), DltvFallbackFetcher)
    f = make_dltv_fetcher(BrowserOptions(backend="scrapling"))
    assert isinstance(f, DltvFetcher) and isinstance(f.inner, FakeBackend)
    factory = fetcher_factory(BrowserOptions(backend="uc"))
    a, b = factory(), factory()
    assert a is not b and a.inner.name == "uc"
    with pytest.raises(ValueError):
        make_dltv_fetcher(BrowserOptions(backend="nope"))


def test_browser_args_round_trip(tmp_path):
    parser = argparse.ArgumentParser()
    add_browser_args(parser)
    args = parser.parse_args([])
    assert args.browser == "auto" and tuple(args.delay) == (1.0, 2.5) and args.timeout == 45.0
    (tmp_path / "p.txt").write_text("1.2.3.4:8080\n")
    args = parser.parse_args(["--browser", "scrapling", "--headful", "--delay", "0", "1",
                              "--timeout", "10", "--proxies", str(tmp_path / "p.txt"),
                              "--flaresolverr-url", "http://fs:8191/v1"])
    opts = options_from_args(args)
    assert opts.backend == "scrapling" and not opts.headless
    assert opts.delay == (0.0, 1.0) and opts.timeout == 10.0
    assert opts.proxies == ["1.2.3.4:8080"] and opts.flaresolverr_url == "http://fs:8191/v1"


NOT_FOUND = "HTTP 404 / Cloudflare challenge for https://dltv.org/matches/1/x"


class RaisingInner:
    def __init__(self, error):
        self.error, self.calls = error, 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def get(self, url, wait_for=None):
        self.calls += 1
        raise self.error


def test_a_404_is_page_not_found_not_a_block():
    from dota.hltv_bridge import PageNotFound

    inner = RaisingInner(BlockedError(NOT_FOUND))
    with pytest.raises(PageNotFound, match="HTTP 404") as e:
        DltvFetcher(inner, retry_wait=0).get("https://dltv.org/matches/1/x")
    assert not isinstance(e.value, BlockedError) and inner.calls == 1
    for status in (403, 503, 429):  # Cloudflare / DLTV's gate / rate limit: still a block
        with pytest.raises(BlockedError):
            DltvFetcher(RaisingInner(BlockedError(f"HTTP {status} / Cloudflare challenge for u")),
                        retry_wait=0).get("u")
    with pytest.raises(BlockedError):  # "HTTP 4040" or a message merely mentioning 404 is not it
        DltvFetcher(RaisingInner(BlockedError("FlareSolverr: HTTP 404 / x")), retry_wait=0).get("u")


def test_hltv_fetchers_still_word_a_404_the_way_the_bridge_reads_it(monkeypatch):
    """Pins hltv_scraper's message (not changed here): a 404 from scrapling is recognised."""
    from dota.hltv_bridge import _not_found

    class Page:
        status, body = 404, b"<html><head><title>404</title></head></html>"

    class Session:
        def fetch(self, url, **kw):
            return Page()

    f = browser.ScraplingFetcher(BrowserOptions(backend="scrapling", delay=(0, 0)))
    f._session = Session()
    with pytest.raises(BlockedError) as e:
        f._get("https://dltv.org/matches/1/x")
    assert _not_found(e.value, "https://dltv.org/matches/1/x") is not None


def test_auto_does_not_switch_backend_on_a_404(fake_backends, monkeypatch):
    from dota.hltv_bridge import PageNotFound

    def get(self, url, wait_for=None):
        FakeBackend.log.append(("get", self.name))
        raise BlockedError(NOT_FOUND)

    monkeypatch.setattr(FakeBackend, "get", get)
    f = DltvFallbackFetcher(BrowserOptions(backend="auto"))
    with pytest.raises(PageNotFound):
        f.get("https://dltv.org/matches/1/x")
    assert [e for e in FakeBackend.log if e[0] == "get"] == [("get", "scrapling")]
    assert f.name == "scrapling"  # the backend stays for the next page


def _scrapling_404(monkeypatch):
    class Page:
        status, body = 404, b"<html><head><title>404</title></head></html>"

    class Session:
        calls = 0

        def fetch(self, url, **kw):
            Session.calls += 1
            return Page()

    slept = []
    monkeypatch.setattr(browser.time, "sleep", slept.append)
    f = browser.ScraplingFetcher(BrowserOptions(backend="scrapling", delay=(0, 0)))
    f._session = Session()
    return f, Session, slept


def test_without_the_bridge_hltv_reloads_a_404_with_sleeps(monkeypatch):
    """What production did before: HLTV's _BaseFetcher.get takes the 404 for a challenge."""
    f, session, slept = _scrapling_404(monkeypatch)
    with pytest.raises(BlockedError):
        f.get("https://dltv.org/matches/1/x")
    assert session.calls == f.options.challenge_retries + 1 and slept == [5, 10]


def test_a_404_through_the_real_hltv_fetcher_is_one_load_and_no_sleep(monkeypatch):
    from dota.hltv_bridge import PageNotFound, _fast_404

    f, session, slept = _scrapling_404(monkeypatch)
    with pytest.raises(PageNotFound):
        DltvFetcher(_fast_404(f), retry_wait=0).get("https://dltv.org/matches/1/x")
    assert session.calls == 1 and slept == []
    assert _fast_404(f) is f and f._get.__name__ == "_get"  # wrapped once, on the instance only
    assert "_get" not in vars(browser.ScraplingFetcher) or browser.ScraplingFetcher._get is not f._get


def test_flaresolverr_404_wording_is_recognised_too(monkeypatch):
    from dota.hltv_bridge import _not_found

    f = browser.FlareSolverrFetcher(BrowserOptions(backend="flaresolverr", delay=(0, 0)))
    f._session, f._pages = "s1", 0
    monkeypatch.setattr(f, "_call", lambda payload: {
        "solution": {"status": 404, "response": "<html><head><title>404</title></head></html>"}})
    with pytest.raises(BlockedError) as e:
        f._get("https://dltv.org/matches/1/x")
    assert _not_found(e.value, "https://dltv.org/matches/1/x") is not None


class _Response:
    def __init__(self, page, status):
        self.status, self.frame = status, page.main_frame
        self.request = type("Req", (), {"is_navigation_request": lambda self: True})()


class _Page:
    """Enough of a Playwright page for CamoufoxFetcher._get."""

    def __init__(self, status, html):
        self.status, self.html, self.handlers, self.main_frame = status, html, [], object()

    def on(self, event, handler):
        assert event == "response"
        self.handlers.append(handler)

    def goto(self, url, **kw):
        for h in self.handlers:
            h(_Response(self, self.status))

    def title(self):
        return "DLTV"

    def content(self):
        return self.html


@pytest.mark.parametrize("status", [404, 200])
def test_camoufox_404_is_page_not_found(monkeypatch, status):
    from dota.hltv_bridge import PageNotFound, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.CamoufoxFetcher(BrowserOptions(backend="camoufox", delay=(0, 0)))
    f._page = _Page(status, GATE if status == 404 else PAGE)
    fetcher = DltvFetcher(_fast_404(f), retry_wait=0)
    if status == 404:  # DLTV's 404 looked like its gate to camoufox (2026-12-04): not a block
        with pytest.raises(PageNotFound):
            fetcher.get("https://dltv.org/matches/1/x")
    else:
        assert fetcher.get("https://dltv.org/results") == PAGE
        assert fetcher.get("https://dltv.org/matches") == PAGE
    assert len(f._page.handlers) == 1  # one listener per page


def test_auto_wraps_every_backend_it_moves_to(monkeypatch):
    made = []

    class Backend(browser._BaseFetcher):
        def start(self):
            made.append(self)

        def close(self):
            pass

        def _get(self, url, wait_for=None):
            raise BlockedError(f"HTTP 404 / Cloudflare challenge for {url}")

    for name in DLTV_ORDER:
        monkeypatch.setitem(browser.BACKENDS, name, Backend)
    monkeypatch.setattr(DltvFallbackFetcher, "_available", lambda self, name: True)
    slept = []
    monkeypatch.setattr(browser.time, "sleep", slept.append)
    from dota.hltv_bridge import PageNotFound

    with DltvFallbackFetcher(BrowserOptions(delay=(0, 0))) as f:
        with pytest.raises(PageNotFound):
            f.get("https://dltv.org/matches/1/x")
    assert len(made) == 1 and made[0]._dltv_fast_404 and slept == []


class _Driver:
    def __init__(self, status, html, title="DLTV"):
        self.status, self.page_source, self.title = status, html, title

    def get(self, url):
        pass

    def execute_script(self, script):
        assert "responseStatus" in script
        if isinstance(self.status, Exception):
            raise self.status
        return self.status


@pytest.mark.parametrize("status,expect", [(404, "gone"), (200, "page"), (None, "page"),
                                           (RuntimeError("no API"), "page")])
def test_selenium_backends_read_the_page_status(monkeypatch, status, expect):
    pytest.importorskip("selenium")
    from dota.hltv_bridge import PageNotFound, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.SeleniumFirefoxFetcher(BrowserOptions(backend="selenium-firefox", delay=(0, 0)))
    f._driver = _Driver(status, PAGE)
    fetcher = DltvFetcher(_fast_404(f), retry_wait=0)
    if expect == "gone":
        with pytest.raises(PageNotFound):
            fetcher.get("https://dltv.org/matches/1/x")
    else:  # unknown status: exactly as before
        assert fetcher.get("https://dltv.org/results") == PAGE


def test_selenium_404_behind_a_challenge_title_is_page_not_found(monkeypatch):
    """uc's own wait gives up on a challenge-looking title; a 404 status still wins."""
    pytest.importorskip("selenium")
    from dota.hltv_bridge import PageNotFound, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.SeleniumFirefoxFetcher(BrowserOptions(backend="selenium-firefox", delay=(0, 0), timeout=0.01))
    f._driver = _Driver(404, GATE, title="Just a moment...")
    with pytest.raises(PageNotFound):
        DltvFetcher(_fast_404(f), retry_wait=0).get("https://dltv.org/matches/1/x")
