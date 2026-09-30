from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

BASE_URL = "https://www.hltv.org"

_TEAM_HREF = re.compile(r"/(?:stats/)?teams?/(\d+)/")
_PLAYER_HREF = re.compile(r"/(?:stats/)?players?/(\d+)/([^/?#]+)")
_MATCH_HREF = re.compile(r"/matches/(\d+)/")
_NUMBER = re.compile(r"[+-]?\d+(?:\.\d+)?")


def make_soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def text(tag: Tag | None) -> str:
    return tag.get_text(" ", strip=True) if tag is not None else ""


def classes(tag: Tag) -> set[str]:
    return set(tag.get("class") or [])


def absolute_url(href: str) -> str:
    return href if href.startswith("http") else BASE_URL + href


def team_id_from_href(href: str | None) -> int | None:
    m = _TEAM_HREF.search(href or "")
    return int(m.group(1)) if m else None


def player_from_href(href: str | None) -> tuple[int, str] | None:
    m = _PLAYER_HREF.search(href or "")
    return (int(m.group(1)), m.group(2)) if m else None


def match_id_from_url(url: str) -> int | None:
    m = _MATCH_HREF.search(url)
    return int(m.group(1)) if m else None


def parse_number(value: str) -> float | None:
    """Parse '83.8', '76.8%', '+2.33%' or '-' into a float (None when absent)."""
    m = _NUMBER.search(value.replace(",", ""))
    return float(m.group()) if m else None


def parse_int(value: str) -> int | None:
    n = parse_number(value)
    return int(n) if n is not None else None


# Canonical map names, matching the seed data in schema.sql.
_MAP_ALIASES = {
    "all": "All",
    "allmaps": "All",
    "anubis": "Anubis",
    "anb": "Anubis",
    "overpass": "Overpass",
    "ovp": "Overpass",
    "ancient": "Ancient",
    "anc": "Ancient",
    "dust2": "Dust 2",
    "d2": "Dust 2",
    "nuke": "Nuke",
    "nuk": "Nuke",
    "mirage": "Mirage",
    "mrg": "Mirage",
    "inferno": "Inferno",
    "inf": "Inferno",
    "train": "Train",
    "trn": "Train",
    "tuscan": "Tuscan",
    "tus": "Tuscan",
    "cobblestone": "Cobblestone",
    "cbl": "Cobblestone",
    "cbble": "Cobblestone",
    "cache": "Cache",
    "cch": "Cache",
    "vertigo": "Vertigo",
    "vtg": "Vertigo",
}


def map_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower().removeprefix("de_"))


def canonical_map_name(name: str) -> str:
    return _MAP_ALIASES.get(map_key(name), name.strip())
