"""Filter prop lines and turn them into a table."""

from __future__ import annotations

from dataclasses import asdict
from datetime import timezone, tzinfo

import pandas as pd

from . import ESPORTS, Prop, normalize_sport


def frame(props: list[Prop], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    df = pd.DataFrame([asdict(p) for p in props], columns=Prop.columns())
    times = pd.to_datetime(df["start_time"], utc=True)
    df["start_time"] = times.dt.tz_convert(tz).dt.strftime("%Y-%m-%d %H:%M").fillna("")
    return df.sort_values(["sport", "start_time", "player", "stat"], kind="stable").reset_index(drop=True)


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
