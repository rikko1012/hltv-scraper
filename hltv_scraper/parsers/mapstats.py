"""Parser for a map-stats page, e.g. https://www.hltv.org/stats/matches/mapstatsid/240332/...

The scoreboard (one table per team and side: all, CT, T) shows kills with headshot kills
("18 (9)"), opening kills : deaths ("2 : 3"), multi-kill rounds, KAST, clutches won (1vsX),
assists (flash assists), deaths (traded deaths), ADR, round swing and rating, with HLTV's
eco-adjusted kills / deaths / KAST / ADR beside them. The round history shows who won each
round, on which side and how: regulation in one box, overtime (if any) in a second box
(``round-history-overtime``) with a bar before each 3-round half.
"""

from __future__ import annotations

import re

from ..models import MapDetail, MapHeadshots, MapPlayerStat, MapRound
from .common import classes, make_soup, text

# Overview pages (scoreboard + round history). Bump when this parser extracts more: archived pages are re-read.
# 2: overtime rounds (v1 stored no rounds at all for a map that went to overtime). Economy pages have their
# own version (ECONOMY_VERSION in parsers/economy.py), so a change here never sends every economy page back to HLTV.
MAPSTATS_VERSION = 2

_KILLS = re.compile(r"^\s*(\d+)\s*\(\s*(\d+)\s*\)")
_PAIR = re.compile(r"^\s*(\d+)\s*:\s*(\d+)")
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
_SIDE_BY_TABLE = {"totalstats": "total", "ctstats": "ct", "tstats": "t"}
# round history icons -> (winner side, how the round was won)
_OUTCOMES = {"ct_win": ("ct", "elimination"), "t_win": ("t", "elimination"), "bomb_exploded": ("t", "bomb"),
             "bomb_defused": ("ct", "defuse"), "stopwatch": ("ct", "time")}


class MapStatsParseError(ValueError):
    pass


class RoundHistoryError(MapStatsParseError):
    """The round history is there but does not add up (rows that cannot be paired, a running score
    that skips, wins that differ from the map score): no rounds are stored and the reason is logged."""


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


_SCORE_TITLE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")


def _team_of_row(row) -> str:
    logo = row.select_one(".round-history-team")
    return (logo.get("title") or logo.get("alt") or "").strip() if logo else ""


def _box_slots(row) -> list[tuple[int, str | None, str]]:
    """One team row of a box: (half within the box, icon or None for an empty slot, title)."""
    half, slots = 0, []
    for child in row.children:
        if getattr(child, "name", None) is None:
            continue
        if "round-history-bar" in classes(child):
            half += 1
        elif "round-history-outcome" in classes(child):
            m = re.search(r"/([a-zA-Z_]+)\.svg", child.get("src") or "")
            icon = m.group(1) if m else None
            slots.append((max(half, 1), None if icon in (None, "emptyHistory") else icon, (child.get("title") or "").strip()))
    return slots


def _final_score(soup) -> dict[str, int]:
    """The map score in the page header: team name -> rounds won ({} when the header is missing)."""
    out = {}
    for side in soup.select(".match-info-box .team-left, .match-info-box .team-right"):
        name, score = side.select_one("a"), side.select_one(".bold")
        if name is not None and score is not None and text(score).isdigit():
            out[text(name)] = int(text(score))
    return out if len(out) == 2 else {}


def _rounds(soup) -> list[MapRound]:
    """The round history: one box for regulation, one more for overtime when the map went there.
    Each box holds two team rows of icons with a bar before each half. Rounds are numbered on
    through the boxes (1-24, then 25, 26, ...) and so are halves (1, 2, then overtime halves 3,
    4, ...). Raises RoundHistoryError when the rows cannot be paired or do not add up: the icons'
    running score ("12-11") must count up round by round, and the wins must equal the map score
    in the page header."""
    boxes = soup.select("div.round-history-con")
    if not boxes:
        if soup.select(".round-history-team-row"):
            raise RoundHistoryError("round history rows outside a round-history box")
        return []   # no round history on the page: nothing to read
    out: list[MapRound] = []
    names: tuple[str, str] | None = None
    halves_before = 0
    for bi, box in enumerate(boxes, 1):
        rows = box.select(".round-history-team-row")
        if len(rows) != 2:
            raise RoundHistoryError(f"round history box {bi}: {len(rows)} team rows, expected 2")
        (team_a, a), (team_b, b) = [(_team_of_row(r), _box_slots(r)) for r in rows]
        if not team_a or not team_b or team_a == team_b:
            raise RoundHistoryError(f"round history box {bi}: team names missing or equal")
        if names is None:
            names = (team_a, team_b)
        elif (team_a, team_b) != names:
            raise RoundHistoryError(f"round history box {bi}: teams {team_a!r} / {team_b!r} differ from the first box")
        if len(a) != len(b):
            raise RoundHistoryError(f"round history rows differ in length ({len(a)} vs {len(b)}) in box {bi}")
        halves_here = 0
        for n, ((half, ia, ta), (_, ib, tb)) in enumerate(zip(a, b)):
            if ia is None and ib is None:
                # a half's row has 12 slots (3 in overtime): after a 13-9 map the last slots are empty on both rows
                if any(x or y for (_, x, _), (_, y, _) in zip(a[n + 1:], b[n + 1:])):
                    raise RoundHistoryError(f"round {len(out) + 1}: no winner, but later rounds have one")
                break
            if ia is not None and ib is not None:
                raise RoundHistoryError(f"round {len(out) + 1}: both teams marked as the winner")
            winner, icon, title = (team_a, ia, ta) if ia else (team_b, ib, tb)
            if icon not in _OUTCOMES:
                raise RoundHistoryError(f"round {len(out) + 1}: unknown outcome icon {icon!r}")
            side, how = _OUTCOMES[icon]
            halves_here = max(halves_here, half)
            out.append(MapRound(len(out) + 1, halves_before + half, winner, side, how))
            wins_a = sum(1 for r in out if r.winner == team_a)
            m = _SCORE_TITLE.match(title)
            if not m or (int(m.group(1)), int(m.group(2))) != (wins_a, len(out) - wins_a):
                raise RoundHistoryError(f"round {len(out)}: score {title!r} on the page, {wins_a}-{len(out) - wins_a} counted")
        halves_before += halves_here
    if not out:
        raise RoundHistoryError("round history without a single played round")
    final = _final_score(soup)
    if final:
        won = {names[0]: sum(1 for r in out if r.winner == names[0])}
        won[names[1]] = len(out) - won[names[0]]
        if won != final:
            raise RoundHistoryError(f"round history wins {won} differ from the map score {final}")
    return out


def parse_rounds(html: str) -> list[MapRound]:
    """The round history alone (raises RoundHistoryError when it does not add up)."""
    return _rounds(make_soup(html))


def parse_mapstats_detail(html: str) -> MapDetail:
    """The scoreboard and the round history. A round history that does not add up leaves
    ``rounds`` empty and says why in ``rounds_error`` - the scoreboard (headshots, what the grader
    settles on) is still returned, so a round-history problem never holds back the kills."""
    soup = make_soup(html)
    try:
        rounds, error = _rounds(soup), None
    except RoundHistoryError as e:
        rounds, error = [], str(e)
    detail = MapDetail(_players(soup), rounds, error)
    if not detail.headshots:
        raise MapStatsParseError("no kills (headshots) cells found - has the map-stats layout changed?")
    return detail
