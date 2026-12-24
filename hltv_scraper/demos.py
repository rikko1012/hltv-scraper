"""Headshot kills per player and map from a match's demo (the GOTV recording HLTV links on the
match page), for when the map-stats pages cannot be read.

Since 2026-12-21 HLTV answers its map-stats pages - the only pages that show headshot counts -
with a check the scans do not pass, while match pages still open. A match page links the demo
of the series ("Demo download", ``data-demo-link="/download/demo/<id>"``): one archive with a
``.dem`` file per map, in which every kill is recorded with its headshot flag. The demo is
downloaded with the session the match page was just read with (same browser check, nothing
added), unpacked, and each map's kills are counted per player.

A map's headshots are only stored when its kills agree with the match page for all ten players
(the same guard as for the map-stats pages), so a wrong demo, a restarted map or a parsing
slip never reaches the database.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .browser import BlockedError
from .parsers.common import canonical_map_name

log = logging.getLogger(__name__)

BASE = "https://www.hltv.org"
MAX_BYTES = 2_500_000_000   # a series' archive is a few hundred MB; never fill the disk
CHUNK = 1 << 20
_DEMO_LINK = re.compile(r'(?:data-demo-link|href)="(/download/demo/\d+)"')
_ARCHIVE_MAGIC = {b"Rar!": ".rar", b"PK\x03\x04": ".zip", b"7z\xbc\xaf": ".7z"}


class DemoError(RuntimeError):
    """The demo could not be downloaded, unpacked or read."""


def demo_link(html: str) -> str | None:
    """The match page's demo download URL, None when the match has no demo."""
    m = _DEMO_LINK.search(html)
    return BASE + m.group(1) if m else None


@dataclass
class DemoPlayer:
    name: str
    steam_id: str
    kills: int = 0
    headshots: int = 0


@dataclass
class DemoMap:
    """One map of a demo: enemy kills and headshot kills per player (by Steam id)."""

    file: str
    map: str                                     # canonical map name ("Dust 2")
    players: dict[str, DemoPlayer] = field(default_factory=dict)
    complete_flags: bool = True


# -- download -----------------------------------------------------------------------------

def flaresolverr_page(fetcher, url: str) -> tuple[str, dict[str, str], str]:
    """Load ``url`` through the fetcher's FlareSolverr session: (html, cookies, user agent).
    The cookies are what the browser holds for hltv.org after the page opened."""
    solution = None
    for attempt in range(fetcher.options.challenge_retries + 1):
        try:   # as the fetcher's own get(): a check that does not clear gets a fresh session
            solution = fetcher._call({
                "cmd": "request.get", "url": url, "session": fetcher._session,
                "maxTimeout": int(min(fetcher.options.timeout, fetcher.options.solve_timeout) * 1000)})["solution"]
            break
        except BlockedError as e:
            if attempt == fetcher.options.challenge_retries:
                raise
            log.info("blocked on %s (%s) - retrying with a fresh session (%d/%d)", url, e, attempt + 1,
                     fetcher.options.challenge_retries)
            fetcher._new_session()
    html = solution.get("response", "")
    if solution.get("status", 200) >= 400:
        raise BlockedError(f"HTTP {solution.get('status')} for {url}")
    cookies = {c["name"]: c["value"] for c in solution.get("cookies") or []}
    return html, cookies, solution.get("userAgent") or ""


def download(url: str, target: Path, cookies: dict[str, str], user_agent: str, referer: str,
             max_bytes: int = MAX_BYTES, opener=urllib.request.urlopen) -> Path:
    """Stream the demo archive to ``target`` (the suffix follows the archive type)."""
    request = urllib.request.Request(url, headers={
        "User-Agent": user_agent, "Referer": referer, "Accept": "*/*",
        "Cookie": "; ".join(f"{k}={v}" for k, v in cookies.items()),
    })
    try:
        response = opener(request, timeout=120)
    except urllib.error.HTTPError as e:
        why = e.headers.get("cf-mitigated") or ""
        raise (BlockedError if e.code in (403, 429, 503) else DemoError)(
            f"demo download: HTTP {e.code}{' (' + why + ')' if why else ''} for {url}") from None
    except (urllib.error.URLError, TimeoutError) as e:
        raise DemoError(f"demo download failed: {e}") from None
    with response:
        kind = response.headers.get("Content-Type", "")
        size = 0
        head = b""
        with open(target, "wb") as out:
            while True:
                block = response.read(CHUNK)
                if not block:
                    break
                if not head:
                    head = block[:8]
                size += len(block)
                if size > max_bytes:
                    raise DemoError(f"demo archive larger than {max_bytes} bytes - not downloaded")
                out.write(block)
    suffix = next((s for magic, s in _ARCHIVE_MAGIC.items() if head.startswith(magic)), None)
    if suffix is None:
        if kind.startswith("text/html") or head.lstrip().startswith(b"<"):
            raise BlockedError(f"demo download answered with a page, not an archive ({kind}) for {url}")
        if head.startswith(b"PBDEMS2"):
            suffix = ".dem"
        else:
            raise DemoError(f"demo download is not an archive (starts with {head!r}, {kind})")
    final = target.with_suffix(suffix)
    target.rename(final)
    log.info("demo: %.0f MB downloaded from %s", size / 1e6, response.url if hasattr(response, "url") else url)
    return final


