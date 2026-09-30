"""Parser for https://www.hltv.org/matches (live and upcoming matches).

HLTV has shipped more than one layout of this page (``.upcomingMatch`` /
``.matchTeamName`` and the newer ``.match-wrapper`` / ``.match-teamname``), so
entries are found by their match link and each field is read from whichever
of the known class names is present.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from ..models import UpcomingMatch
from .common import absolute_url, make_soup, match_id_from_url, parse_int, text

_TEAM = ".match-teamname, .matchTeamName, .team-name, .team"
_EVENT = ".match-event-name, .matchEventName, .event-name, .match-event .text-ellipsis"
_FORMAT = ".match-meta, .matchMeta"
_EMPTY = ".match-info-empty, .matchInfoEmpty"


def parse_upcoming(html: str) -> list[UpcomingMatch]:
    soup = make_soup(html)
    matches: dict[int, UpcomingMatch] = {}
    for link in soup.select('a[href*="/matches/"]'):
        match_id = match_id_from_url(link.get("href", ""))
        if match_id is None or match_id in matches:
            continue
        box = _container(link, match_id)
        parsed = _parse_box(box, match_id, absolute_url(link["href"]))
        if parsed is not None:
            matches[match_id] = parsed
    return sorted(matches.values(), key=lambda m: (not m.live, m.time or datetime.max.replace(tzinfo=timezone.utc)))


def _ids(tag) -> set[int]:
    return {i for a in tag.select('a[href*="/matches/"]') if (i := match_id_from_url(a.get("href", ""))) is not None}


def _container(link, match_id: int):
    """The largest ancestor of ``link`` that holds no other match."""
    node = link
    while node.parent is not None and node.parent.name not in ("body", "[document]"):
        if _ids(node.parent) - {match_id}:
            break
        node = node.parent
    return node


def _parse_box(box, match_id: int, url: str) -> UpcomingMatch | None:
    # The element carrying the match's own attributes (live=, data-stars=, team1=).
    wrapper = box if box.has_attr("data-match-id") else box.select_one("[data-match-id]") or box
    flag = wrapper.get("live", wrapper.get("data-live"))
    if flag is not None:
        live = flag == "true"
    else:
        # Older layout: the time cell reads "LIVE". (".matchLive" alone is not
        # enough - the star rating carries that class on every match.)
        live = any(text(t).upper() == "LIVE" for t in box.select(".matchTime, .match-time, .match-meta-live"))
    unix_tag = box if box.get("data-unix") else box.select_one("[data-unix]")
    time = None
    if unix_tag is not None and (unix := unix_tag.get("data-unix", "")).isdigit():
        time = datetime.fromtimestamp(int(unix) / 1000, tz=timezone.utc)
    if time is None and not live:
        return None  # not a schedule entry (news link, sidebar, ...)

    teams = [text(t) for t in box.select(_TEAM) if text(t)]
    teams = list(dict.fromkeys(teams))  # the same name can appear twice (logo alt + label)
    title = text(box.select_one(_EMPTY))
    if len(teams) < 2 and not title:
        teams = _teams_from_slug(url) or teams
    team1, team2 = (teams + ["TBD", "TBD"])[:2] if not title else ("", "")
    if live and not title and "tbd" in (team1.lower(), team2.lower()):
        # bracket slots of an ongoing event inherit its "live" styling
        live = False
        if time is None:
            return None  # unscheduled placeholder

    headline = box if box.get("data-event-headline") else box.select_one("[data-event-headline]")
    event = headline.get("data-event-headline") if headline is not None else text(box.select_one(_EVENT))
    if not event:
        logo = box.select_one("img.matchEventLogo, img.match-event-logo, .match-event img")
        event = (logo.get("title") or logo.get("alt", "")) if logo else ""

    fmt = next((text(t) for t in box.select(_FORMAT) if "bo" in text(t).lower()), "")
    stars = parse_int(wrapper.get("data-stars", "")) if wrapper.get("data-stars") else None
    if stars is None:
        rating = box.select_one(".matchRating, .match-rating")
        stars = len(rating.select("i")) - len(rating.select("i.faded")) if rating else 0

    return UpcomingMatch(
        match_id=match_id,
        time=time,
        team1=team1,
        team2=team2,
        event=event,
        format=fmt.lower(),
        stars=stars,
        live=live,
        url=url,
        title=title,
    )


def _teams_from_slug(url: str) -> list[str]:
    m = re.search(r"/matches/\d+/(.+?)-vs-(.+?)(?:-|$)", url)
    return [m.group(1), m.group(2)] if m else []
