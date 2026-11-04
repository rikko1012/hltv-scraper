"""Player prop lines from the PrizePicks and Underdog pick'em boards, read from their JSON APIs.

Each line becomes one :class:`Prop` row (``hltv-scraper props``).
"""

from __future__ import annotations

import gzip
import http.client
import json
import logging
import re
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from dataclasses import dataclass, fields
from datetime import datetime

log = logging.getLogger(__name__)

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/140.0.0.0 Safari/537.36")

# Sport names shared by both books, so `--sport CS2` means the same thing on each
SPORT_ALIASES = {
    "CS": "CS2", "CS2": "CS2", "CSGO": "CS2", "COUNTER-STRIKE": "CS2",
    "LOL": "LOL", "LEAGUE OF LEGENDS": "LOL",
    "VAL": "VAL", "VALORANT": "VAL",
    "DOTA": "DOTA2", "DOTA2": "DOTA2",
    "COD": "COD", "CALL OF DUTY": "COD",
    "R6": "R6", "RAINBOW SIX": "R6",
    "APEX": "APEX",
    "HALO": "HALO",
    "FIFA": "SOCCER", "SOCCER": "SOCCER",
}
ESPORTS = {"CS2", "LOL", "VAL", "DOTA2", "COD", "R6", "APEX", "HALO"}


MARKETS = {"headshot": "headshots", "kill": "kills", "assist": "assists", "death": "deaths",
           "fantasy": "fantasy points"}


def market_of(stat: str) -> tuple[str, str]:
    """"Kills on Maps 1+2" / "MAPS 1-2 Kills" -> ("kills", "1-2"); "MAP 3 Headshots" -> ("headshots", "3")."""
    text = plain(stat).lower()
    maps = ""
    found = re.search(r"maps?\s*(\d)((?:\s*[-+]\s*\d)*)", text)
    if found:
        numbers = [found.group(1)] + re.findall(r"\d", found.group(2))
        maps = numbers[0] if len(numbers) == 1 else f"{numbers[0]}-{numbers[-1]}"
        text = (text[:found.start()] + text[found.end():])
    for word, market in MARKETS.items():
        if word in text:
            return market, maps
    return re.sub(r"\s+", " ", re.sub(r"\b(on|in|the)\b", " ", text)).strip(), maps


def normalize_sport(name: str | None) -> str:
    key = (name or "").strip().upper()
    return SPORT_ALIASES.get(key, key)


def plain(text: str | None) -> str:
    """Strip accents and surrounding blanks ("Mbappé " -> "Mbappe") so names match across books."""
    text = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in text if not unicodedata.combining(c)).strip()


@dataclass
class Prop:
    book: str             # prizepicks | underdog
    sport: str            # normalized, e.g. CS2, LOL, NFL
    league: str           # the book's own league name
    player: str
    team: str
    opponent: str
    matchup: str
    stat: str
    line: float
    odds_type: str        # standard | alt (Underdog non-1.0 payouts) | goblin | demon (PrizePicks)
    higher: float | None  # payout multiplier for higher/over (1.0 = standard), None if not offered
    lower: float | None
    start_time: datetime | None  # UTC
    line_id: str
    updated_at: str = ""
    market: str = ""      # kills | headshots | assists | deaths | fantasy points | <stat>, from `stat`
    maps: str = ""        # map scope from `stat`: "1-2", "1", "3", "1-3" ("" = whole match)

    def __post_init__(self):
        if not self.market:
            self.market, self.maps = market_of(self.stat)

    @classmethod
    def columns(cls) -> list[str]:
        names = [f.name for f in fields(cls) if f.name not in ("market", "maps")]
        at = names.index("stat") + 1
        return names[:at] + ["market", "maps"] + names[at:]


class BlockedError(RuntimeError):
    """The API answered with a bot challenge or an error instead of JSON."""


def get_json(url: str, *, timeout: float = 60.0, retries: int = 2, headers: dict | None = None,
             retry_403: bool = True) -> dict:
    """GET a JSON document with browser-like headers, retrying network errors, 5xx/429 and 403.

    ``retry_403=False`` gives up on a 403 at once (a bot wall that will not lift; the caller
    has another source to try).
    """
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
        **(headers or {}),
    })
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read()
                if response.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
            break
        except urllib.error.HTTPError as e:
            if (e.code == 429 or 500 <= e.code < 600) and attempt < retries:  # incl. Cloudflare 520-524
                time.sleep(_retry_after(e) or 2 * 2 ** attempt)
                continue
            if e.code == 403 and retry_403 and attempt < retries:
                # seen live: Underdog briefly refuses some cloud IPs; it answers again within a minute
                time.sleep(15 * 3 ** attempt)
                continue
            raise BlockedError(f"{url}: HTTP {e.code}") from e
        except (urllib.error.URLError, http.client.HTTPException, OSError, EOFError, zlib.error) as e:
            # also a reset connection, a truncated body or a broken gzip stream (urllib wraps only
            # errors from sending the request in URLError)
            if attempt < retries:
                time.sleep(2 * 2 ** attempt)
                continue
            raise BlockedError(f"{url}: {type(e).__name__}: {e}") from e
    data = parse_json(body, url)
    if not isinstance(data, dict):
        raise BlockedError(f"{url}: unexpected JSON {str(data)[:120]!r}")
    return data


def _retry_after(error: urllib.error.HTTPError, cap: float = 60.0) -> float | None:
    """Seconds from a ``Retry-After: <seconds>`` header (capped), if the server sent one."""
    try:
        return min(cap, max(0.0, float((error.headers or {}).get("Retry-After"))))
    except (TypeError, ValueError):
        return None


def parse_json(body: bytes | str, url: str = "") -> dict:
    try:
        return json.loads(body)
    except ValueError:
        snippet = (body[:120] if isinstance(body, str) else body[:120].decode("utf-8", "replace"))
        raise BlockedError(f"{url}: not JSON (bot challenge?): {snippet!r}") from None


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def to_float(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
