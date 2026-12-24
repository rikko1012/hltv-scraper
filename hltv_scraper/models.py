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
    start_ct: int | None = None    # team that started the map on the CT side
    picked_by: int | None = None   # team that picked the map in the veto (None: decider / unknown)
    feed_headshots: tuple[tuple[int, int, int, int], ...] = ()  # player, team, kills, HS


@dataclass(frozen=True)
class MapHeadshots:
    """One player's kills and headshot kills on one map (from the map-stats page)."""

    player_id: int
    k: int
    hs: int


@dataclass(frozen=True)
class VetoStep:
    """One step of the map veto on the match page ("3. Metizport picked Nuke")."""

    step: int
    team_id: int | None   # None: "was left over" (the decider)
    action: str           # removed | picked | leftover
    map: str


@dataclass(frozen=True)
class SimulatedVetoStep:
    """One step of an HLTV veto simulation ("3. GenOne picks Dust2  30%")."""

    step: int
    team: str | None      # None: "is left over" (the decider)
    action: str           # removed | picked | leftover (same words as VetoStep)
    map: str
    chance: int           # % of the simulations in which this step happens just as shown


@dataclass(frozen=True)
class SimulatedVeto:
    """One of the likeliest simulated vetoes on an upcoming match page (rank 1 = likeliest)."""

    rank: int
    steps: tuple[SimulatedVetoStep, ...]
    maps: tuple[str, ...]  # the maps it plays, in order
    chance: int | None     # % of simulations that play exactly these maps


@dataclass(frozen=True)
class MapChances:
    """HLTV's "Map chances" for an upcoming match: how likely each map is to be played at all
    (share of its 1000 simulated vetoes), plus its likeliest simulated vetoes."""

    match_id: int
    chances: tuple[tuple[str, int], ...]   # (map, %) as listed, likeliest first
    vetoes: tuple[SimulatedVeto, ...]


@dataclass(frozen=True)
class MapPlayerStat:
    """One player's line on a map-stats scoreboard, for one side (total, ct or t).

    From the map-stats page: opening kills / deaths, multi-kill rounds, clutches won, assists
    with flash assists, deaths with traded deaths, KAST, ADR, round swing and rating, plus the
    eco-adjusted kills / deaths / KAST / ADR HLTV shows next to them. Missing columns are None.
    """

    player_id: int
    team: str
    side: str
    k: int
    hs: int
    a: int | None = None
    fa: int | None = None
    d: int | None = None
    td: int | None = None
    ok: int | None = None
    od: int | None = None
    mk: int | None = None
    clutches: int | None = None
    kast: float | None = None
    adr: float | None = None
    swing: float | None = None
    rating: float | None = None
    ek: int | None = None
    ehs: int | None = None
    ed: int | None = None
    etd: int | None = None
    eok: int | None = None
    eod: int | None = None
    ekast: float | None = None
    eadr: float | None = None


@dataclass(frozen=True)
class MapRound:
    """One round of a map: who won it, on which side and how (map-stats round history)."""

    round: int
    half: int
    winner: str        # team name as shown
    winner_side: str   # ct | t
    win_type: str      # elimination | bomb | defuse | time


@dataclass(frozen=True)
class RoundEconomy:
    """One team's round start equipment on one round (map-stats economy page)."""

    round: int
    half: int
    team: str
    side: str          # ct | t
    equipment: int
    buy: str           # pistol | eco | half_buy | full_buy
    won: bool


@dataclass
class MapDetail:
    """Everything read from a map-stats overview page."""

    players: list[MapPlayerStat] = field(default_factory=list)
    rounds: list[MapRound] = field(default_factory=list)

    @property
    def headshots(self) -> list[MapHeadshots]:
        return [MapHeadshots(p.player_id, p.k, p.hs) for p in self.players if p.side == "total"]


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
    vetoes: list[VetoStep] = field(default_factory=list)  # the map veto, in order


@dataclass(frozen=True)
class FantasyPick:
    fantasy_id: int
    title: str
    team: str
    player_id: int
    player_name: str
    cost: int  # in thousands of fantasy dollars, e.g. $190,000 -> 190
