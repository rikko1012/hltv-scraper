"""Reuse the HLTV page fetchers for dltv.org without changing them.

DLTV is not behind Cloudflare but has its own bot gate ("Checking your browser..." /
"Please confirm you are human"). The HLTV fetchers only recognise Cloudflare's titles, so they
would hand the gate page back as if it were the real page. The wrappers here turn a gate page
into a ``BlockedError``, which makes ``auto`` move on to the next backend exactly like a
Cloudflare block does on HLTV. Nothing in ``hltv_scraper`` is modified.
"""

from __future__ import annotations

import argparse
import logging
import re
import time
from typing import Callable

from hltv_scraper.browser import (  # noqa: F401  (re-exported for the collector)
    AUTO_ORDER,
    BACKENDS,
    BlockedError,
    BrowserOptions,
    FallbackFetcher,
    make_fetcher,
)

log = logging.getLogger(__name__)

# Scrapling got through DLTV's gate in testing; FlareSolverr is only tried when it answers.
DLTV_ORDER = ["scrapling", "flaresolverr", "camoufox", "uc"]

_GATE_TITLES = ("checking your browser", "please confirm you are human")

# HLTV's scrapling and FlareSolverr fetchers raise BlockedError("HTTP <status> / Cloudflare
# challenge for <url>") for every status >= 400. A plain 404 is DLTV saying the page does not
# exist (a match it deleted but still lists, 2026-12-04): Cloudflare and DLTV's own gate answer
# 403 / 503, never 404. Treating it as a block ended whole scans after two 90 s cool-downs.
_NOT_FOUND = re.compile(r"HTTP 404 / ")


class PageNotFound(Exception):
    """DLTV answered HTTP 404 for this page: the page's own failure (counted towards its
    attempts), not a bot check. Deliberately not a BlockedError."""


def _not_found(error: BaseException, url: str) -> PageNotFound | None:
    if _NOT_FOUND.match(str(error)):
        return PageNotFound(f"DLTV has no page at {url} (HTTP 404): removed or renamed")
    return None


def _is_gate(html: str) -> bool:
    """dota.dltv.is_gate, imported lazily so this module works while the parser is absent;
    falls back to the same title/marker check."""
    try:
        from .dltv import is_gate
    except ImportError:
        is_gate = None
    if is_gate is not None:
        return is_gate(html)
    lower = html[:20000].lower()
    start = lower.find("<title")
    title = lower[start: lower.find("</title>", start)] if start != -1 else ""
    return any(t in title for t in _GATE_TITLES) or 'id="challenge-data"' in lower


class DltvFetcher:
    """Wraps any HLTV fetcher; a DLTV gate page is retried ``retries`` times, then raises
    ``BlockedError`` instead of being returned as content."""

    def __init__(self, inner, retries: int = 1, retry_wait: float = 5.0):
        self.inner = inner
        self.retries = retries
        self.retry_wait = retry_wait

    def __enter__(self):
        self.inner.__enter__()
        return self

    def __exit__(self, *exc):
        self.inner.__exit__(*exc)

    def get(self, url: str, wait_for: str | None = None) -> str:
        for attempt in range(self.retries + 1):
            try:
                html = self.inner.get(url, wait_for)
            except BlockedError as e:
                gone = _not_found(e, url)
                if gone is not None:
                    raise gone from None
                raise
            if not _is_gate(html):
                return html
            if attempt < self.retries:
                log.info("DLTV gate on %s - retrying (%d/%d)", url, attempt + 1, self.retries)
                time.sleep(self.retry_wait * (attempt + 1))
        raise BlockedError(f"DLTV bot check did not clear for {url}")


class DltvFallbackFetcher(FallbackFetcher):
    """``auto`` for DLTV: like HLTV's FallbackFetcher, but a DLTV gate page also counts as a
    block, so the next backend is tried."""

    def __init__(self, options: BrowserOptions, order: list[str] | None = None):
        super().__init__(options, order or DLTV_ORDER)

    def get(self, url: str, wait_for: str | None = None) -> str:
        if self.current is None:  # every backend failed on an earlier page
            self._advance()
        while True:
            try:
                html = self.current.get(url, wait_for)
                if _is_gate(html):
                    raise BlockedError(f"DLTV bot check on {url}")
                return html
            except BlockedError as e:
                gone = _not_found(e, url)
                if gone is not None:  # the page is gone: another backend would not find it either
                    raise gone from None
                log.warning("%s blocked on %s (%s) - switching backend", self.name, url, e)
                self._advance()  # raises BlockedError once every backend has failed


def make_dltv_fetcher(options: BrowserOptions):
    if options.backend == "auto":
        return DltvFallbackFetcher(options)
    return DltvFetcher(make_fetcher(options))


def fetcher_factory(options: BrowserOptions) -> Callable[[], object]:
    """A zero-argument callable making a fresh fetcher: one per worker thread / retry."""
    return lambda: make_dltv_fetcher(options)


def add_browser_args(parser: argparse.ArgumentParser) -> None:
    """The same browser flags as hltv-scraper."""
    g = parser.add_argument_group("browser")
    g.add_argument("--browser", default="auto", choices=["auto", *BACKENDS],
                   help="browser backend (default: auto - the first one that gets through, "
                        f"in the order {', '.join(DLTV_ORDER)})")
    g.add_argument("--headful", action="store_true", help="show the browser window")
    g.add_argument("--proxies", metavar="FILE", help="proxy list, one host:port[:user:pass] per line")
    g.add_argument("--user-agents", metavar="FILE", help="JSON list of user agents to rotate")
    g.add_argument("--cookies", metavar="FILE", help="JSON list of cookies")
    g.add_argument("--delay", type=float, nargs=2, default=(1.0, 2.5), metavar=("MIN", "MAX"),
                   help="random pause between requests, seconds (default 1.0 2.5)")
    g.add_argument("--timeout", type=float, default=45.0, help="page load timeout, seconds")
    g.add_argument("--flaresolverr-url", default=None,
                   help="FlareSolverr endpoint (default: $FLARESOLVERR_URL or http://localhost:8191/v1)")


def options_from_args(args) -> BrowserOptions:
    return BrowserOptions.load(
        backend=args.browser,
        headless=not args.headful,
        proxy_file=args.proxies,
        user_agents_file=args.user_agents,
        cookies_file=args.cookies,
        timeout=args.timeout,
        delay=tuple(args.delay),
        **({"flaresolverr_url": args.flaresolverr_url} if args.flaresolverr_url else {}),
    )
