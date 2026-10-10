"""PrizePicks pick'em lines from the projections API (JSON:API).

``projections?league_id=265`` is the whole CS2 board (~5 KB, no login): ``data`` holds one
``projection`` per line, ``included`` the resources it links to: ``new_player`` (name, team),
``duration`` ("MAPS 1-2"), ``stat_type``, ``game``, ``team`` and ``league``.

Sources, tried in order until one answers:

1. ``partner-api.prizepicks.com`` - not behind the bot wall, answers cloud and GitHub
   Actions IPs
2. ``api.prizepicks.com`` - the app's own host; DataDome answers datacenter IPs with a 403
   captcha, a home connection gets through
3. a relay, if one is set (``--pp-relay`` / ``PRIZEPICKS_RELAY_URL``): a small pass-through
   server on another network (e.g. github.com/hsudidhsu/prizepicks-relay on Render, Railway
   or Fly) serving ``GET <relay>/prizepicks/projections?<query>``; ``PRIZEPICKS_RELAY_SECRET``
   is sent as ``X-Relay-Secret``

PrizePicks renumbers leagues now and then (CSGO 124 became CS2 265): when the board comes
back empty, ``/leagues`` is asked for the current id (at most every 30 minutes).
"""

from __future__ import annotations

import logging
import os
import re
import time
from datetime import timezone
from pathlib import Path
from urllib.parse import urlencode

from . import BlockedError, Prop, get_json, normalize_sport, parse_json, parse_time, plain, to_float

log = logging.getLogger(__name__)

BOOK = "prizepicks"
HOSTS = ["https://partner-api.prizepicks.com", "https://api.prizepicks.com"]
HEADERS = {"Origin": "https://app.prizepicks.com", "Referer": "https://app.prizepicks.com/"}
# League ids as listed by GET /leagues (2026-10); a league that moved is looked up again
LEAGUE_IDS = {"CS2": 265, "LOL": 121, "VAL": 159, "DOTA2": 174, "COD": 145, "R6": 274}
QUERY = {"per_page": 1000, "single_stat": "true", "game_mode": "pickem"}
LOOKUP_EVERY = 30 * 60  # seconds between /leagues lookups for a league with an empty board
_looked_up: dict[str, float] = {}

# "LP MAPS 1-2" / "MEIA NOITE MAP 1": the description is the opponent plus the map scope
_MAP_SCOPE = re.compile(r"\s+maps?\s*\d+(?:\s*[-+]\s*\d+)*\s*$", re.I)


def sources(relay: str | None = None) -> list[tuple[str, str, dict]]:
    """(name, projections URL, extra headers) of every source, in the order they are tried."""
    found = [(host.split("//", 1)[1], f"{host}/projections", HEADERS) for host in HOSTS]
    relay = os.environ.get("PRIZEPICKS_RELAY_URL", "") if relay is None else relay
    if relay:
        secret = os.environ.get("PRIZEPICKS_RELAY_SECRET", "")
        found.append(("relay", f"{relay.rstrip('/')}/prizepicks/projections",
                      {"X-Relay-Secret": secret} if secret else {}))
    return found


def _get(url: str, headers: dict) -> dict:
    # a 403 here is a bot wall that will not lift within the run: move on to the next source
    return get_json(url, timeout=30, retries=2, headers=headers, retry_403=False)


def merge(pages: list[dict]) -> dict:
    """Join paginated responses into one body (``included`` de-duplicated)."""
    data, included, seen = [], [], set()
    for body in pages:
        data += body.get("data") or []
        for res in body.get("included") or []:
            key = (res.get("type"), str(res.get("id")))
            if key not in seen:
                seen.add(key)
                included.append(res)
    return {"data": data, "included": included}


def _board(url: str, league_id: int, headers: dict, max_pages: int = 10) -> dict:
    pages, page = [], 1
    while True:
        query = {**QUERY, "league_id": league_id, **({"page": page} if page > 1 else {})}
        body = _get(f"{url}?{urlencode(query)}", headers)
        if not isinstance(body, dict) or not isinstance(body.get("data"), list):
            raise BlockedError(f"{url}: unexpected response {str(body)[:200]}")
        pages.append(body)
        total = int(((body.get("meta") or {}).get("total_pages")) or 1)
        if page >= min(total, max_pages):
            return merge(pages)
        page += 1
        time.sleep(1)


def fetch(league_id: int, relay: str | None = None) -> dict:
    """One league's board from the first source that answers; ``source`` names it."""
    errors = []
    for name, url, headers in sources(relay):
        try:
            body = _board(url, league_id, headers)
        except BlockedError as e:
            errors.append(f"{name}: {e}")
            continue
        if errors:
            log.warning("prizepicks: read from %s (%s)", name, "; ".join(errors))
        body["source"] = name
        return body
    raise BlockedError("every source failed (" + "; ".join(errors) + "). Set a relay "
                       "(PRIZEPICKS_RELAY_URL) or run from a home connection")


