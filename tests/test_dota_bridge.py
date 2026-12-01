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
