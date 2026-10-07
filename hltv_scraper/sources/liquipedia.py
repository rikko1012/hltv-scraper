"""Player roles (IGL, AWPer, ...) from Liquipedia - HLTV does not publish roles.

Uses Liquipedia's MediaWiki API under its terms (liquipedia.net/api-terms-of-use): an
identifying User-Agent, gzip, at most one request per 2 seconds, page wikitext read via
``action=query`` (not the rate-limited ``action=parse``), 50 titles per request. Content is
CC-BY-SA 3.0.

A player's page infobox carries ``|team=`` (current team) and ``|roles=`` (e.g. ``awp,rifle``
or ``igl,entry``). Nicknames shared by several players lead to a disambiguation page; those,
and pages whose team does not match the team we saw the player play for, are recorded with
``team_match = False`` so consumers can ignore them.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger(__name__)

API = "https://liquipedia.net/counterstrike/api.php"
USER_AGENT = "hltv-scraper/1.0 (CS2 stats for a prop grader; https://github.com/rikko1012/hltv-scraper)"
MIN_GAP = 2.1   # seconds between requests (terms: at most 1 per 2 s)
BATCH = 50      # titles per query (MediaWiki limit for normal clients)

_ROLE_WORDS = {"igl": "igl", "awp": "awp", "awper": "awp", "rifle": "rifle", "rifler": "rifle",
               "entry": "entry", "support": "support", "lurk": "lurk", "lurker": "lurk",
               "anchor": "anchor", "coach": "coach"}


@dataclass
class PlayerRole:
    nickname: str            # as asked (HLTV nickname)
    wiki_title: str | None   # page found, or None
    wiki_team: str | None
    roles: list[str]
    status: str              # "ok", "missing", "disambiguation", "no_infobox"
    candidates: tuple[str, ...] = ()   # player pages listed on a disambiguation page


def title_of(nick: str) -> str:
    """MediaWiki title for a nickname: spaces -> underscores, first letter upper case."""
    t = nick.strip().replace(" ", "_")
    return t[:1].upper() + t[1:]


def _field(text: str, name: str) -> str | None:
    m = re.search(rf"^\|\s*{name}\s*=\s*(.*?)\s*$", text, re.M)
    if not m:
        return None
    value = re.sub(r"<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->", "", m.group(1))
    value = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]", r"\1", value)   # [[link|text]] -> text
    return value.strip() or None


def parse_roles(value: str | None) -> list[str]:
    roles = []
    for word in re.split(r"[,/;]|\s+and\s+", (value or "").lower()):
        role = _ROLE_WORDS.get(re.sub(r"[^a-z]", "", word))
        if role and role not in roles:
            roles.append(role)
    return roles


def parse_page(nickname: str, title: str, wikitext: str | None) -> PlayerRole:
    if wikitext is None:
        return PlayerRole(nickname, None, None, [], "missing")
    if re.search(r"\{\{\s*(disambiguation|disambig)\b", wikitext, re.I):
        links = re.findall(r"\[\[([^\]|#]+?)(?:\|[^\]]*)?\]\]", wikitext)
        candidates = tuple(dict.fromkeys(t.strip() for t in links if "player" in t.lower()))
        return PlayerRole(nickname, title, None, [], "disambiguation", candidates)
    if not re.search(r"\{\{\s*Infobox[ _]player", wikitext, re.I):
        return PlayerRole(nickname, title, None, [], "no_infobox")
    roles = parse_roles(_field(wikitext, "roles") or _field(wikitext, "role"))
    return PlayerRole(nickname, title, _field(wikitext, "team"), roles, "ok")


_SUFFIXES = re.compile(r"\b(team|esports?|gaming|club|academy|e-?sports)\b")


def team_key(name: str | None) -> str:
    name = (name or "").lower().replace("&", "and")
    name = _SUFFIXES.sub(" ", name)
    return re.sub(r"[^a-z0-9]", "", name)


def same_team(hltv_team: str | None, wiki_team: str | None) -> bool:
    a, b = team_key(hltv_team), team_key(wiki_team)
    return bool(a and b) and (a == b or a in b or b in a)


class LiquipediaClient:
    def __init__(self, opener=None, sleep=time.sleep, clock=time.monotonic):
        self._open = opener or urllib.request.urlopen
        self._sleep, self._clock = sleep, clock
        self._last = float("-inf")
        self.requests = 0

    def _get(self, params: dict, retries: int = 3) -> dict:
        url = API + "?" + urllib.parse.urlencode({**params, "format": "json"})
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
        for attempt in range(retries + 1):
            wait = MIN_GAP - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
            try:
                with self._open(request, timeout=60) as response:
                    body = response.read()
                    if response.headers.get("Content-Encoding") == "gzip":
                        body = gzip.decompress(body)
                return json.loads(body)
            except urllib.error.HTTPError as e:
                if e.code not in (429, 503) or attempt == retries:
                    raise
                # Liquipedia asks us to slow down: wait as long as it says (default 60 s)
                after = (e.headers or {}).get("Retry-After") if e.headers else None
                delay = float(after) if after and str(after).isdigit() else 60.0 * (attempt + 1)
                log.info("Liquipedia HTTP %s - waiting %.0f s", e.code, delay)
                self._sleep(delay)
            finally:
                self._last = self._clock()
                self.requests += 1
        raise AssertionError("unreachable")

    def players(self, nicknames: list[str], teams: dict[str, str] | None = None) -> list[PlayerRole]:
        """Look up player pages, 50 per request, following redirects. With ``teams``
        (nickname -> the team we saw them play for), a nickname that leads to a
        disambiguation page is resolved to the listed player of that team."""
        out = self._pages(nicknames)
        if teams:
            ambiguous = [r for r in out if r.status == "disambiguation" and r.candidates]
            titles = list(dict.fromkeys(t for r in ambiguous for t in r.candidates))
            found = {r.nickname: r for r in self._pages(titles)} if titles else {}
            for i, r in enumerate(out):
                if r.status != "disambiguation":
                    continue
                for t in r.candidates:
                    c = found.get(t)
                    if c and c.status == "ok" and same_team(teams.get(r.nickname), c.wiki_team):
                        out[i] = PlayerRole(r.nickname, c.wiki_title, c.wiki_team, c.roles, "ok")
                        break
        return out

    def _pages(self, nicknames: list[str]) -> list[PlayerRole]:
        out = []
        for i in range(0, len(nicknames), BATCH):
            batch = nicknames[i:i + BATCH]
            data = self._get({"action": "query", "prop": "revisions", "rvprop": "content",
                              "rvslots": "main", "redirects": 1,
                              "titles": "|".join(title_of(n) for n in batch)})
            query = data.get("query", {})
            renamed = {}
            for step in query.get("normalized", []) + query.get("redirects", []):
                renamed[step["from"]] = step["to"]
            pages = {}
            for page in query.get("pages", {}).values():
                revs = page.get("revisions")
                text = revs[0].get("slots", {}).get("main", {}).get("*") if revs else None
                pages[page["title"]] = text
            for nick in batch:
                title = title_of(nick).replace("_", " ")
                while title in renamed:
                    title = renamed[title]
                out.append(parse_page(nick, title if title in pages else None, pages.get(title)))
        return out
