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

# bump a kind's version when its parser extracts more: pages read by an older one are read again
# overview 2 (2026-10-23): overtime rounds (the round history's second box) were dropped
MAPSTATS_VERSIONS = {"overview": 2, "economy": 1}

_KILLS = re.compile(r"^\s*(\d+)\s*\(\s*(\d+)\s*\)")
_PAIR = re.compile(r"^\s*(\d+)\s*:\s*(\d+)")
_SCORE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")   # running score on a round icon: "13-12"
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


def _team_row(row) -> tuple[str, list[tuple[int, str | None, str]]]:
    """One team's row of a round-history box: (team, [(half in this box, icon, running score)])."""
    logo = row.select_one(".round-history-team")
    team = (logo.get("title") or logo.get("alt") or "").strip() if logo else ""
    half, icons = 0, []
    for child in row.children:
        if getattr(child, "name", None) is None:
            continue
        if "round-history-bar" in classes(child):
            half += 1
        elif "round-history-outcome" in classes(child):
            m = re.search(r"/([a-z_A-Z]+)\.svg", child.get("src") or "")
            icon = m.group(1) if m else None
            icons.append((max(half, 1), None if icon in (None, "emptyHistory") else icon, (child.get("title") or "").strip()))
    return team, icons


def _rounds(soup) -> list[MapRound]:
    """The round history: one box for regulation and, after a draw, one for overtime (3-round
    halves). Each box holds two team rows of icons with a bar before each half; rounds and
    halves are numbered on across the boxes (overtime starts at round 25, half 3)."""
    boxes = soup.select(".round-history-con")
    if not boxes:
        if soup.select(".round-history-team-row"):
            raise MapStatsParseError("round history rows outside a round-history box")
        return []
    teams: tuple[str, str] | None = None
    a: list[tuple[int, str | None, str]] = []
    b: list[tuple[int, str | None, str]] = []
    halves = 0
    for box in boxes:
        rows = box.select(".round-history-team-row")
        if len(rows) != 2:
            raise MapStatsParseError(f"a round history box has {len(rows)} team rows, not 2")
        (team_a, ra), (team_b, rb) = _team_row(rows[0]), _team_row(rows[1])
        if teams is None:
            teams = (team_a, team_b)
        elif (team_a, team_b) != teams:
            raise MapStatsParseError(f"overtime rows are {team_a} / {team_b}, regulation {teams[0]} / {teams[1]}")
        if len(ra) != len(rb):
            raise MapStatsParseError(f"round history rows differ in length ({len(ra)} vs {len(rb)})")
        a += [(halves + h, icon, title) for h, icon, title in ra]
        b += [(halves + h, icon, title) for h, icon, title in rb]
        halves += max((h for h, _, _ in ra), default=0)
    team_a, team_b = teams
    out, score = [], [0, 0]
    for n, ((half, ia, ta), (_, ib, tb)) in enumerate(zip(a, b), 1):
        if ia is None and ib is None:
            # a half's row has a slot per round: after a 13-9 map the last slots are empty on both rows
            if any(x or y for (_, x, _), (_, y, _) in zip(a[n:], b[n:])):
                raise MapStatsParseError(f"round {n}: no winner, but later rounds have one")
            break
        if ia is not None and ib is not None:
            raise MapStatsParseError(f"round {n}: both teams marked as the winner")
        winner, icon, title = (team_a, ia, ta) if ia else (team_b, ib, tb)
        if icon not in _OUTCOMES:
            raise MapStatsParseError(f"round {n}: unknown outcome icon {icon!r}")
        score[0 if ia else 1] += 1
        shown = _SCORE.match(title)
        if not shown or [int(shown.group(1)), int(shown.group(2))] != score:
            raise MapStatsParseError(f"round {n}: running score {title!r}, counted {score[0]}-{score[1]}")
        side, how = _OUTCOMES[icon]
        out.append(MapRound(n, half, winner, side, how))
    return out


def parse_mapstats_detail(html: str) -> MapDetail:
    soup = make_soup(html)
    detail = MapDetail(_players(soup), _rounds(soup))
    if not detail.headshots:
        raise MapStatsParseError("no kills (headshots) cells found - has the map-stats layout changed?")
    return detail
