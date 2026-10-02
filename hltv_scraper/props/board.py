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


HISTORY_KEY = ["line_id", "line", "higher", "lower"]


def append_history(df: pd.DataFrame, path, seen_at: str) -> int:
    """Append lines that are new, or whose line/payouts moved, to the CSV at ``path``.

    Each row gets ``seen_at`` (when the scrape saw it). Returns the number of rows added.
    """
    from pathlib import Path

    path = Path(path)
    rows = df.assign(seen_at=seen_at)
    if path.exists() and path.stat().st_size:
        old = pd.read_csv(path, dtype={"line_id": str})
        last = old.drop_duplicates("line_id", keep="last").set_index("line_id")[HISTORY_KEY[1:]]
        current = rows.set_index("line_id")[HISTORY_KEY[1:]]
        common = current.index.intersection(last.index)
        same = pd.Series(False, index=current.index)
        same[common] = (current.loc[common].astype(str) == last.loc[common].astype(str)).all(axis=1)
        rows = rows[~same.reindex(rows["line_id"]).to_numpy()]
        rows.to_csv(path, mode="a", header=False, index=False, columns=list(old.columns))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows.to_csv(path, index=False)
    return len(rows)
