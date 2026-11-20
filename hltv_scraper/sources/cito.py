"""Failsafe data source: the Cito CS2 API (https://cs2-api.org, api.citoapi.com).

Used only when HLTV cannot be scraped (every browser backend blocked). Needs
your own API key in ``CITO_API_KEY``; the free plan allows 500 requests a month
and 10 a minute, so the client keeps a reserve and paces itself.

Cito ids embed HLTV's own ids (``cs2-match-2398326`` is HLTV match 2398326,
``cs2-team-13857`` is HLTV team 13857), so fallback data lands in the same rows
HLTV data would. Compared with HLTV the data is less complete - no eco-adjusted
stats or round swing, per-map stats only - so matches stored from Cito are
tagged ``source = 'cito'`` and re-scraped from HLTV once it is reachable again.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime

from ..models import Match, MapScore, PlayerStat, RankedTeam, Result, Team, UpcomingMatch
from ..parsers.common import canonical_map_name

log = logging.getLogger(__name__)

BASE_URL = "https://api.citoapi.com/api/v1"
MAX_ID = 2**31 - 1  # ids are stored in PostgreSQL INT columns; HLTV's own ids are far below this


class CitoError(RuntimeError):
    pass


class QuotaExhausted(CitoError):
    pass


def hltv_id(cito_id: str | None) -> int | None:
    """'cs2-match-2398326' -> 2398326"""
    m = re.search(r"-(\d+)$", cito_id or "")
    return int(m.group(1)) if m else None


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


class CitoClient:
    def __init__(self, api_key: str | None = None, reserve: int = 25, base_url: str = BASE_URL,
                 timeout: float = 30, opener=None):
        self.api_key = api_key if api_key is not None else os.environ.get("CITO_API_KEY", "")
        self.reserve = reserve  # monthly requests always left untouched
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.monthly_remaining: int | None = None
        self.minute_remaining: int | None = None
        self.requests_made = 0
        self._open = opener or urllib.request.urlopen

    @classmethod
    def from_env(cls, reserve: int = 25) -> CitoClient | None:
        """A client when ``CITO_API_KEY`` is set, else None (fallback disabled)."""
        key = os.environ.get("CITO_API_KEY", "").strip()
        return cls(key, reserve=reserve) if key else None

    @property
    def has_budget(self) -> bool:
        return self.monthly_remaining is None or self.monthly_remaining > self.reserve

    def get(self, path: str, **query) -> object:
        if not self.has_budget:
            raise QuotaExhausted(f"only {self.monthly_remaining} Cito requests left this month (reserve {self.reserve})")
        if self.minute_remaining == 0:
            time.sleep(61)  # free plan: 10 requests a minute
        params = {k: v for k, v in query.items() if v is not None}
        url = self.base_url + path + ("?" + urllib.parse.urlencode(params) if params else "")
        request = urllib.request.Request(url, headers={"x-api-key": self.api_key, "accept": "application/json"})
        try:
            with self._open(request, timeout=self.timeout) as response:
                headers, body = response.headers, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            self._track(e.headers)
            try:
                message = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
            except Exception:
                message = ""
            raise CitoError(f"{path}: HTTP {e.code} {message}".strip()) from None
        except (urllib.error.URLError, OSError, ValueError) as e:  # network down, bad JSON
            raise CitoError(f"{path}: {e}") from None
        self._track(headers)
        self.requests_made += 1
        if isinstance(body, dict) and body.get("success") is False:
            raise CitoError(f"{path}: {body.get('error', {}).get('message', 'request failed')}")
        return body.get("data") if isinstance(body, dict) else body

    def _track(self, headers) -> None:
        if headers is None:
            return
        for attr, name in (("monthly_remaining", "X-RateLimit-Monthly-Remaining"),
                           ("minute_remaining", "X-RateLimit-Remaining-Minute")):
            value = headers.get(name)
            if value is not None and str(value).isdigit():
                setattr(self, attr, int(value))

    # -- endpoints mapped onto the scraper's models ---------------------------

    def upcoming(self, limit: int = 100) -> list[UpcomingMatch]:
        try:
            live = self.get("/cs2/live") or []
        except CitoError as e:  # free plan: live data is delayed and sometimes not ready (HTTP 503)
            log.info("Cito live matches unavailable (%s); schedule only", e)
            live = []
        upcoming = self.get("/cs2/matches/upcoming", limit=limit) or []
        return [m for m in (to_upcoming(x) for x in [*live, *upcoming]) if m is not None]

    def results(self, limit: int = 100) -> list[Result]:
        return [r for r in (to_result(x) for x in self.get("/cs2/matches/recent", limit=limit) or []) if r]

    def rankings(self, limit: int = 100) -> list[RankedTeam]:
        return [t for t in (to_ranked_team(x) for x in self.get("/cs2/rankings/vrs", limit=limit) or []) if t]

    def match(self, match_id: int) -> Match:
        detail = self.get(f"/cs2/matches/cs2-match-{match_id}")
        stats = self.get(f"/cs2/matches/cs2-match-{match_id}/player-stats") or []
        return to_match(detail, stats)


# -- response mapping (pure functions, tested against saved responses) -------

def to_upcoming(x: dict) -> UpcomingMatch | None:
    match_id = hltv_id(x.get("id") or x.get("matchId"))
    if match_id is None:
        return None
    team1, team2 = x.get("team1Name") or "TBD", x.get("team2Name") or "TBD"
    return UpcomingMatch(
        match_id=match_id,
        time=_time(x.get("startsAt")),
        team1=team1,
        team2=team2,
        event=x.get("eventName") or "",
        format=f"bo{x['bestOf']}" if x.get("bestOf") else "",
        stars=0,
        live=x.get("status") == "live",
        url=f"https://www.hltv.org/matches/{match_id}/{_slug(team1)}-vs-{_slug(team2)}",
    )


def to_result(x: dict) -> Result | None:
    match_id = hltv_id(x.get("id"))
    if match_id is None or x.get("status") != "completed" or x.get("team1Score") is None:
        return None
    team1, team2 = x.get("team1Name") or "", x.get("team2Name") or ""
    forfeit = any(m.get("isForfeit") for m in x.get("maps") or [])
    return Result(
        match_id=match_id,
        team1=team1,
        score1=x["team1Score"],
        team2=team2,
        score2=x["team2Score"],
        event=x.get("eventName") or "",
        url=f"https://www.hltv.org/matches/{match_id}/{_slug(team1)}-vs-{_slug(team2)}",
        format="def" if forfeit else f"bo{x.get('bestOf') or ''}",
    )


def to_ranked_team(x: dict) -> RankedTeam | None:
    team = x.get("team") or {}
    name = x.get("teamName") or team.get("name")
    if not name or x.get("rank") is None:
        return None
    return RankedTeam(rank=x["rank"], team_id=hltv_id(x.get("teamId") or team.get("id")), name=name,
                      points=x.get("points") or 0)


def to_match(detail: dict, stats: list[dict]) -> Match:
    match_id = hltv_id(detail["id"])
    t1, t2 = hltv_id(detail.get("team1Id")), hltv_id(detail.get("team2Id"))
    if t1 is None or t2 is None:
        raise CitoError(f"match {match_id}: team ids missing")
    if max(t1, t2) > MAX_ID:
        raise CitoError(f"match {match_id}: team ids are not HLTV ids")
    starts = _time(detail.get("startsAt"))
    match = Match(
        match_id=match_id,
        date=starts.date() if starts else datetime.now().date(),
        event=detail.get("eventName") or "",
        team1=Team(t1, detail.get("team1Name") or ""),
        team2=Team(t2, detail.get("team2Name") or ""),
    )
    if detail.get("team1Score") is not None:
        match.scores += [MapScore(t1, "All", "total", detail["team1Score"]),
                         MapScore(t2, "All", "total", detail.get("team2Score") or 0)]

    maps: dict[str, tuple[str, int]] = {}  # cito map id -> (name, rounds)
    match.forfeited_maps = sum(1 for m in detail.get("maps") or [] if m.get("isForfeit"))
    for m in detail.get("maps") or []:
        if m.get("team1Score") is None or m.get("isForfeit") or m.get("resultType") not in (None, "played"):
            continue
        name = canonical_map_name(m.get("mapNameCanonical") or m.get("mapName") or "")
        maps[m["id"]] = (name, m["team1Score"] + m["team2Score"])
        # Cito gives halves but not which side a team started on, so only totals are stored.
        match.scores += [MapScore(t1, name, "total", m["team1Score"]), MapScore(t2, name, "total", m["team2Score"])]

    per_player = defaultdict(list)  # (player, team) -> [(rounds, stat row)]
    for s in stats:
        if s.get("mapId") not in maps:
            continue
        name, rounds = maps[s["mapId"]]
        player, team = hltv_id(s.get("playerId")), hltv_id(s.get("teamId"))
        if player is None or team is None:
            continue
        if player > MAX_ID or team > MAX_ID:
            # 2026-11-20, match 2400546: a player id that is not an HLTV id (too big for the
            # database's integer columns) crashed the save and with it the whole scan
            raise CitoError(f"match {match_id}: player {s.get('playerId')} / team {s.get('teamId')} is not an HLTV id")
        match.players.setdefault(player, (s.get("player") or {}).get("nickname") or s.get("playerName") or "")
        match.player_stats.append(_stat(player, team, name, "total", s, ""))
        if s.get("sideDataAvailable"):
            match.player_stats.append(_stat(player, team, name, "ct", s, "ct"))
            match.player_stats.append(_stat(player, team, name, "t", s, "t"))
        per_player[(player, team)].append((rounds, s))

    # Series totals are not provided: kills/deaths summed, rates weighted by rounds.
    for (player, team), rows in per_player.items():
        def weighted(key, scale=1.0):
            values = [(r, s.get(key)) for r, s in rows if s.get(key) is not None]
            return round(sum(r * v for r, v in values) / sum(r for r, _ in values) * scale, 2) if values else None
        match.player_stats.append(PlayerStat(
            player_id=player, team_id=team, map="All", side="total",
            k=sum(s.get("kills") or 0 for _, s in rows), d=sum(s.get("deaths") or 0 for _, s in rows),
            adr=weighted("adr"), kast=weighted("kast", 100), rating=weighted("rating"),
        ))
    return match


def _stat(player: int, team: int, map_name: str, side: str, s: dict, prefix: str) -> PlayerStat:
    def get(key):
        return s.get(prefix + key[0].upper() + key[1:]) if prefix else s.get(key)
    kast = get("kast")
    return PlayerStat(
        player_id=player, team_id=team, map=map_name, side=side,
        k=get("kills"), d=get("deaths"), adr=get("adr"),
        kast=round(kast * 100, 1) if kast is not None else None,  # Cito uses 0-1
        rating=get("rating"),
    )


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "tbd"
