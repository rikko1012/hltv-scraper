"""Combine both books into one table and line up the same prop across them."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict
from datetime import timezone, tzinfo

import pandas as pd

from . import ESPORTS, MARKETS, Prop, normalize_sport, plain

log = logging.getLogger(__name__)

_STAT_WORDS = {
    "maps 1+2": "maps 1-2", "maps 1+2+3": "maps 1-3", "map 1+2": "maps 1-2", "map 1-2": "maps 1-2",
    "hs": "headshots", "pts": "points", "rebs": "rebounds", "asts": "assists",
    "rush yds": "rushing yards", "rush yards": "rushing yards", "rec yds": "receiving yards",
    "rec yards": "receiving yards", "pass yds": "passing yards", "pass yards": "passing yards",
    "sog": "shots on goal", "fantasy score": "fantasy points",
}


def stat_key(stat: str) -> str:
    """Book-independent stat name: "Kills on Maps 1+2" and "MAPS 1-2 Kills" -> "1-2 kills maps"."""
    text = plain(stat).lower()
    for short, full in _STAT_WORDS.items():
        text = re.sub(rf"(?<!\w){re.escape(short)}(?!\w)", full, text)
    words = re.findall(r"[a-z0-9]+(?:-[0-9]+)?", text)
    return " ".join(sorted(w for w in words if w not in {"on", "in", "the", "of", "o", "u"}))


def player_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", plain(name).lower())


def frame(props: list[Prop], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    df = pd.DataFrame([asdict(p) for p in props], columns=Prop.columns())
    times = pd.to_datetime(df["start_time"], utc=True)
    df["start_time"] = times.dt.tz_convert(tz).dt.strftime("%Y-%m-%d %H:%M").fillna("")
    return df.sort_values(["sport", "start_time", "player", "stat", "book"], kind="stable").reset_index(drop=True)


def select(props: list[Prop], sports: list[str] | None = None, esports: bool = False,
           standard_only: bool = False, markets: list[str] | None = None,
           maps: list[str] | None = None) -> list[Prop]:
    wanted = {normalize_sport(s) for s in sports or []}
    if esports:
        wanted |= ESPORTS
    wanted_markets = {m.strip().lower() for m in markets or []}
    return [p for p in props
            if (not wanted or p.sport in wanted) and (not standard_only or p.odds_type == "standard")
            and (not wanted_markets or p.market in wanted_markets)
            and (not maps or p.maps in maps)]


def _key(p: Prop) -> tuple:
    """Same prop on both books: player + market + map scope (falls back to the full stat name)."""
    stat = (p.market, p.maps) if p.market in MARKETS.values() else stat_key(p.stat)
    return p.sport, player_key(p.player), stat


def compare(props: list[Prop], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    """One row per (player, market, maps) offered on both books with a standard line."""
    by_book: dict[str, dict[tuple, Prop]] = {}
    for p in props:
        if p.odds_type != "standard":
            continue
        by_book.setdefault(p.book, {})[_key(p)] = p
    pp, ud = by_book.get("prizepicks", {}), by_book.get("underdog", {})
    rows = []
    for key in pp.keys() & ud.keys():
        a, b = pp[key], ud[key]
        start = a.start_time or b.start_time
        rows.append({
            "sport": a.sport,
            "start_time": start.astimezone(tz).strftime("%Y-%m-%d %H:%M") if start else "",
            "player": a.player or b.player,
            # team and opponent from one book: Underdog has full names, PrizePicks codes
            "team": b.team if b.team else a.team,
            "opponent": b.opponent if b.team else a.opponent,
            "market": a.market,
            "maps": a.maps,
            "prizepicks": a.line,
            "underdog": b.line,
            "diff": round(b.line - a.line, 2),
            "ud_higher": b.higher,
            "ud_lower": b.lower,
        })
    df = pd.DataFrame(rows, columns=["sport", "start_time", "player", "team", "opponent", "market",
                                     "maps", "prizepicks", "underdog", "diff", "ud_higher", "ud_lower"])
    df["_gap"] = df["diff"].abs()
    return (df.sort_values(["_gap", "sport", "player"], ascending=[False, True, True])
            .drop(columns="_gap").reset_index(drop=True))