# -- unpack -------------------------------------------------------------------------------

def unpack(archive: Path, into: Path) -> list[Path]:
    """The ``.dem`` files of the archive, in name order (m1, m2, m3)."""
    into.mkdir(parents=True, exist_ok=True)
    if archive.suffix == ".dem":
        return [archive]
    commands = [["unrar", "x", "-o+", "-inul", str(archive), str(into) + "/"],
                ["7z", "x", "-y", f"-o{into}", str(archive)],
                ["7zz", "x", "-y", f"-o{into}", str(archive)],
                ["unar", "-f", "-o", str(into), str(archive)],
                ["bsdtar", "-xf", str(archive), "-C", str(into)]]
    errors = []
    for cmd in commands:
        if shutil.which(cmd[0]) is None:
            continue
        done = subprocess.run(cmd, capture_output=True, text=True)
        demos = sorted(into.rglob("*.dem"))
        if demos:
            return demos
        errors.append(f"{cmd[0]}: exit {done.returncode} {(done.stderr or done.stdout).strip()[-200:]}")
    raise DemoError("could not unpack the demo archive (" + ("; ".join(errors) or "no unrar / 7z / unar / bsdtar") + ")")


# -- read ---------------------------------------------------------------------------------

def _steam_id(val) -> str:
    """Normalise a demoparser2 steamid value; empty string for None, 0, or NaN."""
    if val is None or (isinstance(val, float) and val != val):
        return ""
    s = str(val).strip()
    if s.endswith(".0"):
        s = s[:-2]
    return "" if s in ("", "0", "nan", "None") else s


def _is_headshot(val) -> bool:
    """True only for explicit headshot flags; never treats NaN as True."""
    if val is True:
        return True
    if val is False or val is None or (isinstance(val, float) and val != val):
        return False
    if isinstance(val, (int, float)):
        return val == 1
    return isinstance(val, str) and val.strip().lower() in ("true", "1")


def read_demo(path: Path) -> DemoMap:
    """Kills and headshot kills per player of one map, counted from the match's start: warm-up
    and a knife round before the match begins are left out, and so are suicides, team kills and
    deaths without an attacker (the bomb, falls). Zero-kill players who appear as victims are still
    registered so 10-player roster verification succeeds."""
    from demoparser2 import DemoParser   # optional dependency: only needed where demos are read

    parser = DemoParser(str(path))
    header = parser.parse_header()
    name = canonical_map_name(str(header.get("map_name", "")).removeprefix("de_").replace("_", " ").title())
    deaths = parser.parse_event("player_death", player=["team_num"], other=["is_warmup_period"])
    start = 0
    for event in ("round_announce_match_start", "begin_new_match"):
        try:
            begun = parser.parse_event(event)
        except Exception:
            continue
        if len(begun) and "tick" in begun:
            ticks = [int(t) for t in begun["tick"] if t == t]
            if ticks:
                start = max(start, max(ticks))
    result = DemoMap(path.name, name)
    for row in deaths.to_dict("records"):
        if row.get("is_warmup_period") is True or int(row.get("tick") or 0) < start:
            continue
        attacker, victim = _steam_id(row.get("attacker_steamid")), _steam_id(row.get("user_steamid"))
        if victim:
            result.players.setdefault(victim, DemoPlayer(str(row.get("user_name") or ""), victim))
        if not attacker or attacker == victim:
            continue
        if row.get("attacker_team_num") is not None and row.get("attacker_team_num") == row.get("user_team_num"):
            continue
        player = result.players.setdefault(attacker, DemoPlayer(str(row.get("attacker_name") or ""), attacker))
        player.kills += 1
        flag = row.get("headshot")
        if not _is_headshot(flag) and str(flag).strip().lower() not in ("false", "0", "0.0"):
            result.complete_flags = False
        if _is_headshot(flag):
            player.headshots += 1
    return result


# -- match the demo's players with HLTV's ---------------------------------------------------

