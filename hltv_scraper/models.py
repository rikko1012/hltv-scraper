"""Plain data containers produced by the parsers and consumed by the database layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


@dataclass(frozen=True)
class RankedTeam:
    rank: int
    team_id: int | None  # None when the ranking entry carries no team link
    name: str
    points: int


@dataclass(frozen=True)
class Result:
    """One row of hltv.org/results."""

    match_id: int
    team1: str
    score1: int
    team2: str
    score2: int
    event: str
    url: str
    format: str = ""  # "bo3", "bo5", a map short name for bo1, or "def" for forfeits

    @property
    def is_forfeit(self) -> bool:
        return self.format.lower() == "def" or self.score1 + self.score2 == 1


@dataclass(frozen=True)
class UpcomingMatch:
    """One entry of hltv.org/matches."""

    match_id: int
    time: datetime | None  # UTC; None for live matches without a start time
    team1: str
    team2: str
    event: str
    format: str  # "bo1", "bo3", ...
    stars: int
    live: bool
    url: str
    title: str = ""  # description shown instead of teams, e.g. "Grand final"


@dataclass(frozen=True)
class Team:
    team_id: int
    name: str
    country: str | None = None       # ISO code of the team's flag on HLTV (e.g. "RU"), None when not shown
    country_name: str | None = None  # the flag's name ("Russia", or a region like "Europe")


@dataclass(frozen=True)
class Event:
    """One event on hltv.org/events: LAN (True), online (False) or unknown (None)."""

    event_id: int
    name: str
    lan: bool | None
    location: str = ""


@dataclass(frozen=True)
class MapScore:
    """Rounds won by one team on one map and side ("total", "ct" or "t").

    The series result is stored with map "All": score is the number of maps won
    (or rounds, for a best-of-one).
    """

    team_id: int
    map: str
    side: str
    score: int


@dataclass(frozen=True)
class PlayerStat:
    player_id: int
    team_id: int
    map: str
    side: str
    k: int | None = None
    d: int | None = None
    ek: int | None = None
    ed: int | None = None
    round_swing: float | None = None
    adr: float | None = None
    eadr: float | None = None
    kast: float | None = None
    ekast: float | None = None
    rating: float | None = None


@dataclass(frozen=True)
class MapPlayed:
    """A played map in veto order (number 1 = Map 1) and its map-stats page."""

    map: str
    number: int
    mapstats_id: int | None = None
    mapstats_url: str | None = None


@dataclass(frozen=True)
class MapHeadshots:
    """One player's kills and headshot kills on one map (from the map-stats page)."""

    player_id: int
    k: int
    hs: int


@dataclass
class Match:
    match_id: int
    date: date
    event: str
    team1: Team
    team2: Team
    scores: list[MapScore] = field(default_factory=list)
    player_stats: list[PlayerStat] = field(default_factory=list)
    players: dict[int, str] = field(default_factory=dict)
    maps: list[MapPlayed] = field(default_factory=list)  # played maps in veto order
    forfeited_maps: int = 0  # maps awarded by forfeit ("Default" on HLTV): count in the series score only
    lan: bool | None = None  # "Best of 3 (LAN)" / "(Online)" on the match page; None when not shown


@dataclass(frozen=True)
class FantasyPick:
    fantasy_id: int
    title: str
    team: str
    player_id: int
    player_name: str
    cost: int  # in thousands of fantasy dollars, e.g. $190,000 -> 190
