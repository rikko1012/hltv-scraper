"""Parser for a map-stats page, e.g. https://www.hltv.org/stats/matches/mapstatsid/240332/...

The match page only shows K-D; the map-stats scoreboard shows kills with headshot
kills in brackets ("18 (9)"). One row per player, from the all-sides table.
"""

from __future__ import annotations

import re

from ..models import MapHeadshots
from .common import classes, make_soup, text

_KILLS = re.compile(r"^\s*(\d+)\s*\(\s*(\d+)\s*\)")


class MapStatsParseError(ValueError):
    pass


def parse_mapstats(html: str) -> list[MapHeadshots]:
    soup = make_soup(html)
    tables = soup.select("table.stats-table.totalstats") or soup.select("table.stats-table")
    found: dict[int, MapHeadshots] = {}
    for table in tables:
        for row in table.select("tr"):
            link = row.select_one('a[href*="/stats/players/"]')
            pid = re.search(r"/stats/players/(\d+)", link.get("href") if link else "")
            if not pid or int(pid.group(1)) in found:
                continue
            cell = next((td for td in row.find_all("td")
                         if any(c.startswith("st-kills") for c in classes(td))
                         and "eco-adjusted-data" not in classes(td)), None)
            m = _KILLS.match(text(cell)) if cell is not None else None
            if m:
                k, hs = int(m.group(1)), int(m.group(2))
                if hs > k:
                    raise MapStatsParseError(f"player {pid.group(1)}: {hs} headshots > {k} kills")
                found[int(pid.group(1))] = MapHeadshots(int(pid.group(1)), k, hs)
    if not found:
        raise MapStatsParseError("no kills (headshots) cells found - has the map-stats layout changed?")
    return list(found.values())
