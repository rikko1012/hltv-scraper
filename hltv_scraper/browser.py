"""Page fetchers.

HLTV sits behind Cloudflare, so plain HTTP requests get a "Just a moment..."
challenge page. Three browser backends are available:

* ``auto``      - (default) the first backend that works, in the order below,
                  switching to the next one whenever a backend gets blocked
* ``camoufox``  - patched Firefox with fingerprint spoofing
* ``scrapling`` - Scrapling's StealthySession (patchright Chromium) which clicks
                  through Cloudflare's Turnstile challenge itself
* ``flaresolverr`` - a FlareSolverr service (``docker run -p 8191:8191
                  flaresolverr/flaresolverr``); no local browser needed
* ``uc``        - undetected-chromedriver (Chrome)
* ``firefox``   - plain Selenium + headless Firefox

Every fetcher is a context manager exposing ``get(url, wait_for=None) -> html``.
One browser instance is reused for all pages fetched by a fetcher; create one
fetcher per worker thread.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
import random
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

CHALLENGE_TITLES = ("just a moment", "attention required", "access denied")


class BlockedError(RuntimeError):
    """Raised when Cloudflare's challenge page never clears."""


class NotFoundError(BlockedError):
    """HTTP 404 without a challenge page: the page itself is missing. It stays a BlockedError,
    so callers that make no difference (the HLTV scans) behave exactly as before; ``html`` is
    the body that came back, for callers that want to tell a removed page from a block."""

    def __init__(self, message: str, html: str = ""):
        super().__init__(message)
        self.html = html


class SkippedError(BlockedError):
    """The page was not asked for at all: every page is blocked on this runner (RunBlock)."""


class NoBrowserError(BlockedError):
    """Our own side: no browser could be started, or FlareSolverr does not answer. HLTV was not asked."""


class Fetcher(Protocol):
    def get(self, url: str, wait_for: str | None = None) -> str: ...

    def __enter__(self) -> Fetcher: ...

    def __exit__(self, *exc) -> None: ...


@dataclass
class BrowserOptions:
    backend: str = "auto"
    headless: bool = True
    timeout: float = 45.0  # seconds to wait for a page / the challenge to clear
    # FlareSolverr gives up on a page after this long (or ``timeout``, when that is shorter). A
    # challenge it solves takes 12-20 s (51 solves in four scans on 2026-12-04, none over 20.0 s);
    # one it cannot solve used to hold the scan for the full 45 s, 15-19 times per slow scan
    # (11-14 of 22-27 minutes), before the retry with a fresh session got through.
    solve_timeout: float = 30.0
    challenge_retries: int = 2  # reloads when a Cloudflare challenge does not clear
    flaresolverr_url: str = field(
        default_factory=lambda: os.environ.get("FLARESOLVERR_URL", "http://localhost:8191/v1")
    )
    delay: tuple[float, float] = (1.0, 2.5)  # polite random pause between requests
    proxies: list[str] = field(default_factory=list)  # "host:port" or "host:port:user:pass"
    user_agents: list[str] = field(default_factory=list)
    cookies: list[dict] = field(default_factory=list)  # Playwright/Selenium cookie dicts

    @classmethod
    def load(
        cls,
        backend: str = "auto",
        headless: bool = True,
        proxy_file: str | None = None,
        user_agents_file: str | None = None,
        cookies_file: str | None = None,
        **kwargs,
    ) -> BrowserOptions:
        opts = cls(backend=backend, headless=headless, **kwargs)
        if proxy_file:
            opts.proxies = [
                line.strip()
                for line in Path(proxy_file).read_text().splitlines()
                if line.strip() and not line.startswith("#")
            ]
        if user_agents_file:
            data = json.loads(Path(user_agents_file).read_text())
            # Accept ["ua", ...] or [{"ua": "..."}, ...] (useragents.me export)
            opts.user_agents = [d["ua"] if isinstance(d, dict) else d for d in data]
        if cookies_file:
            opts.cookies = json.loads(Path(cookies_file).read_text())
        return opts

    def pick_proxy(self) -> dict | None:
        if not self.proxies:
            return None
        parts = random.choice(self.proxies).split(":")
        proxy = {"server": f"http://{parts[0]}:{parts[1]}"}
        if len(parts) >= 4:
            proxy.update(username=parts[2], password=":".join(parts[3:]))
        return proxy

    def pick_user_agent(self) -> str | None:
        return random.choice(self.user_agents) if self.user_agents else None


