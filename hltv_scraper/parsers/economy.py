"""Parser for a map's economy page, e.g. https://www.hltv.org/stats/matches/economy/mapstatsid/240943/...

"First half round history" / "Second half round history" (and overtime halves): one table per
half, one row per team, one cell per round with the round start equipment value ("Equipment
value: 4000") and an icon naming the side, the buy type and the outcome (ctForcebuyLoss.svg).
"""

from __future__ import annotations

import re

from ..models import RoundEconomy
from .common import make_soup, text

_VALUE = re.compile(r"(\d[\d,]*)")
_ICON = re.compile(r"/(ct|t)([A-Za-z]+?)(Win|Loss)\.svg$")
_BUYS = {"pistol": "pistol", "eco": "eco", "forcebuy": "half_buy", "semibuy": "half_buy",
         "halfbuy": "half_buy", "riflearmor": "full_buy", "fullbuy": "full_buy"}


# Economy pages' parser version (separate from MAPSTATS_VERSION, the overview pages'): bump when this
# parser extracts more, and only the economy pages are read again.
ECONOMY_VERSION = 1


class EconomyParseError(ValueError):
    pass


def parse_economy(html: str) -> list[RoundEconomy]:
    soup = make_soup(html)
    tables = soup.select("table.equipment-categories")
    if not tables:
        raise EconomyParseError("no round history tables found - has the economy page layout changed?")
    out: list[RoundEconomy] = []
    round_no = 0
    for half, table in enumerate(tables, 1):
        rows = table.select("tr.team-categories") or table.select("tr")
        start = round_no
        for row in rows:
            logo = row.select_one("td.team img") or row.select_one("img.team-logo")
            team = (logo.get("title") or logo.get("alt") or "").strip() if logo else ""
            if not team:
                continue
            n = start
            for cell in row.select("td.equipment-category-td"):
                n += 1
                value = _VALUE.search(cell.get("title") or "")
                icon = cell.select_one("img")
                m = _ICON.search(icon.get("src") or "") if icon else None
                if not value or not m:
                    raise EconomyParseError(f"round {n}: unreadable cell {text(cell)[:40]!r}")
                buy = _BUYS.get(m.group(2).lower())
                if buy is None:
                    raise EconomyParseError(f"round {n}: unknown buy type {m.group(2)!r}")
                if buy == "pistol" and n != start + 1:
                    buy = "eco"   # HLTV draws any sub-$5K buy as a pistol; only a half's first round is one
                out.append(RoundEconomy(n, half, team, m.group(1), int(value.group(1).replace(",", "")), buy,
                                        m.group(3) == "Win"))
            round_no = max(round_no, n)
    if not out:
        raise EconomyParseError("no rounds found on the economy page")
    rounds = {r.round for r in out}
    teams = {r.team for r in out}
    if len(teams) != 2 or any(sum(1 for r in out if r.round == n) != 2 for n in rounds):
        raise EconomyParseError(f"expected two teams on every round (teams {sorted(teams)})")
    if sum(1 for r in out if r.won) != len(rounds):
        raise EconomyParseError("every round must have exactly one winner")
    return out
