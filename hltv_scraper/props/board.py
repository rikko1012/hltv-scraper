"""Combine both books into one table and line up the same prop across them."""

from __future__ import annotations

import logging
import re
from dataclasses import asdict
from datetime import timezone, tzinfo

import pandas as pd

from . import ESPORTS, Prop, normalize_sport, plain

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
           standard_only: bool = False) -> list[Prop]:
    wanted = {normalize_sport(s) for s in sports or []}
    if esports:
        wanted |= ESPORTS
    return [p for p in props
            if (not wanted or p.sport in wanted) and (not standard_only or p.odds_type == "standard")]


def compare(props: list[Prop], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    """One row per (sport, player, stat) offered on both books with a standard line."""
    by_book: dict[str, dict[tuple, Prop]] = {}
    for p in props:
        if p.odds_type != "standard":
            continue
        by_book.setdefault(p.book, {})[(p.sport, player_key(p.player), stat_key(p.stat))] = p
    pp, ud = by_book.get("prizepicks", {}), by_book.get("underdog", {})
    rows = []
    for key in pp.keys() & ud.keys():
        a, b = pp[key], ud[key]
        start = a.start_time or b.start_time
        rows.append({
            "sport": a.sport,
            "start_time": start.astimezone(tz).strftime("%Y-%m-%d %H:%M") if start else "",
            "player": a.player or b.player,
            "team": a.team or b.team,
            "opponent": b.opponent or a.opponent,
            "stat": a.stat,
            "prizepicks": a.line,
            "underdog": b.line,
            "diff": round(b.line - a.line, 2),
            "ud_higher": b.higher,
            "ud_lower": b.lower,
        })
    df = pd.DataFrame(rows, columns=["sport", "start_time", "player", "team", "opponent", "stat",
                                     "prizepicks", "underdog", "diff", "ud_higher", "ud_lower"])
    df["_gap"] = df["diff"].abs()
    return (df.sort_values(["_gap", "sport", "player"], ascending=[False, True, True])
            .drop(columns="_gap").reset_index(drop=True))