def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def assign(demo: DemoMap, kills: dict[int, int], nicknames: dict[int, str]) -> dict[int, tuple[int, int]] | None:
    """{HLTV player id: (kills, headshots)} when every HLTV player of the map is found in the
    demo with exactly the kills of the match page; None otherwise (nothing is stored then).

    A player is found by nickname (ignoring case, spaces and signs; a team tag around the name
    is fine) and, failing that, by a kill count no other open player shares."""
    if not kills or len(demo.players) < len(kills):
        return None
    left = dict(demo.players)
    found: dict[int, DemoPlayer] = {}
    for pid in kills:
        nick = _key(nicknames.get(pid, ""))
        if not nick:
            continue
        hits = [sid for sid, p in left.items() if _key(p.name) == nick] or \
               [sid for sid, p in left.items() if len(nick) >= 3 and nick in _key(p.name)]
        if len(hits) == 1:
            found[pid] = left.pop(hits[0])
    for pid, k in kills.items():
        if pid in found:
            continue
        hits = [sid for sid, p in left.items() if p.kills == k]
        same = [other for other, ok in kills.items() if other not in found and ok == k]
        if len(hits) == 1 and len(same) == 1:
            found[pid] = left.pop(hits[0])
    if len(found) != len(kills) or any(found[pid].kills != k or not 0 <= found[pid].headshots <= k for pid, k in kills.items()):
        return None
    return {pid: (p.kills, p.headshots) for pid, p in found.items()}


def compare_to_known(demo: DemoMap, known: dict[int, tuple[int, int]], nicknames: dict[int, str]) -> dict:
    """Compare demo-counted (kills, headshots) player-by-player against HLTV's own map_headshots
    counts. Returns {"matched": bool, "assigned": dict | None, "mismatches": list[dict]}."""
    kills = {pid: k for pid, (k, _hs) in known.items()}
    assigned = assign(demo, kills, nicknames)
    if assigned is None:
        return {"matched": False, "assigned": None, "mismatches": [{"reason": "roster_or_kills_mismatch"}]}
    mismatches = []
    for pid, (exp_k, exp_hs) in sorted(known.items()):
        got_k, got_hs = assigned[pid]
        if got_k != exp_k or got_hs != exp_hs:
            mismatches.append({
                "playerid": pid,
                "name": nicknames.get(pid, ""),
                "expected": [exp_k, exp_hs],
                "got": [got_k, got_hs],
            })
    return {"matched": not mismatches, "assigned": assigned, "mismatches": mismatches}


FLARESOLVERR_IMAGE = "ghcr.io/flaresolverr/flaresolverr"
_IN_BROWSER = "find / -xdev -type f -newer /tmp/.demo-mark -path '*ownloads/*' 2>/dev/null; true"


def _docker(*args: str, timeout: float = 60) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if done.returncode:
        raise DemoError(f"docker {args[0]}: {(done.stderr or done.stdout).strip()[:200]}")
    return done.stdout


def _flaresolverr_container() -> str | None:
    """The id of the FlareSolverr container on this machine, when there is one and docker can
    reach it (the workflows run it as a service container next to the job)."""
    if shutil.which("docker") is None:
        return None
    try:
        for line in _docker("ps", "--format", "{{.ID}} {{.Image}}").splitlines():
            cid, _, image = line.partition(" ")
            if image.startswith(FLARESOLVERR_IMAGE):
                return cid
    except (DemoError, OSError, subprocess.TimeoutExpired):
        pass
    return None


def browser_download(fetcher, container: str, link: str, target: Path, start: float = 60.0,
                     wait: float = 900.0, sleep=time.sleep, docker=_docker) -> Path:
    """Have FlareSolverr's own browser save the demo, as a click on "Demo download" on the
    open match page would, and copy the file out of its container. The browser that opened the
    match page is the one asking for the file; nothing is replayed from outside it."""
    docker("exec", container, "touch", "/tmp/.demo-mark")
    answer = ""
    try:   # a download leaves the open page as it is; FlareSolverr answers with that page
        solution = fetcher._call({"cmd": "request.get", "url": link, "session": fetcher._session,
                                  "maxTimeout": int(start * 1000)}).get("solution") or {}
        title = re.search(r"<title[^>]*>([^<]*)", solution.get("response") or "")
        answer = f"HTTP {solution.get('status')}, page {title.group(1).strip()[:80] if title else None!r}"
    except BlockedError as e:
        answer = str(e)[:160]
    log.info("demo: the browser was sent to %s (%s)", link, answer)
    if "Attention Required" in answer:   # Cloudflare's block page, not a check: nothing will download
        raise BlockedError(f"demo download refused to the browser for {link} ({answer})")
    waited = 0.0
    while True:
        files = [f for f in docker("exec", container, "sh", "-c", _IN_BROWSER).splitlines() if f]
        done = [f for f in files if not f.endswith((".crdownload", ".tmp"))]
        if done and len(done) == len(files):
            break
        if (not files and waited >= start) or waited >= wait:
            raise BlockedError(f"the browser did not {'finish' if files else 'start'} the demo download "
                               f"for {link} ({answer})")
        sleep(5)
        waited += 5
    docker("cp", f"{container}:{done[0]}", str(target), timeout=600)
    docker("exec", container, "rm", "-f", done[0])
    if target.stat().st_size > MAX_BYTES:
        raise DemoError(f"demo archive larger than {MAX_BYTES} bytes")
    return _named_by_content(target, done[0])


