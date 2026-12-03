"""Plain data containers produced by the DLTV parser (dota/dltv.py) and stored by dota/store.py.

Kept apart from hltv_scraper.models on purpose: the Dota side never changes anything the
HLTV scraper uses. Every time is a timezone-aware UTC datetime (DLTV writes UTC without a zone).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

BASE_URL = "https://dltv.org"


@dataclass(frozen=True)
class ListedMatch:
    """One row of dltv.org/matches (live + upcoming) or dltv.org/results (finished)."""

    series_id: int
    url: str
    slug: str
    team1: str                       # "TBD" when not decided yet
    team2: str
    event: str
    event_slug: str
    status: str                      # "upcoming" | "live" | "finished"
    format: str = ""                 # "bo1" | "bo3" | "bo5" ("" when the page does not say)
    stage: str = ""                  # "Group Stage", "Grand Final", ...
    time: datetime | None = None     # upcoming: scheduled start; finished: series END; live: None
    score1: int | None = None        # maps won (finished and live rows)
    score2: int | None = None
    team1_logo: str | None = None
    team2_logo: str | None = None
    live_map: int | None = None      # live rows: the map being played

    @property
    def tbd(self) -> bool:
        return "TBD" in (self.team1.upper(), self.team2.upper())


@dataclass(frozen=True)
class Team:
    team_id: int | None
    name: str
    slug: str | None = None
    tag: str | None = None
    country: str | None = None       # country code or region title when DLTV gives one
    logo: str | None = None


@dataclass(frozen=True)
class Player:
    player_id: int | None
    nickname: str
    slug: str | None = None
    team_id: int | None = None
    role: int | None = None          # position 1-5
    steam_id: int | None = None
    full_name: str | None = None
    country: str | None = None
    stand_in: bool = False


@dataclass(frozen=True)
class EventRef:
    event_id: int | None
    name: str
    slug: str | None = None
    tier: int | None = None          # DLTV tier code: 1=S, 3=A, 5=B, 7=C (even = qualifier)
    stage: str | None = None         # "Group Stage (Round-Robin)"
    group: str | None = None         # "Group B"
    league_id: int | None = None     # Valve league id (event.steam_ids[0])
    # Every Valve league id DLTV lists (event.steam_ids). The games are not always played in the
    # first one: EPL Season 41 lists (18866, 20276) and its games are in league 20276.
    league_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class GamePlayer:
    """One player's line on one game (map) of a series."""

    player_id: int | None
    nickname: str
    slug: str | None
    team_id: int | None
    hero: str
    hero_id: int | None = None       # DLTV hero id
    role: int | None = None
    level: int | None = None
    kills: int | None = None
    deaths: int | None = None
    assists: int | None = None
    net_worth: int | None = None
    last_hits: int | None = None
    denies: int | None = None
    gpm: int | None = None
    xpm: int | None = None
    damage: int | None = None
    heal: int | None = None
    kill_participation: float | None = None  # percent, e.g. 62.5
    items: tuple[str, ...] = ()
    backpack: tuple[str, ...] = ()
    neutral_item: str | None = None
    scepter: bool = False
    shard: bool = False


@dataclass(frozen=True)
class DraftAction:
    order: int                       # 1..24 across the whole draft
    team_id: int | None
    side: str                        # "radiant" | "dire"
    action: str                      # "pick" | "ban"
    hero: str | None                 # None when the name cannot be resolved
    hero_id: int | None = None       # DLTV hero id


@dataclass(frozen=True)
class Game:
    """One finished game (map) of a series. Aborted/remade games are left out."""

    number: int                      # 1..n in play order
    map_id: int                      # DLTV map id
    steam_match_id: int | None       # Valve match id (OpenDota / Dotabuff)
    radiant_team_id: int | None
    dire_team_id: int | None
    winner_team_id: int | None
    radiant_kills: int | None
    dire_kills: int | None
    duration_seconds: int | None
    started_at: datetime | None = None
    first_blood_team_id: int | None = None
    mvp_player_id: int | None = None
    players: tuple[GamePlayer, ...] = ()
    draft: tuple[DraftAction, ...] = ()
    # Early game from DLTV's per-game charts (see COLLECTOR.md, "Early game at 10:00"): radiant net
    # worth minus dire net worth (positive = radiant ahead) at the last chart point at or before
    # 10:00 of the game clock, and each side's kills up to that same point (9:00-10:00; DLTV's kill
    # points also lag ~10-25 s, so 0-2 fewer per side than at 10:00 exactly). None when the chart
    # has no point between 9:00 and 10:00.
    radiant_gold_lead_10: int | None = None
    radiant_kills_10: int | None = None
    dire_kills_10: int | None = None


@dataclass(frozen=True)
class Odds:
    platform_id: int
    market_code: int
    market: str | None               # "Match Winner", "Map 1 Winner", ... (None when DLTV has no title)
    odds1: float | None
    odds2: float | None
    draw: float | None = None


@dataclass(frozen=True)
class Series:
    """A dltv.org/matches/<id> page."""

    series_id: int
    url: str
    slug: str
    status: str                      # "upcoming" | "live" | "finished"
    best_of: int | None
    team1: Team
    team2: Team
    score1: int | None
    score2: int | None
    event: EventRef
    started_at: datetime | None
    ended_at: datetime | None
    players: tuple[Player, ...] = ()  # series lineups
    games: tuple[Game, ...] = ()
    odds: tuple[Odds, ...] = ()

    @property
    def finished(self) -> bool:
        return self.status == "finished"


@dataclass(frozen=True)
class EventPage:
    event_id: int | None
    name: str
    slug: str
    tier: int | None = None
    start_date: date | None = None
    end_date: date | None = None
    prize_pool_usd: int | None = None
    location: str | None = None
    teams: tuple[Team, ...] = ()
    series_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class TeamPage:
    team: Team
    roster: tuple[Player, ...] = ()
    recent_series_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class RankedTeam:
    rank: int
    name: str
    slug: str | None
    points: int | None
    team_id: int | None = None
    country: str | None = None


@dataclass
class Heroes:
    """DLTV hero ids and Valve hero ids to names (from any page's embedded hero table)."""

    by_dltv_id: dict[int, str] = field(default_factory=dict)
    by_steam_id: dict[int, str] = field(default_factory=dict)


@dataclass(frozen=True)
class PlayerMatch:
    """One row of a player's match history (dltv.org/players/<slug>/matches): a series he played.

    ``started_at`` is the series START (UTC). The page lists the player's team first, so
    team1/team2 are not the series page's order; the series page decides everything else."""

    series_id: int
    url: str
    started_at: datetime | None
    team1: str = ""
    team2: str = ""
    event: str = ""


@dataclass(frozen=True)
class PlayerMatchesPage:
    """One page of a player's match history, newest first (about 30 rows)."""

    slug: str
    page: int
    rows: tuple[PlayerMatch, ...]
    next_page: int | None = None     # None on the last page
    last_page: int | None = None     # highest page number the pagination shows

    @property
    def has_next(self) -> bool:
        return self.next_page is not None
