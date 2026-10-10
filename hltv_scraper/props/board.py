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


def _same(a: pd.DataFrame, b: pd.DataFrame) -> pd.Series:
    """Row by row: the same line and payouts (a payout that is not offered equals one not offered)."""
    a = a.apply(pd.to_numeric, errors="coerce").round(4)
    b = b.apply(pd.to_numeric, errors="coerce").round(4)
    return ((a == b) | (a.isna() & b.isna())).all(axis=1)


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
        same[common] = _same(current.loc[common], last.loc[common])
        rows = rows[~same.reindex(rows["line_id"]).to_numpy()]
        rows.to_csv(path, mode="a", header=False, index=False, columns=list(old.columns))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        rows.to_csv(path, index=False)
    return len(rows)


MATCH_WINDOW = pd.Timedelta(hours=3)  # books push a start back by minutes and re-post the line


def prop_keys(df: pd.DataFrame) -> pd.Series:
    """The prop each row belongs to, so a line that moved is followed across line_ids.

    A prop is a book, player, market and maps in one match: the same opponent and a start within
    3 hours of the prop's other lines (each line's start is its last seen one). Lines that replace
    one another are chained: Underdog's (one line per player stat; a moved line comes back under a
    new line_id, and payout-skewed "alt" lines are that same line) and PrizePicks' standard line.
    PrizePicks goblins, demons and promos can be up several at once and are followed by line_id,
    as is any prop with two lines up together (same ``seen_at``; rows without one count as one board).
    """
    def col(name, default=""):
        return df[name].fillna(default).astype(str) if name in df.columns else pd.Series(default, index=df.index)

    line_id = col("line_id")
    book = col("book")
    odds_type = col("odds_type", "standard").replace("", "standard")
    base = (book + "|" + col("player").map(player_key) + "|" + col("market") + "|" + col("maps")
            + "|" + col("opponent").map(player_key)).groupby(line_id).transform("last")
    start = pd.to_datetime(col("start_time").groupby(line_id).transform("last"), errors="coerce")
    lines = (pd.DataFrame({"base": base, "line_id": line_id, "start": start})
             .drop_duplicates("line_id", keep="last").sort_values(["base", "start"], kind="stable"))
    gap = lines.groupby("base")["start"].diff()
    match = (gap.isna() | (gap > MATCH_WINDOW)).groupby(lines["base"]).cumsum()
    key = base + "|" + line_id.map(dict(zip(lines["line_id"], match.astype(str))))
    key = key.where((book == "underdog") | (odds_type == "standard"), "id|" + line_id)
    together = pd.DataFrame({"key": key, "seen": col("seen_at"), "id": line_id}).groupby(["key", "seen"])["id"].nunique()
    split = together[together > 1].index.get_level_values("key")
    return key.where(~key.isin(split), "id|" + line_id)


SCOUT_COLUMNS = ["book", "start_time", "player", "team", "opponent", "market", "maps", "line", "odds_type",
                 "open_line", "prev_line", "move", "moves", "moved_at", "first_seen", "other_line",
                 "higher", "lower", "stat", "line_id"]


def player_key(name) -> str:
    return re.sub(r"[^a-z0-9]", "", plain(str(name or "")).lower())


def scout(latest: pd.DataFrame, history: pd.DataFrame) -> pd.DataFrame:
    """Every line on the board now, with its bumps and the other book's line.

    From ``history`` (``append_history`` rows, ``seen_at`` UTC), per prop (see :func:`prop_keys`):
    ``open_line`` (first line seen), ``prev_line`` / ``move`` / ``moved_at`` (the latest bump; empty
    if it never moved), ``moves`` (number of bumps) and ``first_seen`` (when it went up).
    ``other_line`` is the other book's main line (PrizePicks standard, Underdog's line) for the same
    player, market and maps in the same match (starts within 3 hours).
    """
    df = latest.copy().reset_index(drop=True)
    df["line_id"] = df["line_id"].astype(str)
    df["line"] = pd.to_numeric(df["line"], errors="coerce")
    now = df.assign(seen_at=None)
    if history is not None and len(history):
        h = history.copy()
        h["line_id"] = h["line_id"].astype(str)
        h["line"] = pd.to_numeric(h["line"], errors="coerce")
        keys = prop_keys(pd.concat([h, now], ignore_index=True))  # the board last: its starts count
        h["_key"], df["_key"] = keys.iloc[:len(h)].to_numpy(), keys.iloc[len(h):].to_numpy()
    else:
        h, df["_key"] = None, prop_keys(now).to_numpy()
    bumps = {}
    if h is not None:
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
    df["other_line"] = _other_lines(df)
    return (df.reindex(columns=SCOUT_COLUMNS)
            .sort_values(["start_time", "player", "market", "maps", "book", "odds_type", "line"], kind="stable")
            .reset_index(drop=True))


def _other_lines(df: pd.DataFrame) -> list:
    """For each line, the other book's main line for the same player, market, maps and match."""
    starts = pd.to_datetime(df["start_time"], errors="coerce")
    offers: dict[tuple, list[int]] = {}
    main = df["book"].eq("underdog") | df["odds_type"].eq("standard")
    for i in df.index[main]:
        offers.setdefault((df.at[i, "book"], player_key(df.at[i, "player"]), df.at[i, "market"],
                           str(df.at[i, "maps"])), []).append(i)
    books = sorted(set(df["book"]))
    out = []
    for i in df.index:
        best = None
        for other in books:
            if other == df.at[i, "book"]:
                continue
            for j in offers.get((other, player_key(df.at[i, "player"]), df.at[i, "market"], str(df.at[i, "maps"])), []):
                gap = abs(starts[j] - starts[i]) if pd.notna(starts[j]) and pd.notna(starts[i]) else pd.Timedelta(0)
                if gap > MATCH_WINDOW:
                    continue
                rank = (df.at[j, "odds_type"] != "standard", gap)
                if best is None or rank < best[0]:
                    best = (rank, df.at[j, "line"])
        out.append(best[1] if best else None)
    return out
