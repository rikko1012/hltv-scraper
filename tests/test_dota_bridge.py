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


NOT_FOUND = "<html><head><title>404 - Page not found</title></head><body>Not found</body></html>"


def test_a_removed_page_is_page_gone_not_a_block(fake_backends, monkeypatch):
    """2026-12-04: DLTV removed an open qualifier's series pages; the 404 was read as a bot
    check, every backend was tried and the whole scan ended as blocked."""
    from dota.hltv_bridge import PageGone

    def missing(self, url, wait_for=None):
        FakeBackend.log.append(("get", self.name))
        raise browser.NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}", NOT_FOUND)

    monkeypatch.setattr(FakeBackend, "get", missing)
    with DltvFallbackFetcher(BrowserOptions(backend="auto")) as f:
        with pytest.raises(PageGone, match="HTTP 404"):
            f.get("https://dltv.org/matches/429255/x")
        assert f.name == "scrapling"  # the backend is fine: it was not switched
    assert [e for e in FakeBackend.log if e[0] == "start"] == [("start", "scrapling")]
    with pytest.raises(PageGone):
        DltvFetcher(FakeBackend(BrowserOptions(backend="scrapling"))).get("https://dltv.org/matches/1/x")


def test_a_404_that_shows_the_gate_is_still_a_block(fake_backends, monkeypatch):
    def gated(self, url, wait_for=None):
        raise browser.NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}", GATE)

    monkeypatch.setattr(FakeBackend, "get", gated)
    with DltvFallbackFetcher(BrowserOptions(backend="auto")) as f:
        with pytest.raises(BlockedError, match="no browser backend could get through"):
            f.get("https://dltv.org/matches/429255/x")
    with pytest.raises(BlockedError):
        DltvFetcher(FakeBackend(BrowserOptions(backend="scrapling"))).get("https://dltv.org/matches/1/x")


def test_not_found_error_is_a_blocked_error_for_hltv():
    """The HLTV scans catch BlockedError and must keep treating a 404 as before."""
    e = browser.NotFoundError("HTTP 404 / Cloudflare challenge for u", NOT_FOUND)
    assert isinstance(e, browser.BlockedError) and e.html == NOT_FOUND


def _scrapling_404(monkeypatch, body=NOT_FOUND):
    class Page:
        status = 404

    Page.body = body.encode()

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
    """HLTV's _BaseFetcher.get takes a 404 for a challenge and reloads it (unchanged for HLTV)."""
    f, session, slept = _scrapling_404(monkeypatch)
    with pytest.raises(BlockedError):
        f.get("https://dltv.org/matches/1/x")
    assert session.calls == f.options.challenge_retries + 1 and slept == [5, 10]


def test_a_removed_page_through_the_real_fetcher_is_one_load_and_no_sleep(monkeypatch):
    from dota.hltv_bridge import PageGone, _fast_404

    f, session, slept = _scrapling_404(monkeypatch)
    with pytest.raises(PageGone):
        DltvFetcher(_fast_404(f), retry_wait=0).get("https://dltv.org/matches/1/x")
    assert session.calls == 1 and slept == []
    wrapped = f._get
    assert _fast_404(f) is f and f._get is wrapped  # wrapped once, on the instance only
    assert "_dltv_fast_404" not in vars(browser.ScraplingFetcher)


def test_a_404_gate_through_the_real_fetcher_is_still_a_block(monkeypatch):
    from dota.hltv_bridge import _fast_404

    f, session, slept = _scrapling_404(monkeypatch, GATE)
    with pytest.raises(BlockedError):
        DltvFetcher(_fast_404(f), retry_wait=0).get("https://dltv.org/matches/1/x")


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


@pytest.mark.parametrize("status,html,expect", [(404, NOT_FOUND, "gone"), (404, GATE, "blocked"),
                                                (200, PAGE, "page")])
def test_camoufox_reads_the_status(monkeypatch, status, html, expect):
    from dota.hltv_bridge import PageGone, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.CamoufoxFetcher(BrowserOptions(backend="camoufox", delay=(0, 0)))
    f._page = _Page(status, html)
    fetcher = DltvFetcher(_fast_404(f), retry_wait=0)
    if expect == "page":
        assert fetcher.get("https://dltv.org/results") == PAGE
        assert fetcher.get("https://dltv.org/matches") == PAGE
    else:
        with pytest.raises(PageGone if expect == "gone" else BlockedError) as e:
            fetcher.get("https://dltv.org/matches/1/x")
        assert expect == "gone" or not isinstance(e.value, PageGone)
    assert len(f._page.handlers) == 1  # one listener per page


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
    from dota.hltv_bridge import PageGone, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.SeleniumFirefoxFetcher(BrowserOptions(backend="selenium-firefox", delay=(0, 0)))
    f._driver = _Driver(status, NOT_FOUND if expect == "gone" else PAGE)
    fetcher = DltvFetcher(_fast_404(f), retry_wait=0)
    if expect == "gone":
        with pytest.raises(PageGone):
            fetcher.get("https://dltv.org/matches/1/x")
    else:  # unknown status: exactly as before
        assert fetcher.get("https://dltv.org/results") == PAGE


def test_selenium_404_behind_a_challenge_title_is_page_gone(monkeypatch):
    """The Selenium wait gives up on a challenge-looking title; a 404 that is not DLTV's gate wins."""
    pytest.importorskip("selenium")
    from dota.hltv_bridge import PageGone, _fast_404

    monkeypatch.setattr(browser.time, "sleep", lambda s: None)
    f = browser.SeleniumFirefoxFetcher(BrowserOptions(backend="selenium-firefox", delay=(0, 0), timeout=0.01))
    f._driver = _Driver(404, NOT_FOUND, title="Just a moment...")
    with pytest.raises(PageGone):
        DltvFetcher(_fast_404(f), retry_wait=0).get("https://dltv.org/matches/1/x")


def test_auto_wraps_every_backend_it_moves_to(monkeypatch):
    from dota.hltv_bridge import PageGone

    made = []

    class Backend(browser._BaseFetcher):
        def start(self):
            made.append(self)

        def close(self):
            pass

        def _get(self, url, wait_for=None):
            raise browser.NotFoundError(f"HTTP 404 / Cloudflare challenge for {url}", NOT_FOUND)

    for name in DLTV_ORDER:
        monkeypatch.setitem(browser.BACKENDS, name, Backend)
    monkeypatch.setattr(DltvFallbackFetcher, "_available", lambda self, name: True)
    slept = []
    monkeypatch.setattr(browser.time, "sleep", slept.append)
    with DltvFallbackFetcher(BrowserOptions(delay=(0, 0))) as f:
        with pytest.raises(PageGone):
            f.get("https://dltv.org/matches/1/x")
    assert len(made) == 1 and made[0]._dltv_fast_404 and slept == []
