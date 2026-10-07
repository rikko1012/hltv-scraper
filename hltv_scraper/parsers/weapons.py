"""Parser for a player's weapon page, e.g.
https://www.hltv.org/stats/players/weapon/11893/zywoo?startDate=2026-07-07&endDate=2026-10-07

The "Extended weapon overview" lists every weapon with the player's kills in the date
range: ``<div class="stats-row"><div><span>1.</span><span> awp</span></div><span>291</span></div>``.
"""

from __future__ import annotations

import re

from .common import make_soup, text


class WeaponsParseError(ValueError):
    pass


def parse_weapons(html: str) -> dict[str, int]:
    """Kills per weapon (HLTV's weapon names: awp, ak47, m4a1_silencer, ssg08, ...)."""
    soup = make_soup(html)
    title = text(soup.title) if soup.title else ""
    if "weapon" not in title.lower():
        raise WeaponsParseError(f"not a weapon page: {title[:80]!r}")
    kills: dict[str, int] = {}
    for row in soup.select("div.stats-rows div.stats-row"):
        parts = row.find_all("span", recursive=True)
        if len(parts) < 3:
            continue
        rank, weapon, count = (text(p) for p in parts[:3])
        if not re.fullmatch(r"\d+\.", rank) or not re.fullmatch(r"\d+", count):
            continue
        kills[weapon.strip().lower()] = int(count)
    if not kills:
        raise WeaponsParseError("no weapon rows found (layout changed?)")
    return kills
