"""Filter prop lines and turn them into a table."""

from __future__ import annotations

import re
from dataclasses import asdict
from datetime import datetime, timezone, tzinfo

import pandas as pd

from . import ESPORTS, Prop, normalize_sport, plain

ORDER = ["sport", "start_time", "player", "stat", "book", "odds_type", "line"]


def frame(props: list[Prop], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    df = pd.DataFrame([asdict(p) for p in props], columns=Prop.columns())
    times = pd.to_datetime(df["start_time"], utc=True)
    df["start_time"] = times.dt.tz_convert(tz).dt.strftime("%Y-%m-%d %H:%M").fillna("")
    return df.sort_values(ORDER, kind="stable").reset_index(drop=True)


def carry_over(df: pd.DataFrame, path, books: list[str], tz: tzinfo = timezone.utc) -> pd.DataFrame:
    """Add the lines of ``books`` (unreadable this time) from the previous ``latest.csv``.

    A source outage then keeps its last board up instead of emptying it; lines whose match
    has started are dropped.
    """
    from pathlib import Path

    path = Path(path)
    if not books or not path.exists() or not path.stat().st_size:
        return df
    old = pd.read_csv(path, dtype=str, keep_default_na=False)
    if "book" not in old.columns:
        return df
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M")
    old = old[old["book"].isin(books) & ((old["start_time"] == "") | (old["start_time"] > now))]
    if old.empty:
        return df
    old = old.reindex(columns=df.columns)
    old = old.where(old != "")
    for col in ("line", "higher", "lower"):
        old[col] = pd.to_numeric(old[col], errors="coerce")
    both = pd.concat([df, old], ignore_index=True) if len(df) else old
    return both.sort_values(ORDER, kind="stable").reset_index(drop=True)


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


# One line of these kinds per prop at a time, so a new line_id for the same prop is the same
# line moved (Underdog issues a new id on every move); alternate-payout lines stay apart
CHAINED = {"standard", "goblin", "demon", "promo"}


def prop_keys(df: pd.DataFrame) -> pd.Series:
    """The prop each row belongs to: book, player, market, maps, start time and line kind.

    The start time is the line's last seen one (a rescheduled match keeps its line together).
    """
    def col(name, default=""):
        return df[name].fillna(default).astype(str) if name in df.columns else pd.Series(default, index=df.index)

    line_id = col("line_id")
    odds_type = col("odds_type", "standard").replace("", "standard")
    start = col("start_time").groupby(line_id).transform("last")
    key = (col("book") + "|" + col("player").map(player_key) + "|" + col("market") + "|" + col("maps")
           + "|" + start + "|" + odds_type)
    return key.where(odds_type.isin(CHAINED), "id|" + line_id)


SCOUT_COLUMNS = ["book", "start_time", "player", "team", "opponent", "market", "maps", "line", "odds_type",
                 "open_line", "prev_line", "move", "moves", "moved_at", "first_seen", "other_line",
                 "higher", "lower", "stat", "line_id"]


def player_key(name) -> str:
    return re.sub(r"[^a-z0-9]", "", plain(str(name or "")).lower())


def scout(latest: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    """Every line on the board now, with its bumps and the other book's line.

    From ``history`` (``append_history`` rows, ``seen_at`` UTC): ``open_line`` (first line seen),
    ``prev_line`` / ``move`` / ``moved_at`` (the latest bump; empty if it never moved), ``moves``
    (number of bumps) and ``first_seen`` (when it went up). ``other_line`` is the other book's
    standard line for the same player, market and maps.
    """
    df = latest.copy()
    df["line_id"] = df["line_id"].astype(str)
    df["line"] = pd.to_numeric(df["line"], errors="coerce")
    # a prop with several lines up at once (e.g. two goblins) is followed line by line instead
    df["_key"] = prop_keys(df)
    shared = df["_key"].duplicated(keep=False)
    df.loc[shared, "_key"] = "id|" + df.loc[shared, "line_id"]
    bumps = {}
    if history is not None and len(history):
        h = history.copy()
        h["line_id"] = h["line_id"].astype(str)
        h["line"] = pd.to_numeric(h["line"], errors="coerce")
        # a rescheduled match: history may still hold the old start of a line that did not move
        h["start_time"] = h["line_id"].map(dict(zip(df["line_id"], df["start_time"]))).fillna(h["start_time"])
        h["_key"] = prop_keys(h)
        by_id = h["line_id"].isin(df.loc[shared, "line_id"])
        h.loc[by_id, "_key"] = "id|" + h.loc[by_id, "line_id"]
        h = h[h["_key"].isin(df["_key"])]
        for key, rows in h.sort_values("seen_at", kind="stable").groupby("_key", sort=False):
            values = rows["line"].tolist()
            changes = [i for i in range(1, len(values)) if values[i] != values[i - 1]]
            last = changes[-1] if changes else None
            bumps[key] = {
                "open_line": values[0],
                "prev_line": values[last - 1] if last else None,
                "moves": len(changes),
                "moved_at": rows["seen_at"].iloc[last] if last else "",
                "first_seen": rows["seen_at"].iloc[0],
            }
    seen = [bumps.get(k, {}) for k in df["_key"]]
    df["open_line"] = [b.get("open_line", line) for b, line in zip(seen, df["line"])]
    df["prev_line"] = pd.to_numeric(pd.Series([b.get("prev_line") for b in seen], index=df.index, dtype=object))
    df["moves"] = [b.get("moves", 0) for b in seen]
    df["moved_at"] = [b.get("moved_at", "") for b in seen]
    df["first_seen"] = [b.get("first_seen", "") for b in seen]
    df["move"] = (df["line"] - df["prev_line"]).round(2)

    standard = df[df["odds_type"] == "standard"]
    lines = {(b, player_key(p), m, str(s)): v for b, p, m, s, v in
             zip(standard["book"], standard["player"], standard["market"], standard["maps"], standard["line"])}
    books = set(df["book"])
    df["other_line"] = [next((lines.get((o, player_key(p), m, str(s))) for o in sorted(books - {b})
                              if (o, player_key(p), m, str(s)) in lines), None)
                        for b, p, m, s in zip(df["book"], df["player"], df["market"], df["maps"])]
    return (df.reindex(columns=SCOUT_COLUMNS)
            .sort_values(["start_time", "player", "market", "maps", "book", "odds_type", "line"], kind="stable")
            .reset_index(drop=True))
