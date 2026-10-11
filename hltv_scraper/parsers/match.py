"""Parser for a single match page, e.g. https://www.hltv.org/matches/2389273/...

Extracts the series and per-map/per-side round scores, plus the detailed
player statistics tables (traditional and eco-adjusted) for every map tab.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, timezone

from ..models import VetoStep, Match, MapPlayed, MapScore, PlayerStat, Team
from .common import (
    canonical_map_name,
    map_key,
    classes,
    make_soup,
    parse_int,
    parse_number,
    player_from_href,
    team_id_from_href,
    text,
)

_SIDE_BY_TABLE = {"totalstats": "total", "ctstats": "ct", "tstats": "t"}
_SIDES_IN_ORDER = ["total", "ct", "t"]
_STAT_COLUMNS = {"kd", "adr", "roundSwing", "kast", "rating"}


class MatchParseError(ValueError):
    pass


def parse_match(html: str, match_id: int) -> Match:
    soup = make_soup(html)
    team1, score1 = _team(soup, "team1-gradient")
    team2, score2 = _team(soup, "team2-gradient")
    if team1 is None or team2 is None:
        raise MatchParseError(f"match {match_id}: could not find both teams")

    match = Match(
        match_id=match_id,
        date=_date(soup),
        event=_event(soup),
        team1=team1,
        team2=team2,
        lan=_lan(soup),
    )

    if score1 is not None and score2 is not None:
        match.scores += [
            MapScore(team1.team_id, "All", "total", score1),
            MapScore(team2.team_id, "All", "total", score2),
        ]
    match.vetoes = _vetoes(soup, team1, team2)
    picked = {map_key(v.map): v.team_id for v in match.vetoes if v.action == "picked"}
    for number, holder in enumerate(soup.select(".mapholder"), 1):
        rows = _map_scores(holder, team1, team2)
        match.scores += rows
        if rows:  # played: keep its place in the series (Map 1, 2, 3) and its stats page
            link = holder.select_one('a[href*="/mapstatsid/"]')
            href = link.get("href") if link else None
            sid = re.search(r"/mapstatsid/(\d+)", href or "")
            match.maps.append(MapPlayed(rows[-1].map, number, int(sid.group(1)) if sid else None, href,
                                        start_ct=_start_ct(holder, team1, team2),
                                        picked_by=picked.get(map_key(rows[-1].map))))
        if map_key(text(holder.select_one(".mapname"))) == "default":
            match.forfeited_maps += 1

    names_to_ids = {team1.name.lower(): team1.team_id, team2.name.lower(): team2.team_id}
    for map_name, content in _stats_tabs(soup):
        for stat, player_name in _player_stats(content, map_name, names_to_ids):
            match.player_stats.append(stat)
            match.players.setdefault(stat.player_id, player_name)
    return match


def _team(soup, gradient: str) -> tuple[Team | None, int | None]:
    box = soup.select_one(f".teamsBox .{gradient}") or soup.select_one(f".{gradient}")
    if box is None:
        return None, None
    link = box.select_one('a[href*="/team/"]')
    team_id = team_id_from_href(link.get("href") if link else None)
    name = text(box.select_one(".teamName"))
    if team_id is None or not name:
        return None, None
    score = parse_int(text(box.select_one(".won, .lost, .tie")))
    return Team(team_id, name, *_flag(soup, box, gradient)), score


def _flag(soup, box, gradient: str) -> tuple[str | None, str | None]:
    """The team's country, from the flag HLTV shows next to it:
    <img alt="Russia" src="/img/static/flags/300x200/RU.png" class="team1" title="Russia"> -> ("RU", "Russia")."""
    side = gradient.split("-")[0]                      # "team1" / "team2"
    img = soup.select_one(f".teamsBox img.{side}") or (box.parent.select_one("img:not(.logo)") if box.parent else None)
    if img is None:
        return None, None
    m = re.search(r"/flags/\d+x\d+/([A-Za-z]{2,3})\.", img.get("src") or "")
    name = (img.get("title") or img.get("alt") or "").strip() or None
    return (m.group(1).upper() if m else None), name


def _lan(soup) -> bool | None:
    """LAN or online, from the match format line: "Best of 3 (LAN)" / "Best of 3 (Online)"."""
    for tag in soup.select(".preformatted-text, .veto-box"):
        t = text(tag).lower()
        if "(lan)" in t:
            return True
        if "(online)" in t:
            return False
    return None


def _date(soup) -> date:
    tag = soup.select_one(".timeAndEvent .date") or soup.select_one(".date[data-unix]")
    if tag is None:
        raise MatchParseError("match date not found")
    unix = tag.get("data-unix")
    if unix and unix.isdigit():
        return datetime.fromtimestamp(int(unix) / 1000, tz=timezone.utc).date()
    # "18th of January 2026"
    cleaned = re.sub(r"(\d+)(st|nd|rd|th)( of)?", r"\1", text(tag))
    return datetime.strptime(cleaned, "%d %B %Y").date()


def _event(soup) -> str:
    tag = soup.select_one('.timeAndEvent a[href*="/events/"]') or soup.select_one(".timeAndEvent .event")
    if tag is None:
        return ""
    return tag.get("title") or text(tag)


def _map_scores(holder, team1: Team, team2: Team) -> list[MapScore]:
    """Round scores for one played map: per side and in total."""
    name = text(holder.select_one(".mapname"))
    half = holder.select_one(".results-center-half-score")
    if not name or map_key(name) in {"default", "tba"} or half is None or not text(half):
        return []  # unplayed or forfeited map
    map_name = canonical_map_name(name)

    sides: dict[tuple[int, str], int] = defaultdict(int)
    totals = [0, 0]
    numbers = [s for s in half.find_all("span") if parse_int(text(s)) is not None]
    if numbers:
        # Spans come in (team1, team2) pairs: regulation halves carry a ct/t
        # class, overtime halves may not.
        for i in range(0, len(numbers) - 1, 2):
            for team, span, idx in ((team1, numbers[i], 0), (team2, numbers[i + 1], 1)):
                score = parse_int(text(span))
                totals[idx] += score
                side = next((c for c in ("ct", "t") if c in classes(span)), None)
                if side:
                    sides[(team.team_id, side)] += score
    else:
        # Fall back to plain text such as "(7:5; 6:3) (3:1)".
        for a, b in re.findall(r"(\d+)\s*:\s*(\d+)", text(half)):
            totals[0] += int(a)
            totals[1] += int(b)

    # The big score next to each team name is authoritative for the total.
    team_scores = [parse_int(text(s)) for s in holder.select(".results-team-score")]
    if len(team_scores) == 2 and None not in team_scores:
        totals = team_scores

    rows = [MapScore(team_id, map_name, side, score) for (team_id, side), score in sides.items()]
    rows += [
        MapScore(team1.team_id, map_name, "total", totals[0]),
        MapScore(team2.team_id, map_name, "total", totals[1]),
    ]
    return rows


_VETO_STEP = re.compile(r"^(\d+)\.\s*(.+?)\s+(removed|picked)\s+(.+)$")
_VETO_LEFT = re.compile(r"^(\d+)\.\s*(.+?)\s+was left over")


def _vetoes(soup, team1: Team, team2: Team) -> list[VetoStep]:
    """The map veto from the match page: "1. Metizport removed Dust2 ... 7. Cache was left over"."""
    def team_of(name: str) -> int | None:
        n = name.strip().lower()
        for team in (team1, team2):
            if team.name.lower() == n:
                return team.team_id
        for team in (team1, team2):   # "Team Vitality" vs "Vitality"
            a = team.name.lower()
            if a and n and (a in n or n in a):
                return team.team_id
        return None

    for box in soup.select(".veto-box"):
        t = " ".join(text(box).split())
        if not re.search(r"\d+\.\s", t) or ("removed" not in t and "picked" not in t):
            continue
        steps = []
        for piece in re.split(r"\s+(?=\d+\.\s)", t):
            m = _VETO_LEFT.match(piece)
            if m:
                steps.append(VetoStep(int(m.group(1)), None, "leftover", canonical_map_name(m.group(2))))
                continue
            m = _VETO_STEP.match(piece)
            if m:
                steps.append(VetoStep(int(m.group(1)), team_of(m.group(2)), m.group(3), canonical_map_name(m.group(4))))
        return sorted(steps, key=lambda v: v.step)
    return []


def _start_ct(holder, team1: Team, team2: Team) -> int | None:
    """The team that started the map on CT: the side class of the first regulation half scores."""
    half = holder.select_one(".results-center-half-score")
    if half is None:
        return None
    numbers = [s for s in half.find_all("span") if parse_int(text(s)) is not None]
    if len(numbers) < 2:
        return None
    for team, span in ((team1, numbers[0]), (team2, numbers[1])):
        if "ct" in classes(span):
            return team.team_id
    return None


def _stats_tabs(soup):
    """Yield (map name, .stats-content element) for every statistics tab."""
    contents = soup.select(".stats-content")
    by_id = {c.get("id"): c for c in contents if c.get("id")}
    links = soup.select(".stats-menu-link")
    for i, link in enumerate(links):
        full = link.select_one(".dynamic-map-name-full") or link
        content = by_id.get(f"{full.get('id')}-content")
        if content is None and i < len(contents):
            content = contents[i]
        if content is None:
            continue
        name = text(full)
        yield ("All" if name.lower().startswith("all") else canonical_map_name(name)), content


def _player_stats(content, map_name: str, names_to_ids: dict[str, int]):
    tables = content.select("table.totalstats, table.ctstats, table.tstats") or content.select("table")
    seen: dict[tuple[int, int], int] = defaultdict(int)
    for table in tables:
        side = next((_SIDE_BY_TABLE[c] for c in classes(table) if c in _SIDE_BY_TABLE), None)
        team_link = table.select_one(".teamName")
        team_id = team_id_from_href(team_link.get("href") if team_link else None)
        if team_id is None and team_link is not None:
            team_id = names_to_ids.get(text(team_link).lower())
        if team_id is None:
            continue

        for row in table.select("tr"):
            player_link = row.select_one('.players a[href*="/player"]')
            player = player_from_href(player_link.get("href") if player_link else None)
            if player is None:
                continue
            player_id, slug = player
            # Without table classes, a player's tables appear as total, ct, t.
            row_side = side or _SIDES_IN_ORDER[min(seen[(player_id, team_id)], 2)]
            seen[(player_id, team_id)] += 1
            nick = text(row.select_one(".player-nick")) or slug
            yield _stat_row(row, player_id, team_id, map_name, row_side), nick


def _stat_row(row, player_id: int, team_id: int, map_name: str, side: str) -> PlayerStat:
    values: dict[str, float | int | None] = {}
    for cell in row.find_all("td"):
        cls = classes(cell)
        column = next((c for c in _STAT_COLUMNS if c in cls), None)
        if column is None:
            continue
        eco = "eco-adjusted-data" in cls
        raw = text(cell)
        if column == "kd":
            m = re.match(r"\s*(\d+)\s*-\s*(\d+)", raw)
            k, d = (int(m.group(1)), int(m.group(2))) if m else (None, None)
            values["ek" if eco else "k"] = k
            values["ed" if eco else "d"] = d
        elif column == "roundSwing":
            values["round_swing"] = parse_number(raw)
        elif column == "rating":
            values["rating"] = parse_number(raw)
        else:  # adr / kast
            values[("e" if eco else "") + column] = parse_number(raw)
    return PlayerStat(player_id=player_id, team_id=team_id, map=map_name, side=side, **values)
