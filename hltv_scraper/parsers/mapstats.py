"""Parser for a map-stats page, e.g. https://www.hltv.org/stats/matches/mapstatsid/240332/...

The scoreboard (one table per team and side: all, CT, T) shows kills with headshot kills
("18 (9)"), opening kills : deaths ("2 : 3"), multi-kill rounds, KAST, clutches won (1vsX),
assists (flash assists), deaths (traded deaths), ADR, round swing and rating, with HLTV's
eco-adjusted kills / deaths / KAST / ADR beside them. The round history shows who won each
round, on which side and how.
"""

from __future__ import annotations

import re

from ..models import MapDetail, MapHeadshots, MapPlayerStat, MapRound
from .common import classes, make_soup, text

MAPSTATS_VERSION = 1  # bump when this parser extracts more: archived pages are re-read

_KILLS = re.compile(r"^\s*(\d+)\s*\(\s*(\d+)\s*\)")
_PAIR = re.compile(r"^\s*(\d+)\s*:\s*(\d+)")
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SIDE_BY_TABLE = {"totalstats": "total", "ctstats": "ct", "tstats": "t"}
# round history icons -> (winner side, how the round was won)
_OUTCOMES = {"ct_win": ("ct", "elimination"), "t_win": ("t", "elimination"), "bomb_exploded": ("t", "bomb"),
             "bomb_defused": ("ct", "defuse"), "stopwatch": ("ct", "time")}


class MapStatsParseError(ValueError):
    pass


def parse_mapstats(html: str) -> list[MapHeadshots]:
    """Kills and headshot kills per player, all sides (what the grader settles headshot lines on)."""
    return parse_mapstats_detail(html).headshots


def _cell(row, name: str, eco: bool = False):
    for td in row.find_all("td"):
        cls = classes(td)
        if name in cls and ("eco-adjusted-data" in cls) == eco and "smartphone-only" not in cls:
            return td
    return None


def _int(td) -> int | None:
    m = _NUMBER.search(text(td)) if td is not None else None
    return int(float(m.group())) if m else None


def _float(td) -> float | None:
    m = _NUMBER.search(text(td).replace("%", "")) if td is not None else None
    return float(m.group()) if m else None


def _pair(td) -> tuple[int | None, int | None]:
    m = _PAIR.match(text(td)) if td is not None else None
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def _kills(td) -> tuple[int | None, int | None]:
    m = _KILLS.match(text(td)) if td is not None else None
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def _players(soup) -> list[MapPlayerStat]:
    out: list[MapPlayerStat] = []
    seen: set[tuple[int, str]] = set()
    for table in soup.select("table.stats-table"):
        side = next((_SIDE_BY_TABLE[c] for c in classes(table) if c in _SIDE_BY_TABLE), "total")
        head = table.select_one("th.st-teamname") or table.select_one("th")
        team = text(head)
        for row in table.select("tr"):
            link = row.select_one('a[href*="/stats/players/"]')
            pid = re.search(r"/stats/players/(\d+)", link.get("href") if link else "")
            if not pid or (int(pid.group(1)), side) in seen:
                continue
            k, hs = _kills(_cell(row, "st-kills"))
            if k is None:
                continue
            if hs > k:
                raise MapStatsParseError(f"player {pid.group(1)}: {hs} headshots > {k} kills")
            a, fa = _kills(_cell(row, "st-assists"))
            d, td = _kills(_cell(row, "st-deaths"))
            ok, od = _pair(_cell(row, "st-opkd"))
            ek, ehs = _kills(_cell(row, "st-kills", eco=True))
            ed, etd = _kills(_cell(row, "st-deaths", eco=True))
            eok, eod = _pair(_cell(row, "st-opkd", eco=True))
            seen.add((int(pid.group(1)), side))
            out.append(MapPlayerStat(
                int(pid.group(1)), team, side, k, hs, a, fa, d, td, ok, od,
                _int(_cell(row, "st-mks")), _int(_cell(row, "st-clutches")),
                _float(_cell(row, "st-kast")), _float(_cell(row, "st-adr")),
                _float(_cell(row, "st-roundSwing")), _float(_cell(row, "st-rating")),
                ek, ehs, ed, etd, eok, eod, _float(_cell(row, "st-kast", eco=True)), _float(_cell(row, "st-adr", eco=True)),
            ))
    return out


def _rounds(soup) -> list[MapRound]:
    """The round history: two team rows of icons, a bar before each half."""
    rows = soup.select(".round-history-team-row")
    if len(rows) != 2:
        return []
    per_team: list[tuple[str, list[tuple[int, str | None]]]] = []   # (team, [(half, icon)])
    for row in rows:
        logo = row.select_one(".round-history-team")
        team = (logo.get("title") or logo.get("alt") or "").strip() if logo else ""
        half, icons = 0, []
        for child in row.children:
            name = getattr(child, "name", None)
            if name is None:
                continue
            if "round-history-bar" in classes(child):
                half += 1
            elif "round-history-outcome" in classes(child):
                m = re.search(r"/([a-z_]+)\.svg", child.get("src") or "")
                icon = m.group(1) if m else None
                icons.append((max(half, 1), None if icon in (None, "emptyHistory") else icon))
        per_team.append((team, icons))
    (team_a, a), (team_b, b) = per_team
    if len(a) != len(b):
        raise MapStatsParseError(f"round history rows differ in length ({len(a)} vs {len(b)})")
    out = []
    for n, ((half, ia), (_, ib)) in enumerate(zip(a, b), 1):
        if ia is None and ib is None:
            # a half's row has 12 slots: after a 13-9 map the last slots are empty on both rows
            if any(x or y for (_, x), (_, y) in zip(a[n:], b[n:])):
                raise MapStatsParseError(f"round {n}: no winner, but later rounds have one")
            break
        if ia is not None and ib is not None:
            raise MapStatsParseError(f"round {n}: both teams marked as the winner")
        winner, icon = (team_a, ia) if ia else (team_b, ib)
        if icon not in _OUTCOMES:
            raise MapStatsParseError(f"round {n}: unknown outcome icon {icon!r}")
        side, how = _OUTCOMES[icon]
        out.append(MapRound(n, half, winner, side, how))
    return out


def parse_mapstats_detail(html: str) -> MapDetail:
    soup = make_soup(html)
    detail = MapDetail(_players(soup), _rounds(soup))
    if not detail.headshots:
        raise MapStatsParseError("no kills (headshots) cells found - has the map-stats layout changed?")
    return detail
