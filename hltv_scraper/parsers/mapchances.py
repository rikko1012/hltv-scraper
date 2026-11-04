"""HLTV's veto simulation on an upcoming match page ("Maps" box, "Simulated" toggle).

HLTV runs 1000 simulated vetoes per upcoming match and shows:

* "Map chances": how likely each map is to be played at all, in any order;
* the likeliest simulated vetoes ("Likeliest", "2nd", "3rd" tabs), with the share of
  simulations in which each step happens just as shown, and the share that play exactly
  that veto's maps ("Dust2, Ancient and Anubis played in 16% of simulations").

The box only appears once both teams are known; finished matches show the real veto instead.
"""

from __future__ import annotations

import re

from ..models import MapChances, SimulatedVeto, SimulatedVetoStep
from .common import canonical_map_name, make_soup, text


class MapChancesParseError(ValueError):
    """The simulation box is on the page but could not be read (HLTV changed its layout?)."""


_PCT = re.compile(r"^\s*(\d{1,3})\s*%\s*$")
_STEP = re.compile(r"^\s*(\d+)\.\s*(.*?)\s+(removes|picks)\s+(.+?)\s*$")
_LEFT = re.compile(r"^\s*(\d+)\.\s*(.+?)\s+is left over\s*$")
_MAPS_LINE = re.compile(r"^\s*(.+?)\s+(?:was|were)?\s*played in (\d{1,3})% of simulations\s*$")
_ACTIONS = {"removes": "removed", "picks": "picked"}


def _pct(node, what: str) -> int:
    m = _PCT.match(text(node) if node is not None else "")
    if not m or int(m.group(1)) > 100:
        raise MapChancesParseError(f"{what}: no percentage in {text(node) if node is not None else None!r}")
    return int(m.group(1))


def _maps(names: str) -> tuple[str, ...]:
    return tuple(canonical_map_name(n) for n in re.split(r",\s*|\s+and\s+", names) if n.strip())


def _step(row) -> SimulatedVetoStep:
    label = row.find("span")
    chance = _pct(row.select_one(".simulated-veto-step-chance"), "veto step")
    team_node = label.select_one(".simulated-veto-team-name") if label else None
    words = text(label) if label else ""
    if m := _LEFT.match(words):
        return SimulatedVetoStep(int(m.group(1)), None, "leftover", canonical_map_name(m.group(2)), chance)
    if (m := _STEP.match(words)) and team_node is not None:
        return SimulatedVetoStep(int(m.group(1)), text(team_node), _ACTIONS[m.group(3)],
                                 canonical_map_name(m.group(4)), chance)
    raise MapChancesParseError(f"unreadable veto step {words!r}")


def parse_map_chances(html: str, match_id: int) -> MapChances | None:
    """The veto simulation of an upcoming match page; None when the page has none."""
    soup = make_soup(html)
    box = soup.select_one("details.simulated-veto-chances")
    if box is None:
        return None
    chances = []
    for row in box.select(".simulated-veto-chances-list .simulated-veto-step"):
        name = row.find("span")
        chances.append((canonical_map_name(text(name)),
                        _pct(row.select_one(".simulated-veto-step-chance"), "map chance")))
    if not chances or any(not m for m, _ in chances):
        raise MapChancesParseError("the Map chances list is empty")
    if len({m for m, _ in chances}) != len(chances):
        raise MapChancesParseError(f"a map is listed twice in Map chances: {chances}")

    vetoes = []
    sim = soup.select_one(".veto-box.simulated-veto")
    for alt in sim.select(".simulated-veto-alt") if sim else []:
        rank = next((int(c.rsplit("--", 1)[1]) + 1 for c in alt.get("class", [])
                     if re.fullmatch(r"simulated-veto-alt--\d+", c)), None)
        steps = tuple(_step(row) for row in alt.select(".simulated-veto-step"))
        if rank is None or not steps:
            raise MapChancesParseError("a simulated veto without a rank or steps")
        if [s.step for s in steps] != list(range(1, len(steps) + 1)):
            raise MapChancesParseError(f"simulated veto {rank}: steps out of order")
        maps, chance = (), None
        line = alt.select_one(".simulated-veto-maps-line")
        if line is not None:
            m = _MAPS_LINE.match(text(line))
            if not m:
                raise MapChancesParseError(f"unreadable simulated maps line {text(line)!r}")
            maps, chance = _maps(m.group(1)), int(m.group(2))
        played = tuple(s.map for s in steps if s.action in ("picked", "leftover"))
        if maps and set(maps) != set(played):
            raise MapChancesParseError(f"simulated veto {rank}: maps line {maps} does not match its picks {played}")
        vetoes.append(SimulatedVeto(rank, steps, maps or played, chance))
    return MapChances(match_id, tuple(chances), tuple(vetoes))
