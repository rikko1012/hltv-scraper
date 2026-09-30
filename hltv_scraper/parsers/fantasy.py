"""Parser for a saved HLTV fantasy "money draft" page.

Fantasy pages require a logged-in session, so the page is saved from a browser
(File > Save Page As) and parsed offline.
"""

from __future__ import annotations

import re

from ..models import FantasyPick
from .common import make_soup, parse_int, player_from_href, text


def parse_fantasy(html: str, title: str | None = None, fantasy_id: int | None = None) -> list[FantasyPick]:
    soup = make_soup(html)
    draft = soup.select_one(".fantasyMoneyDraft")
    if draft is None:
        raise ValueError("no .fantasyMoneyDraft section found - is this a fantasy draft page?")

    if fantasy_id is None:
        fantasy_id = _fantasy_id(soup)
    if title is None:
        title = _title(soup)

    picks: list[FantasyPick] = []
    for team in draft.select(".teamCon"):
        team_name = text(team.select_one(".teamHeader .teamName"))
        for player in team.select(".teamPlayer"):
            link = player.select_one("a.player-stats-link") or player.select_one('a[href*="/player"]')
            parsed = player_from_href(link.get("href") if link else None)
            cost = parse_int(text(player.select_one(".playerButtonText")))
            if parsed is None or cost is None:
                continue
            player_id, player_name = parsed
            picks.append(
                FantasyPick(
                    fantasy_id=fantasy_id,
                    title=title,
                    team=team_name,
                    player_id=player_id,
                    player_name=text(player.select_one(".playerName, .text-ellipsis")) or player_name,
                    cost=cost // 1000 if cost >= 1000 else cost,
                )
            )
    return picks


def _fantasy_id(soup) -> int:
    for link in soup.select('a[href*="/fantasy/"]'):
        m = re.search(r"/fantasy/(\d+)/", link.get("href", ""))
        if m:
            return int(m.group(1))
    canonical = soup.select_one('link[rel="canonical"], meta[property="og:url"]')
    m = re.search(r"/fantasy/(\d+)/", (canonical.get("href") or canonical.get("content", "")) if canonical else "")
    if m:
        return int(m.group(1))
    raise ValueError("could not determine fantasy id; pass it explicitly")


def _title(soup) -> str:
    for selector in (".fantasy-event-name", ".eventname", "h1"):
        found = text(soup.select_one(selector))
        if found:
            return found
    title = text(soup.title)
    return re.sub(r"\s*[|-]\s*HLTV.*$", "", title).removesuffix(" fantasy").strip() or "Unknown fantasy"