# Order tried by ``auto``: most reliable against Cloudflare first (measured by
# the live-check workflow). FlareSolverr is only tried when its service answers.
AUTO_ORDER = ["flaresolverr", "scrapling", "camoufox", "uc"]


def make_fetcher(options: BrowserOptions) -> Fetcher:
    if options.backend == "auto":
        return FallbackFetcher(options)
    try:
        return BACKENDS[options.backend](options)
    except KeyError:
        choices = sorted([*BACKENDS, "auto"])
        raise ValueError(f"unknown browser backend {options.backend!r}; choose from {choices}") from None


def _is_challenge(title: str) -> bool:
    return any(t in title.lower() for t in CHALLENGE_TITLES)


class _BaseFetcher:
    def __init__(self, options: BrowserOptions):
        self.options = options
        self._last_request = 0.0

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.close()

    def get(self, url: str, wait_for: str | None = None) -> str:
        """Load a page; on a Cloudflare block, pause and try again (``challenge_retries`` times)."""
        for attempt in range(self.options.challenge_retries + 1):
            try:
                return self._get(url, wait_for)
            except BlockedError:
                if attempt == self.options.challenge_retries:
                    raise
                log.info("blocked on %s - retrying (%d/%d)", url, attempt + 1, self.options.challenge_retries)
                time.sleep(5 * (attempt + 1))
        raise AssertionError("unreachable")

    def get_gently(self, url: str, wait_for: str | None = None, tries: int = 1) -> str:
        """The page, asked for ``tries`` times at most (once unless told otherwise): for pages HLTV may refuse."""
        for attempt in range(tries):
            try:
                return self._get(url, wait_for)
            except NotFoundError:
                raise
            except BlockedError:
                if attempt == tries - 1:
                    raise
                time.sleep(5)
        raise AssertionError("unreachable")

    def _get(self, url: str, wait_for: str | None = None) -> str:
        raise NotImplementedError

    def _throttle(self) -> None:
        low, high = self.options.delay
        wait = random.uniform(low, high) - (time.monotonic() - self._last_request)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def start(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError


class CamoufoxFetcher(_BaseFetcher):
    def start(self) -> None:
        from camoufox.sync_api import Camoufox

        proxy = self.options.pick_proxy()
        # No image blocking: Camoufox warns it makes WAFs like Cloudflare flag the browser.
        self._cm = Camoufox(headless=self.options.headless, proxy=proxy, geoip=bool(proxy))
        browser = self._cm.__enter__()
        ua = self.options.pick_user_agent()
        self._context = browser.new_context(**({"user_agent": ua} if ua else {}))
        if self.options.cookies:
            self._context.add_cookies(self.options.cookies)
        self._page = self._context.new_page()

    def _get(self, url: str, wait_for: str | None = None) -> str:
        self._throttle()
        timeout_ms = self.options.timeout * 1000
        self._page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
        deadline = time.monotonic() + self.options.timeout
        while _is_challenge(self._page.title()):
            if time.monotonic() > deadline:
                raise BlockedError(f"Cloudflare challenge did not clear for {url}")
            self._page.wait_for_timeout(1000)
        if wait_for:
            self._page.wait_for_selector(wait_for, timeout=timeout_ms, state="attached")
        return self._page.content()

    def close(self) -> None:
        if getattr(self, "_cm", None) is not None:
            self._cm.__exit__(None, None, None)
            self._cm = None


class ScraplingFetcher(_BaseFetcher):
    def start(self) -> None:
        from scrapling.fetchers import StealthySession

        kwargs = dict(
            headless=self.options.headless,
            solve_cloudflare=True,
            disable_resources=True,
            timeout=self.options.timeout * 1000,
        )
        proxy = self.options.pick_proxy()
        if proxy:
            kwargs["proxy"] = proxy
        ua = self.options.pick_user_agent()
        if ua:
            kwargs["useragent"] = ua
        if self.options.cookies:
            kwargs["cookies"] = self.options.cookies
        self._session = StealthySession(**kwargs)
        self._session.__enter__()

    def _get(self, url: str, wait_for: str | None = None) -> str:
        self._throttle()
        kwargs = {"wait_selector": wait_for, "wait_selector_state": "attached"} if wait_for else {}
        page = self._session.fetch(url, **kwargs)
        body = page.body
        html = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        if page.status == 404 and not _is_challenge(_title(html)):
            raise NotFoundError(f"HTTP {page.status} / Cloudflare challenge for {url}", html)
        if page.status >= 400 or _is_challenge(_title(html)):
            raise BlockedError(f"HTTP {page.status} / Cloudflare challenge for {url}")
        return html

    def close(self) -> None:
        if getattr(self, "_session", None) is not None:
            self._session.__exit__(None, None, None)
            self._session = None


class FlareSolverrFetcher(_BaseFetcher):
    """Delegates fetching to a FlareSolverr service, reusing one session (and its
    Cloudflare clearance cookie) for many requests.

    The session's browser grows with every page it loads: with three of them on one 7 GB GitHub
    machine, backfill machines were shut down after an hour or two (2026-10-13). So the session
    is replaced every ``SESSION_PAGES`` pages, which costs one Cloudflare check each time."""

    SESSION_PAGES = 200

    def _call(self, payload: dict) -> dict:
        request = urllib.request.Request(
            self.options.flaresolverr_url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.options.timeout + 30) as response:
                data = json.load(response)
        except urllib.error.HTTPError as e:
            # FlareSolverr answers HTTP 500 when it cannot solve a challenge in time
            try:
                data = json.load(e)
            except ValueError:
                data = {"message": f"HTTP {e.code}"}
            raise BlockedError(f"FlareSolverr: {data.get('message', data)}") from None
        except urllib.error.URLError as e:      # no connection: nothing was sent
            raise NoBrowserError(f"FlareSolverr unreachable: {e}") from None
        except TimeoutError as e:               # it took the order and never answered
            if payload["cmd"] == "request.get":     # then HLTV was asked: no other browser may ask for the same page again
                raise BlockedError(f"FlareSolverr did not answer in time: {e}") from None
            raise NoBrowserError(f"FlareSolverr does not answer: {e}") from None
        if data.get("status") != "ok":
            raise BlockedError(f"FlareSolverr: {data.get('message', data)}")
        return data

    def start(self) -> None:
        payload = {"cmd": "sessions.create"}
        proxy = self.options.pick_proxy()
        if proxy:
            payload["proxy"] = {"url": proxy["server"], **{k: v for k, v in proxy.items() if k != "server"}}
        self._session = self._call(payload)["session"]
        self._pages = 0

    def _get(self, url: str, wait_for: str | None = None) -> str:
        if getattr(self, "_pages", 0) >= self.SESSION_PAGES:
            self._new_session()   # a fresh browser: memory stays bounded on long runs
        self._throttle()
        self._pages = getattr(self, "_pages", 0) + 1
        payload = {
            "cmd": "request.get",
            "url": url,
            "session": self._session,
            "maxTimeout": int(min(self.options.timeout, self.options.solve_timeout) * 1000),
        }
        if self.options.cookies:
            payload["cookies"] = [{"name": c["name"], "value": c["value"]} for c in self.options.cookies]
        try:
            solution = self._call(payload)["solution"]
        except BlockedError:
            self._new_session()  # a failed solve can leave the session's browser stuck
            raise
        html = solution.get("response", "")
        if solution.get("status", 200) == 404 and not _is_challenge(_title(html)):
            raise NotFoundError(f"HTTP {solution.get('status')} / Cloudflare challenge for {url}", html)
        if solution.get("status", 200) >= 400 or _is_challenge(_title(html)):
            raise BlockedError(f"HTTP {solution.get('status')} / Cloudflare challenge for {url}")
        return html

    def _new_session(self) -> None:
        try:
            self.close()
            self.start()
        except Exception:
            log.debug("could not recreate the FlareSolverr session", exc_info=True)

    def close(self) -> None:
        if getattr(self, "_session", None):
            try:
                self._call({"cmd": "sessions.destroy", "session": self._session})
            except Exception:
                log.debug("could not destroy FlareSolverr session", exc_info=True)
            self._session = None


class RunBlock:
    """Remembers, for the whole run (one process), that Cloudflare is blocking every backend.

    2026-12-08 22:07 UTC: Cloudflare banned one runner's IP. Each page then went through all
    three backends with their retries, about 6.5 minutes a page, and the scan ran into its
    60-minute limit after a handful of pages (the failsafe API stored the matches, each only
    after that wait). Once every backend has failed on ``threshold`` pages in a row, later pages
    fail at once instead; one page is still tried every ``probe_every`` seconds, and the first
    page that gets through ends the block. Shared by all fetchers of the run (worker threads too).
    """

    def __init__(self, threshold: int = 2, probe_every: float = 600.0, clock=time.monotonic):
        self.threshold, self.probe_every, self.clock = threshold, probe_every, clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.failures = 0
            self.next_probe = 0.0

    @property
    def active(self) -> bool:
        return self.failures >= self.threshold

    def check(self, url: str) -> None:
        """Raise at once while blocked, except for one probe page every ``probe_every``."""
        with self._lock:
            if self.failures < self.threshold:
                return
            now = self.clock()
            if now >= self.next_probe:
                self.next_probe = now + self.probe_every
                log.info("every backend was blocked on the last pages - trying %s once to see "
                         "whether the block has lifted", url)
                return
        raise SkippedError(f"skipped {url}: Cloudflare is blocking every backend on this runner "
                           f"({self.failures} pages in a row); next try within {self.probe_every / 60:.0f} min")

    def failed(self) -> None:
        with self._lock:
            self.failures += 1
            if self.failures == self.threshold:
                self.next_probe = self.clock() + self.probe_every
                log.warning("every backend was blocked on %d pages in a row - skipping HLTV pages "
                            "for now (one try every %.0f min)", self.failures, self.probe_every / 60)

    def succeeded(self) -> None:
        with self._lock:
            if self.failures >= self.threshold:
                log.info("a page got through again - HLTV pages are read as usual")
            self.failures = 0


RUN_BLOCK = RunBlock()


class FallbackFetcher:
    """Uses the first backend that starts and gets through Cloudflare; when the
    current one gets blocked (or cannot start), moves on to the next. When every backend
    keeps failing, ``RUN_BLOCK`` makes later pages fail at once (see RunBlock)."""

    def __init__(self, options: BrowserOptions, order: list[str] | None = None):
        self.options = options
        self.all = list(order or AUTO_ORDER)
        self.order = list(self.all)
        self.current: Fetcher | None = None
        self.name: str | None = None

    def __enter__(self):
        self._advance()
        return self

    def __exit__(self, *exc):
        self._close()

    def _close(self) -> None:
        if self.current is not None:
            try:
                self.current.__exit__(None, None, None)
            except Exception:
                log.debug("error closing %s", self.name, exc_info=True)
            self.current = None

    def _available(self, name: str) -> bool:
        if name != "flaresolverr":
            return True
        try:  # only use FlareSolverr when the service is actually running
            with urllib.request.urlopen(self.options.flaresolverr_url.rsplit("/v1", 1)[0] + "/", timeout=3):
                return True
        except Exception:
            return False

    def _advance(self) -> None:
        self._close()
        errors = []
        while self.order:
            name = self.order.pop(0)
            if not self._available(name):
                continue
            try:
                fetcher = BACKENDS[name](replace(self.options, backend=name))
                fetcher.__enter__()
            except Exception as e:  # not installed, cannot launch, ...
                errors.append(f"{name}: {type(e).__name__}: {e}")
                log.info("backend %s unavailable (%s)", name, e)
                continue
            self.current, self.name = fetcher, name
            log.info("using the %s backend", name)
            return
        self.order = list(self.all)  # the next page starts over with a fresh browser
        raise BlockedError("no browser backend could get through: " + "; ".join(errors or ["all blocked"]))

    def get(self, url: str, wait_for: str | None = None) -> str:
        RUN_BLOCK.check(url)
        try:
            html = self._get_any(url, wait_for)
        except NotFoundError:
            raise  # the page is missing: says nothing about a block
        except BlockedError:
            RUN_BLOCK.failed()
            raise
        RUN_BLOCK.succeeded()
        return html

    def get_gently(self, url: str, wait_for: str | None = None, tries: int = 1) -> str:
        """For pages HLTV may refuse while everything else opens (2026-12-24: the map-stats pages, since Dec 21):
        the browser in use asks ``tries`` times at most, and a refusal says nothing about the other pages (RUN_BLOCK).
        Another browser asks only when ours could not be reached, so that HLTV was never asked for the page. On Dec 21-24
        one refused page cost nine loads and nine minutes, and two of them made the scan skip every page after them,
        although those pages still opened."""
        if RUN_BLOCK.active:
            raise SkippedError(f"skipped {url}: every page is blocked on this runner")
        while True:
            try:
                if self.current is None:
                    self._advance()
            except BlockedError as e:
                raise NoBrowserError(str(e)) from None
            try:
                html = self.current.get_gently(url, wait_for, tries)
            except NoBrowserError as e:      # our browser died before it asked HLTV: that is no refusal, the next one asks
                log.warning("%s does not answer (%s) - switching backend", self.name, e)
                self._close()
                continue
            RUN_BLOCK.succeeded()
            return html

    def _get_any(self, url: str, wait_for: str | None = None) -> str:
        if self.current is None:  # every backend failed on an earlier page
            self._advance()
        while True:
            try:
                return self.current.get(url, wait_for)
            except BlockedError as e:
                log.warning("%s blocked on %s (%s) - switching backend", self.name, url, e)
                self._advance()


def _title(html: str) -> str:
    start = html.find("<title>")
    return html[start + 7 : html.find("</title>", start)] if start != -1 else ""


class _SeleniumFetcher(_BaseFetcher):
    def _make_driver(self):
        raise NotImplementedError

    def start(self) -> None:
        self._driver = self._make_driver()
        self._driver.set_page_load_timeout(self.options.timeout)
        if self.options.cookies:
            # Selenium can only set cookies for the current domain.
            self._driver.get("https://www.hltv.org/robots.txt")
            for cookie in self.options.cookies:
                allowed = {k: v for k, v in cookie.items() if k in {"name", "value", "path", "domain", "secure", "expiry"}}
                self._driver.add_cookie(allowed)

    def _get(self, url: str, wait_for: str | None = None) -> str:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as ec
        from selenium.webdriver.support.ui import WebDriverWait

        self._throttle()
        self._driver.get(url)
        wait = WebDriverWait(self._driver, self.options.timeout)
        try:
            wait.until(lambda d: not _is_challenge(d.title))
        except Exception as e:
            raise BlockedError(f"Cloudflare challenge did not clear for {url}") from e
        if wait_for:
            wait.until(ec.presence_of_element_located((By.CSS_SELECTOR, wait_for)))
        return self._driver.page_source

    def close(self) -> None:
        if getattr(self, "_driver", None) is not None:
            self._driver.quit()
            self._driver = None


class UndetectedChromeFetcher(_SeleniumFetcher):
    def _make_driver(self):
        import undetected_chromedriver as uc

        opts = uc.ChromeOptions()
        opts.add_argument("--blink-settings=imagesEnabled=false")
        ua = self.options.pick_user_agent()
        if ua:
            opts.add_argument(f"--user-agent={ua}")
        proxy = self.options.pick_proxy()
        if proxy:
            opts.add_argument(f"--proxy-server={proxy['server']}")
        return uc.Chrome(options=opts, headless=self.options.headless)


class SeleniumFirefoxFetcher(_SeleniumFetcher):
    def _make_driver(self):
        from selenium import webdriver
        from selenium.webdriver.firefox.options import Options

        opts = Options()
        if self.options.headless:
            opts.add_argument("--headless")
        opts.set_preference("permissions.default.image", 2)
        ua = self.options.pick_user_agent()
        if ua:
            opts.set_preference("general.useragent.override", ua)
        proxy = self.options.pick_proxy()
        if proxy:
            host, port = proxy["server"].removeprefix("http://").split(":")
            opts.set_preference("network.proxy.type", 1)
            for scheme in ("http", "ssl"):
                opts.set_preference(f"network.proxy.{scheme}", host)
                opts.set_preference(f"network.proxy.{scheme}_port", int(port))
        return webdriver.Firefox(options=opts)


BACKENDS = {
    "flaresolverr": FlareSolverrFetcher,
    "scrapling": ScraplingFetcher,
    "camoufox": CamoufoxFetcher,
    "uc": UndetectedChromeFetcher,
    "firefox": SeleniumFirefoxFetcher,
}
