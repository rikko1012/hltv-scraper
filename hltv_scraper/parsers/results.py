"""Parser for https://www.hltv.org/results."""

from __future__ import annotations

from ..models import Result
from .common import absolute_url, make_soup, match_id_from_url, parse_int, text


def parse_results(html: str) -> list[Result]:
    soup = make_soup(html)
    # The page opens with a "featured results" block that repeats entries from
    # the main list without the event name, so the main list is read first.
    entries = sorted(soup.select(".result-con"), key=lambda e: e.find_parent(class_="big-results") is not None)
    results: list[Result] = []
    seen: set[int] = set()
    for entry in entries:
        link = entry.select_one('a[href*="/matches/"]')
        if link is None:
            continue
        url = absolute_url(link["href"])
        match_id = match_id_from_url(url)
        if match_id is None or match_id in seen:
            continue

        team1 = _team_name(entry, ".team1")
        team2 = _team_name(entry, ".team2")
        scores = [parse_int(text(s)) for s in entry.select(".result-score span")]
        scores = [s for s in scores if s is not None]
        event = text(entry.select_one(".event-name")) or text(entry.select_one(".placeholder-text-cell"))
        if not event:
            logo = entry.select_one("img.event-logo")
            event = logo.get("alt", "") if logo else ""
        if not (team1 and team2) or len(scores) != 2:
            continue

        seen.add(match_id)
        results.append(
            Result(
                match_id=match_id,
                team1=team1,
                score1=scores[0],
                team2=team2,
                score2=scores[1],
                event=event,
                url=url,
                format=text(entry.select_one(".map-text")),
            )
        )
    return results


def _team_name(entry, selector: str) -> str:
    holder = entry.select_one(selector)
    if holder is None:
        return ""
    name = text(holder.select_one(".team"))
    if name:
        return name
    logo = holder.select_one("img")
    return logo.get("alt", "") if logo else ""