def _named_by_content(target: Path, name: str) -> Path:
    with open(target, "rb") as f:
        head = f.read(8)
    suffix = next((s for magic, s in _ARCHIVE_MAGIC.items() if head.startswith(magic)),
                  ".dem" if head.startswith(b"PBDEMS2") else None)
    if suffix is None:
        if head.lstrip().startswith(b"<"):
            raise BlockedError(f"demo download answered with a page, not an archive ({name})")
        raise DemoError(f"demo download is not an archive (starts with {head!r}, {name})")
    final = target.with_suffix(suffix)
    target.rename(final)
    log.info("demo: %.0f MB downloaded by the browser (%s)", final.stat().st_size / 1e6, name)
    return final


def _via_flaresolverr(options, match_url: str, target: Path) -> tuple[str, Path]:
    from dataclasses import replace

    from .browser import BACKENDS

    with BACKENDS["flaresolverr"](replace(options, backend="flaresolverr")) as fetcher:
        html, cookies, agent = flaresolverr_page(fetcher, match_url)
        link = demo_link(html)
        if link is None:
            raise DemoError(f"no demo on {match_url}")
        container = _flaresolverr_container()
        if container:
            return html, browser_download(fetcher, container, link, target)
        return html, download(link, target, cookies, agent, match_url)


def _via_scrapling(options, match_url: str, target: Path, wait: float = 900.0) -> tuple[str, Path]:
    """The match page in Scrapling's browser, and the demo saved by that same browser: the
    download is started from the open match page, like a click on "Demo download"."""
    from scrapling.fetchers import StealthySession

    got: dict = {}

    def save_demo(page):
        link = demo_link(page.content())
        if link is None:   # the page may still be loading; a refused page ends here in a minute
            try:
                page.wait_for_selector(".teamsBox", state="attached", timeout=60_000)
            except Exception:
                pass
            link = demo_link(page.content())
        got["link"] = link
        if link is None:
            return
        try:
            with page.expect_download(timeout=60_000) as started:
                page.evaluate("url => { window.location.href = url }", link)
            item = started.value
            item.save_as(str(target))   # waits for the download to finish
            got["name"] = item.suggested_filename
        except Exception as e:
            got["error"] = f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"
            try:
                got["title"] = page.title()
            except Exception:
                pass

    with StealthySession(headless=options.headless, solve_cloudflare=True, disable_resources=True,
                         timeout=max(options.timeout, wait) * 1000) as session:
        page = session.fetch(match_url, page_action=save_demo)
        body = page.body
        html = body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body)
        if page.status >= 400:
            raise BlockedError(f"HTTP {page.status} for {match_url}")
    if got.get("link") is None:
        if demo_link(html) is None and ".teamsBox" not in html and "teamsBox" not in html:
            raise BlockedError(f"the match page did not open for {match_url}")
        raise DemoError(f"no demo on {match_url}")
    if "error" in got or not target.exists():
        raise BlockedError(f"demo download did not start in the browser ({got.get('error')}; page title "
                           f"{got.get('title')!r}) for {got['link']}")
    return html, _named_by_content(target, got.get("name") or "")


def fetch_demo_maps(options, match_url: str, workdir: Path | None = None) -> tuple[str, list[DemoMap]]:
    """Load the match page, download and read its demo: (match page html, one DemoMap per map).
    FlareSolverr first (its session's cookies carry the download), then Scrapling's browser,
    as the scans do when FlareSolverr's check does not clear."""
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        target = Path(tmp) / "demo.bin"
        errors = []
        for name, route in (("flaresolverr", _via_flaresolverr), ("scrapling", _via_scrapling)):
            if options.backend not in ("auto", name):
                continue
            try:
                html, archive = route(options, match_url, target)
                break
            except DemoError:
                raise
            except Exception as e:   # blocked, not installed, not running: the next one
                log.warning("demo via %s: %s: %s", name, type(e).__name__, str(e)[:300])
                errors.append(f"{name}: {type(e).__name__}: {str(e)[:200]}")
        else:
            raise BlockedError("no browser got the demo: " + "; ".join(errors or ["no backend"]))
        maps = [read_demo(dem) for dem in unpack(archive, Path(tmp) / "x")]
    return html, maps


def describe(maps: list[DemoMap]) -> str:
    return json.dumps([{"file": m.file, "map": m.map,
                        "players": {p.name: [p.kills, p.headshots] for p in m.players.values()}} for m in maps])
