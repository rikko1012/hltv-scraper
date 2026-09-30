"""Parser for https://www.hltv.org/valve-ranking/teams/ (Valve Regional Standings)."""

from __future__ import annotations

from ..models import RankedTeam
from .common import make_soup, parse_int, team_id_from_href, text


def parse_rankings(html: str) -> list[RankedTeam]:
    soup = make_soup(html)
    blocks = soup.select(".ranked-team") or soup.select(".bg-holder")
    teams: list[RankedTeam] = []
    seen: set[int] = set()
    for block in blocks:
        name = text(block.select_one(".name"))
        team_id = next(
            (tid for a in block.select("a[href]") if (tid := team_id_from_href(a["href"])) is not None), None
        )
        if not name or (team_id is not None and team_id in seen):
            continue
        # ".points" reads like "(1976 points)"
        points = parse_int(text(block.select_one(".points"))) or 0
        rank = parse_int(text(block.select_one(".position"))) or len(teams) + 1
        if team_id is not None:
            seen.add(team_id)
        teams.append(RankedTeam(rank=rank, team_id=team_id, name=name, points=points))
    return teams