def find_league(sport: str) -> int | None:
    """The sport's current league id from ``/leagues`` (None if no source answers or it is not listed)."""
    for host in HOSTS:
        try:
            body = _get(f"{host}/leagues", HEADERS)
        except BlockedError:
            continue
        for league in (body.get("data") if isinstance(body, dict) else None) or []:
            a = league.get("attributes") or {}
            if (not a.get("parent_id") and str(league.get("id", "")).isdigit()
                    and normalize_sport(plain(a.get("name"))) == sport):
                return int(league["id"])
        return None
    return None


def _attrs(resource: dict) -> dict:
    return resource.get("attributes") or {}


def parse(body: dict, include_live: bool = False) -> list[Prop]:
    included = {(r.get("type"), str(r.get("id"))): r for r in body.get("included") or []}

    def linked(resource: dict, rel: str) -> dict:
        ref = ((resource.get("relationships") or {}).get(rel) or {}).get("data")
        return included.get((ref.get("type"), str(ref.get("id"))), {}) if isinstance(ref, dict) else {}

    props = []
    for projection in body.get("data") or []:
        a = _attrs(projection)
        status = a.get("status") or "pre_game"
        if status != "pre_game" and not (include_live and status == "in_game"):
            continue
        player_res = linked(projection, "new_player")
        player = _attrs(player_res)
        if player.get("combo"):  # "A + B" lines: two players' total, not one player's stats
            continue
        line = to_float(a.get("line_score"))
        name = plain(player.get("display_name") or player.get("name"))
        if line is None or not name:
            continue
        team_data = _attrs(linked(player_res, "team_data"))
        team = plain(player.get("team") or team_data.get("name") or team_data.get("abbreviation"))
        scope = plain(_attrs(linked(projection, "duration")).get("name"))
        opponent = plain(a.get("description"))
        if scope and opponent.lower().endswith(" " + scope.lower()):
            opponent = opponent[: -len(scope)]
        opponent = _MAP_SCOPE.sub("", opponent).strip()
        league = plain(_attrs(linked(projection, "league")).get("name") or player.get("league")
                       or a.get("league_ppid"))
        odds_type = str(a.get("odds_type") or "standard").lower()
        if a.get("is_promo") and odds_type == "standard":
            odds_type = "promo"
        # a line PrizePicks offers one way only: goblins and demons, and lines marked
        # allowed_wager_types "over" (More only) or "under"
        wagers = a.get("allowed_wager_types")
        wagers = {wagers} if isinstance(wagers, str) else set(wagers or [])
        start = parse_time(a.get("start_time"))
        props.append(Prop(
            book=BOOK,
            sport=normalize_sport(league),
            league=league,
            player=name,
            team=team,
            opponent=opponent,
            matchup=" vs ".join(sorted(filter(None, {team, opponent}), key=str.casefold)),
            stat=plain(a.get("stat_display_name") or a.get("stat_type")
                       or _attrs(linked(projection, "stat_type")).get("name")),
            line=line,
            odds_type=odds_type,
            higher=None if wagers and "over" not in wagers else 1.0,
            lower=None if odds_type in ("goblin", "demon") or (wagers and "under" not in wagers) else 1.0,
            start_time=start.astimezone(timezone.utc) if start else None,
            line_id=str(projection.get("id", "")),
            updated_at=a.get("updated_at") or "",
        ))
    return props


def check(body: dict, props: list[Prop]) -> None:
    """Raise when the board has lines but none could be read: the response format changed."""
    included = {(r.get("type"), str(r.get("id"))): r for r in body.get("included") or []}
    single = 0
    for projection in body.get("data") or []:
        if (_attrs(projection).get("status") or "pre_game") != "pre_game":
            continue
        ref = ((projection.get("relationships") or {}).get("new_player") or {}).get("data") or {}
        if not _attrs(included.get(("new_player", str(ref.get("id"))), {})).get("combo"):
            single += 1
    if single and not props:
        raise BlockedError(f"{single} lines on the board but none could be read - did the response format change?")


def scrape(sports: list[str] | None = None, file: str | None = None, relay: str | None = None,
           info: dict | None = None) -> list[Prop]:
    """The board of each sport (default CS2), or of a projections JSON saved from a browser.

    ``info``, if given, gets ``source``: where the lines came from.
    """
    info = {} if info is None else info
    if file:
        body = parse_json(Path(file).read_bytes(), file)
        if not isinstance(body.get("data") if isinstance(body, dict) else None, list):
            raise BlockedError(f"{file}: not a PrizePicks projections response")
        info["source"] = file
        props = parse(body)
        check(body, props)
        return props

    props, used = [], []
    for sport in [normalize_sport(s) for s in sports or ["CS2"]]:
        league_id = LEAGUE_IDS.get(sport)
        body = fetch(league_id, relay) if league_id else {"data": [], "included": []}
        if not body["data"] and time.monotonic() - _looked_up.get(sport, -LOOKUP_EVERY) >= LOOKUP_EVERY:
            _looked_up[sport] = time.monotonic()
            moved = find_league(sport)
            if moved and moved != league_id:
                log.warning("prizepicks: %s is league %s now (was %s) - update LEAGUE_IDS", sport, moved, league_id)
                LEAGUE_IDS[sport] = league_id = moved
                body = fetch(league_id, relay)
        rows = parse(body)
        check(body, rows)
        props += rows
        if body.get("source") and body["source"] not in used:
            used.append(body["source"])
    info["source"] = ", ".join(used)
    return props
