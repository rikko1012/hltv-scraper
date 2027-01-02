"""Settle PrizePicks and Underdog CS2 lines (kills / headshots on Map 1, Map 2, Maps 1-2, Maps 1-3)
against the scraped HLTV stats.

Input is the ``history.csv`` written by ``props --history``; for each prop the last line seen
before the match started (the closing line) is graded. A prop is a player's market and maps on
one book (Underdog gives a moved line a new ``line_id``; the lines it replaced are not graded).
Stats come from the database: ``match_maps`` gives the veto order (Map 1, Map 2),
``map_headshots`` the kills and headshot kills per player and map (map-stats pages), with
``player_stats`` kills as a fallback.

Every line gets a ``status``:

* ``graded``   - ``result`` is higher, lower or push; ``actual`` is the player's total
* ``void``     - the match has fewer maps than the line covers, or the player sat a map out
* ``pending``  - the match has not been played or its stats are not scraped yet
* ``no_match`` - no HLTV match for this player within a day of the start time, 2+ days later
                 (most often: neither team is in the tracked top 200)
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher
from datetime import date, datetime, timedelta, timezone, tzinfo
from functools import lru_cache

import numpy as np
import pandas as pd

from . import plain
from .board import prop_keys
from .confirmed import (
    KZG_MATCH, KZG_OFFER, KZG_PLAYERS, METANOIA_MATCH, METANOIA_OFFERS, METANOIA_START,
    REVIEWED_ABSENCES, REVIEWED_DATES, REVIEWED_HS_OFFERS, REVIEWED_KICKOFFS,
    REVIEWED_LABELS, REVIEWED_PLAYER_IDS, REVIEWED_SERIES, REVIEWED_SUBS, WALKOVERS,
    WW_LISTING, WW_ROSTERS, WW_START,
)

COLUMNS = ["line_id", "book", "start_time", "player", "team", "opponent", "market", "maps", "line", "odds_type",
           "seen_at",
           "status", "result", "actual", "map_values", "matchid", "hltv_date", "note"]
NO_MATCH_AFTER = timedelta(days=2)
_TEAM_WORDS = {"team", "gaming", "esports", "esport", "club", "gg", "the"}

# Dated team renames on HLTV (same five players, a new team id). Never a global alias: a line naming the old team
# settles on the new team's match only from ``valid_from`` (an exact UTC time) on, when the old team has no match of
# its own within a day of the start, the new team has exactly one match against the player's team there, and the new
# team's lineup in that match holds at least RENAME_MIN_PLAYERS of ``players`` (HLTV ids). Same rule as CS2 Scout's
# grader (team_aliases.json "renames", matchid match-rules-4).
RENAME_MIN_PLAYERS = 4
TEAM_RENAMES = (
    # LP 13304 -> BARCA 14107. The team's own X account @LyPcs2 (now named "BARCA esports") announced "A LyP agora e
    # BARCA Esports" on 2026-10-20 18:00 UTC (Liquipedia LargadosyPelados: disbanded 2026-10-20, signed by BARCA
    # esports). LP's last HLTV match 2399205 (2026-10-14); BARCA's first 2399805 vs paiN and 2399808 vs Galorys
    # (2026-10-21) with the identical HLTV player ids below (PrizePicks "LP vs paiN" 2026-10-21 14:00 UTC = 2399805).
    {"from_team_id": 13304, "from_name": "LP", "to_team_id": 14107, "to_name": "BARCA",
     "valid_from": datetime(2026, 10, 20, 18, 0, tzinfo=timezone.utc),
     "players": frozenset({14010, 16314, 20521, 21284, 23550})},   # zmb, pancc, Alisson, happ, divine
)


def name_key(name) -> str:
    return _name_key(str(name or ""))


@lru_cache(maxsize=None)
def _name_key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", plain(name).lower())


_LEET = str.maketrans("0134578", "oieastb")


def _similar(a: str, b: str, cutoff: float) -> bool:
    """SequenceMatcher(a, b).ratio() >= cutoff, skipping the full comparison when a cheap upper bound is below it."""
    m = SequenceMatcher(None, a, b)
    return m.real_quick_ratio() >= cutoff and m.quick_ratio() >= cutoff and m.ratio() >= cutoff


def name_fit(underdog, hltv) -> bool:
    """Same player under another spelling: "dev1ce" / "device", case, accents, a dropped letter."""
    return _name_fit(str(underdog or ""), str(hltv or ""))


@lru_cache(maxsize=None)  # the same few thousand names are compared again for every line
def _name_fit(underdog: str, hltv: str) -> bool:
    a, b = name_key(underdog), name_key(hltv)
    if not a or not b:
        return False
    if a == b or a.translate(_LEET) == b.translate(_LEET):
        return True
    return min(len(a), len(b)) >= 4 and _similar(a.translate(_LEET), b.translate(_LEET), 0.85)


def team_key(name) -> str:
    return _team_key(str(name or ""))


def fixture_pair(a, b):
    """Only for reconciling an exact scheduled kickoff, never a fuzzy player match."""
    # 2401262: Underdog spells out WXM. Both teams and all ten players confirmed.
    labels = {"weptxyloidmelancholy": "wxm"}
    keys = (team_key(a), team_key(b))
    return tuple(sorted(labels.get(k, k) for k in keys))


@lru_cache(maxsize=None)
def _team_key(name: str) -> str:
    words = re.findall(r"[a-z0-9]+", plain(name).lower())
    return "".join(w for w in words if w not in _TEAM_WORDS) or "".join(words)


def same_team(a, b) -> bool:
    a, b = team_key(a), team_key(b)
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 3 and (a in b or b in a)))


def _is_subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(c in it for c in short)


def opponent_fit(underdog: str | None, hltv: str | None) -> int:
    """How well an HLTV team name fits the line's opponent: 3 same team, 2 close spelling
    ("1w Team" / "1win", "ex-Keyd Stars" / "Keyd Stars"), 1 abbreviation ("Esport Academy
    Copenhagen" / "EAC", "Rebels Gaming" / "RBLS", "Natus Vincere Junior" / "NAVI Junior"), 0 none."""
    return _opponent_fit(str(underdog or ""), str(hltv or ""))


@lru_cache(maxsize=None)  # the same few hundred team names are compared again for every line
def _opponent_fit(underdog: str, hltv: str) -> int:
    a, b = team_key(underdog), team_key(hltv)
    if not a or not b:
        return 0
    if same_team(underdog, hltv):
        return 3
    a2, b2 = (re.sub(r"^ex", "", x) for x in (a, b))
    if a2 and b2 and (a2 == b2 or (min(len(a2), len(b2)) >= 4 and (a2 in b2 or b2 in a2))):
        return 2
    if (min(len(a), len(b)) >= 2 and (a.startswith(b) or b.startswith(a))) or _similar(a, b, 0.75):
        return 2
    for x, y in ((underdog, hltv), (hltv, underdog)):
        short = team_key(y)
        words = re.findall(r"[a-z0-9]+", plain(str(x or "")).lower())
        if len(short) >= 2 and "".join(w[0] for w in words) == short:
            return 1                          # initials
        full = "".join(words)
        if 2 <= len(short) < len(full) and short[0] == full[0] and _is_subsequence(short, full):
            return 1                          # letters dropped
    return 0


def opponent_fits(underdog: str | None, hltv: str | None) -> bool:
    return opponent_fit(underdog, hltv) > 0


def map_numbers(maps: str) -> list[int]:
    """"1-2" -> [1, 2], "3" -> [3]."""
    parts = [int(x) for x in str(maps).split("-") if x.strip().isdigit()]
    return list(range(parts[0], parts[-1] + 1)) if parts else []


STATS_SQL = """
SELECT mo.matchid, mo.date, mm.number, ps.playerid, p.name AS player, t.name AS team, ps.teamid,
       o.name AS opponent, o.teamid AS opponentid, o.score AS opponent_score,
       series.listed_maps, mo.forfeited_maps,
       CASE WHEN (fx.team1=t.name AND fx.team2=o.name) OR (fx.team1=o.name AND fx.team2=t.name)
            THEN fx.starts END AS hltv_start,
       ps.k AS k_page, CASE WHEN h.k=ps.k THEN h.k END AS k_stats,
       CASE WHEN h.playerid IS NULL THEN f.hs
            WHEN h.k=ps.k AND h.hs BETWEEN 0 AND ps.k THEN h.hs END AS hs
FROM match_overview mo
JOIN match_maps mm ON mm.matchid = mo.matchid
-- Keep the count independent of player_stats. Its inner join can hide an
-- entire map, including the last map of a Maps 1-3 line.
JOIN (SELECT matchid, CASE WHEN count(DISTINCT mapid)=count(*) THEN count(*) ELSE 0 END AS listed_maps
      FROM match_maps GROUP BY matchid) series ON series.matchid=mo.matchid
JOIN player_stats ps ON ps.matchid = mo.matchid AND ps.mapid = mm.mapid AND ps.sideid = 0
JOIN players p ON p.playerid = ps.playerid
JOIN teams t ON t.teamid = ps.teamid
LEFT JOIN LATERAL (
    SELECT s.teamid, ot.name,
           CASE WHEN s.sideid=0 AND count(*) OVER ()=1 THEN s.score END AS score
    FROM matches s JOIN teams ot ON ot.teamid = s.teamid
    WHERE s.matchid = mo.matchid AND s.mapid = 0 AND s.teamid <> ps.teamid
    LIMIT 1
) o ON TRUE
LEFT JOIN hs_fixtures fx ON fx.matchid=mo.matchid AND fx.default_at IS NULL
LEFT JOIN map_headshots h ON h.mapstatsid = mm.mapstatsid AND h.playerid = ps.playerid AND h.matchid = mm.matchid
LEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid
     AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
WHERE mo.date BETWEEN %(start)s AND %(end)s
"""


def load_stats(db, start: date, end: date) -> pd.DataFrame:
    """One row per player and played map of every match between ``start`` and ``end``."""
    return db.frame(STATS_SQL, {"start": start, "end": end})


# Only the initial archive predates the December headshot publication checks.
# This is a fixed interval, never a rolling age threshold for recent offers.
_ARCHIVE_START = datetime(2026, 10, 2, tzinfo=timezone.utc)
_ARCHIVE_END = datetime(2026, 12, 1, tzinfo=timezone.utc)


def load_archived_headshots(db):
    """Read prior closing settlements before props-db replaces the published board."""
    return db.frame("""
        SELECT p.book, p.line_id, p.start_time AS start_utc, p.player, p.team, p.opponent,
               p.market, p.maps, p.line, p.odds_type, p.status, p.matchid, m.date AS hltv_date,
               p.actual, coalesce(p.result, '') AS result, coalesce(p.map_values, '') AS map_values
        FROM prop_grades p JOIN match_overview m ON m.matchid=p.matchid
        WHERE p.market='headshots' AND p.status IN ('graded','void')
          AND p.start_time >= %(start)s AND p.start_time < %(end)s
        """, {"start": _ARCHIVE_START, "end": _ARCHIVE_END})


def _archive_key(p):
    """All published identity fields must agree exactly. No alias or fuzzy match."""
    fields = (p.book, p.line_id, p.player, p.team, p.opponent, p.maps)
    if (p.market != "headshots" or p.book not in ("prizepicks", "underdog")
            or any(not isinstance(v, str) or not v.strip() for v in fields)
            or not re.fullmatch(r"[1-5](?:-[1-5])?", p.maps) or not map_numbers(p.maps)
            or pd.isna(p.start_utc) or p.start_utc.tzinfo is None
            or not _ARCHIVE_START <= p.start_utc < _ARCHIVE_END):
        return None
    try:
        line = Decimal(str(p.line))
    except InvalidOperation:
        return None
    if not line.is_finite() or line < 0:
        return None
    odds = getattr(p, "odds_type", None)
    return (*fields, p.start_utc, None if pd.isna(odds) or odds == "" else odds, line)


def _valid_settlement(p, line):
    """Do not import malformed totals or a result inconsistent with the closing line."""
    if (pd.isna(p.matchid) or p.matchid <= 0 or pd.isna(p.hltv_date)
            or abs((p.hltv_date - p.start_utc.date()).days) > 1):
        return False
    if p.matchid in REVIEWED_KICKOFFS:
        # A book may have moved the listed time. Never resurrect the wrong
        # meeting when a different official fixture matches that time exactly.
        pair = REVIEWED_KICKOFFS[p.matchid][1]
        if any(mid != p.matchid and fixture == (p.start_utc, pair)
               for mid, fixture in REVIEWED_KICKOFFS.items()):
            return False
    if p.status == "void":
        return pd.isna(p.actual) and not p.result and not p.map_values
    if (p.status != "graded" or pd.isna(p.actual)
            or not re.fullmatch(r"[0-9]{1,3}(?:\+[0-9]{1,3}){0,4}", p.map_values or "")):
        return False
    values = [int(v) for v in p.map_values.split("+")]
    wanted = map_numbers(p.maps)
    if len(values) != len(wanted) and not (wanted[0] == 1 and 2 <= len(values) < len(wanted)):
        return False
    total = sum(values)
    return p.actual == total and p.result == ("higher" if total > line else "lower" if total < line else "push")


def _retain_archive(out, closing, archive):
    """Keep only unresolved exact matches to an existing, internally consistent publication."""
    if archive is None or archive.empty:
        return
    ids = ["book", "line_id"]
    unique = ~archive.duplicated(ids, keep=False)
    prior = {(p.book, p.line_id): p for p in archive[unique].itertuples(index=False)}
    for row, prop, duplicate in zip(out, closing.itertuples(index=False), closing.duplicated(ids, keep=False)):
        if duplicate or row["status"] not in ("pending", "no_match") or prop.market != "headshots":
            continue
        old = prior.get((prop.book, prop.line_id))
        if old is None:
            continue
        key = _archive_key(prop)
        if (key is None or key != _archive_key(old) or _is_kzg_offer(prop)
                or (prop.book == "underdog" and prop.line_id in METANOIA_OFFERS)
                or not _valid_settlement(old, key[-1])
                or (row["matchid"] is not None and row["matchid"] != old.matchid)):
            continue
        row.update(status=old.status, result=old.result, matchid=int(old.matchid),
                   hltv_date=str(old.hltv_date), actual=None if old.status == "void" else int(old.actual),
                   map_values=old.map_values, note="Retained the previously published settlement for this exact offer.")


def closing_lines(history: pd.DataFrame, tz: tzinfo) -> pd.DataFrame:
    """Last line of each prop seen before its start time (or the last line at all)."""
    df = history.copy()
    df["line_id"] = df["line_id"].astype(str)
    df["prop"] = prop_keys(df)
    df["start_utc"] = pd.to_datetime(df["start_time"]).dt.tz_localize(
        tz, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    df["seen_utc"] = pd.to_datetime(df["seen_at"]).dt.tz_localize("UTC")
    df = df.sort_values(["prop", "seen_utc"], kind="stable")
    before = df[df["seen_utc"] < df["start_utc"]]
    last_before = before.drop_duplicates("prop", keep="last")
    rest = df[~df["prop"].isin(last_before["prop"])].drop_duplicates("prop", keep="last")
    return pd.concat([last_before, rest]).sort_values(["start_utc", "player", "market"], kind="stable")


def _confirmed_kickoff(rows, prop):
    """Resolve repeated meetings only with an exact kickoff and both recorded teams."""
    if (pd.isna(prop.seen_utc) or prop.seen_utc >= prop.start_utc
            or not {"teamid", "opponentid"} <= set(rows.columns)):
        return None
    target = fixture_pair(prop.team, prop.opponent)
    hits = set()
    for r in rows.itertuples(index=False):
        if pd.isna(r.teamid) or pd.isna(r.opponentid) or r.teamid == r.opponentid:
            continue
        expected = target
        kickoff = getattr(r, "hltv_start", None)
        if r.matchid in REVIEWED_KICKOFFS:
            archived, pair = REVIEWED_KICKOFFS[r.matchid]
            if tuple(sorted((r.teamid, r.opponentid))) != pair or (pd.notna(kickoff) and kickoff != archived):
                return None
            named = {r.teamid: team_key(r.team), r.opponentid: team_key(r.opponent)}
            labels = [REVIEWED_LABELS.get((r.matchid, k), (k, None)) for k in target]
            if any(tid is not None and named.get(tid) != name for name, tid in labels):
                return None
            expected = tuple(sorted(name for name, _ in labels))
            kickoff = archived
        if (fixture_pair(r.team, r.opponent) == expected and pd.notna(kickoff)
                and r.date == prop.start_utc.date() and kickoff == prop.start_utc):
            hits.add(r.matchid)
    return hits.pop() if len(hits) == 1 else None


def _same_day_rematches(stats):
    """Find repeated team meetings independently of any one player's attendance."""
    meetings = defaultdict(list)
    series = stats.drop_duplicates("matchid")
    for index, r in enumerate(series.itertuples(index=False)):
        if pd.notna(r.team) and pd.notna(r.opponent):
            meetings[r.date, fixture_pair(r.team, r.opponent)].append(index)
    return {k: series.iloc[v] for k, v in meetings.items() if len(v) > 1}


def _pick_match(rows: pd.DataFrame, prop) -> tuple[int | None, str]:
    """The match these stat rows belong to; several candidates are narrowed by team names."""
    ids = rows["matchid"].unique().tolist()
    if len(ids) > 1:
        fits = [m for m in ids
                if any(same_team(prop.team, t) for t in rows.loc[rows["matchid"] == m, "team"])
                or any(same_team(prop.opponent, t) for t in rows.loc[rows["matchid"] == m, "opponent"])]
        ids = fits or ids
    if prop.market == "headshots" and (len(ids) > 1 or (ids and ids[0] in REVIEWED_KICKOFFS)):
        exact = _confirmed_kickoff(rows[rows.matchid.isin(ids)], prop)
        if exact is not None:
            return exact, "Verified rematch by exact HLTV kickoff and teams"
        if any(mid in REVIEWED_KICKOFFS for mid in ids):
            return None, "No unique match at the reviewed HLTV kickoff"
    if len(ids) > 1:
        start = prop.start_utc.date()
        distance = {m: abs((rows.loc[rows["matchid"] == m, "date"].iloc[0] - start).days) for m in ids}
        ids.sort(key=distance.get)
        if prop.market == "headshots" and distance[ids[0]] == distance[ids[1]]:
            return None, "Multiple HLTV fixtures fit the headshot line equally well"
        return ids[0], f"{len(ids)} HLTV matches fit, took the closest by date"
    return (ids[0], "") if ids else (None, "")


def _is_team(rows: pd.DataFrame, id_col: str, name_col: str, team_id: int, name: str) -> pd.Series:
    """Rows whose team (by HLTV id when the stats carry ids, else by exact name) is the given one."""
    if id_col in rows.columns and rows[id_col].notna().any():
        return rows[id_col] == team_id
    return rows[name_col].astype(str) == name


_EPOCH = date(1970, 1, 1)


def _day_numbers(dates: pd.Series) -> pd.Series:
    """Days since 1970-01-01 of a column of dates, so "within a day" is one vectorized comparison."""
    return (pd.to_datetime(dates) - pd.Timestamp(_EPOCH)).dt.days


def _near(stats: pd.DataFrame, start) -> pd.DataFrame:
    """Rows of matches played within a day of ``start`` (its UTC date)."""
    day = (start.date() - _EPOCH).days
    days = stats["_day"] if "_day" in stats.columns else _day_numbers(stats["date"])
    return stats[np.abs(days.to_numpy() - day) <= 1]


def _renamed_team(stats, candidates, prop, start, side="opponent"):
    """Apply the same dated, roster-verified rename to either side of a line."""
    for r in TEAM_RENAMES:
        if start < r["valid_from"] or not same_team(getattr(prop, side), r["from_name"]):
            continue
        near = _near(stats, start)
        if _is_team(near, "teamid", "team", r["from_team_id"], r["from_name"]).any():
            continue                                    # the old team played a match of its own: no rename
        vs_new = candidates[_is_team(candidates, side + "id", side, r["to_team_id"], r["to_name"])]
        if vs_new["matchid"].nunique() != 1:
            continue                                    # none, or more than one: never guess
        if "playerid" not in stats.columns:
            continue                                    # no lineup to confirm the rename with
        mid = vs_new["matchid"].iloc[0]
        lineup = stats[(stats["matchid"] == mid) & _is_team(stats, "teamid", "team", r["to_team_id"], r["to_name"])]
        if len(set(lineup["playerid"].dropna().astype(int)) & r["players"]) < RENAME_MIN_PLAYERS:
            continue                                    # the new team's lineup is not the old roster: no rename
        return vs_new, f"{r['from_name']} is {r['to_name']} on HLTV since {r['valid_from']:%Y-%m-%d} (same players)"
    return None, ""


def _near_teams(stats: pd.DataFrame, start) -> pd.DataFrame:
    """Every team vs opponent of the matches within a day of ``start``."""
    cols = ["matchid", "date", "team", "opponent"]
    cols.extend(c for c in ("teamid", "opponentid", "hltv_start") if c in stats)
    return _near(stats, start)[cols].drop_duplicates()


def _team_match(stats: pd.DataFrame, prop, start, teams: pd.DataFrame | None = None) -> tuple[int, date] | None:
    """The HLTV match of the line's team vs its opponent within a day of the start, if stored.

    ``teams``: :func:`_near_teams` for the start, when the caller already has it (the same for every line that day).
    """
    if stats.empty or not str(prop.team or "").strip() or not str(prop.opponent or "").strip():
        return None
    teams = _near_teams(stats, start) if teams is None else teams
    fits = teams[teams["team"].map(lambda t: opponent_fit(prop.team, t) >= 2)
                 & teams["opponent"].map(lambda o: opponent_fit(prop.opponent, o) > 0)] if len(teams) else teams
    if fits.empty:
        return None
    if prop.market == "headshots" and (fits.matchid.nunique() > 1 or fits.matchid.iloc[0] in REVIEWED_KICKOFFS):
        exact = _confirmed_kickoff(fits, prop)
        if exact is None:
            return None
        fits = fits[fits.matchid == exact]
    r = fits.iloc[0]
    return int(r["matchid"]), r["date"]


# These book spellings have been verified against both rosters, e.g.
# 2400339, 2400346, 2401039, 2401142 (33) and 2401418 (Y27).
# Never broaden same_team(): a bare two-digit substring isn't an identity.
_BOOK_TEAM_IDS = {"betm33": ("33", 13297), "young27": ("y27", 14025)}

# HLTV profiles 25807 (Egor Ershov), 20700 (Vladislav Vydrin) and 16768, whose
# name starts with a lowercase L that Underdog lists as a capital I (2401432).
# Only on their verified team. A nickname by itself isn't a player ID.
_BOOK_PLAYER_IDS = {
    ("nucleartigeres", "ayukiii"): ("ayuki", 25807, 13027),
    ("magic", "latt1kk"): ("lattykk", 20700, 13592),
    ("avengers", "ian"): ("lan", 16768, 14172),
}


def _lineup_player(lineup, prop):
    key = name_key(prop.player)
    exact = lineup[lineup.key == key]
    alias = _BOOK_PLAYER_IDS.get((team_key(prop.team), key))
    if not exact.empty or not alias or not {"playerid", "teamid"} <= set(lineup.columns):
        return exact
    nick, pid, tid = alias
    return lineup[(lineup.key == nick) & (lineup.playerid == pid) & (lineup.teamid == tid)]


def _complete_side(mid, number, team, players):
    signed = REVIEWED_SUBS.get((mid, number, team))
    return set(players) == signed if signed else len(players) == 5


def _reviewed_series(matches, prop, start):
    """Use explicit historical evidence only for the exact fixture and verified teams."""
    entry = REVIEWED_SERIES.get((start, team_key(prop.team), team_key(prop.opponent)))
    if not entry or pd.isna(prop.seen_utc) or prop.seen_utc >= start:
        return None
    mid, tid, rival, absent = entry
    rows = matches.get(mid)
    if (rows is None or not {"teamid", "playerid"} <= set(rows.columns)
            or set(rows.teamid) != {tid, rival} or set(rows.date) != {start.date()}
            or rows.playerid.isna().any() or rows.duplicated(["number", "playerid"]).any()
            or set(rows.number) != set(range(1, rows.number.nunique() + 1))):
        return None
    for (n, team), members in rows.groupby(["number", "teamid"]):
        if not _complete_side(mid, n, team, members.playerid):
            return None
    if rows.groupby(["number", "teamid"]).ngroups != rows.number.nunique() * 2:
        return None
    lineup = rows[rows.teamid == tid]
    hit = _lineup_player(lineup, prop)
    if not hit.empty and hit.playerid.nunique() == 1:
        return mid, hit
    if name_key(prop.player) in absent and not any(name_fit(prop.player, name) for name in rows.player):
        return mid, None
    return None


def _verified_book_name(matches, prop, start, nearby):
    """Exact day, one confirmed team ID, one exact opponent, a unique series and complete maps."""
    team, opp = team_key(prop.team), team_key(prop.opponent)
    aliases = _BOOK_TEAM_IDS
    # The Oct 12 listing used lowercase L for XI's capital I. Never alias XL globally.
    if team == "nucleartigeres" and prop.opponent == "Xl" and start == datetime(2026,10,12,14,tzinfo=timezone.utc):
        aliases = {"xl": ("xi", 8947)}
    if not ((team in aliases) ^ (opp in aliases)):
        return None
    if pd.isna(prop.seen_utc) or prop.seen_utc >= start:
        return None
    own_name = aliases.get(team, (team, None))[0]
    opp_name = aliases.get(opp, (opp, None))[0]
    found = []
    for row in nearby.itertuples(index=False):
        if (row.date != start.date() or team_key(row.team) != own_name
                or team_key(row.opponent) != opp_name):
            continue
        match = matches[row.matchid]
        if "teamid" not in match.columns:
            continue
        own, other = match[match.team == row.team], match[match.team == row.opponent]
        alias, lineup = (team, own) if team in aliases else (opp, other)
        if set(lineup.teamid) != {aliases[alias][1]}:
            continue
        if (match.teamid.nunique() != 2 or match.teamid.isna().any() or match.playerid.isna().any()
                or match.duplicated(["number","playerid"]).any()
                or len(match) != 10 * match.number.nunique()
                or any(side.teamid.nunique() != 1 or len(side) != 5 * match.number.nunique()
                       or not side.groupby("number").key.nunique().eq(5).all() for side in (own,other))):
            return None
        found.append((row.matchid, own))
    return found[0] if len(found) == 1 else None


def _roster_match(lines, matches, prop, start, nearby):
    """Only rescue unmatched offers with independently identifiable lineups.

    Require a unique series on this UTC day, five players on both sides on
    every played map and a complete reciprocal board. One side must have an
    exact team label. A replacement is allowed only for an abbreviated team
    name confirmed by the four other players and all five opponents.
    """
    team, opp = team_key(prop.team), team_key(prop.opponent)
    if not team or not opp or team == opp or pd.isna(prop.seen_utc) or prop.seen_utc >= start:
        return None
    mine = lines.get((start, team, opp), set())
    theirs = lines.get((start, opp, team), set())
    if len(mine) != 5 or len(theirs) != 5 or mine & theirs or name_key(prop.player) not in mine:
        return None
    matches_found = []
    for row in nearby.itertuples(index=False):
        if row.date != start.date():
            continue
        own_exact = team_key(row.team) == team
        opp_exact = team_key(row.opponent) == opp
        if not (own_exact or opp_exact) or (own_exact and opp_exact):
            continue
        if not own_exact and team_key(row.team) != "".join(w[0] for w in re.findall(
                r"[a-z0-9]+", plain(prop.team).lower())):
            continue
        match = matches[row.matchid]
        own = match[match.team == row.team]
        other = match[match.team == row.opponent]
        played = match.number.nunique()
        if not played or len(match) != played * 10:
            continue
        if any(len(side) != 5 * played or side.key.nunique() != 5 or
               side.duplicated(["number", "key"]).any() or side.playerid.nunique() != 5 or
               side[["key", "playerid"]].drop_duplicates().shape[0] != 5
               for side in (own, other)):
            continue
        if set(other.key) != theirs:
            continue
        if set(own.key) != mine and not (opp_exact and not own_exact and len(set(own.key) & mine) == 4):
            continue
        matches_found.append((row.matchid, own))
    return matches_found[0] if len(matches_found) == 1 else None


def _series_score_matches(match, slots):
    """Check the two independent series totals, including any awarded map."""
    if "opponent_score" not in match:
        return True  # Older in-memory extracts. load_stats always includes both totals.
    if "opponentid" not in match:
        return False
    scores = set(zip(match.opponentid, match.opponent_score))
    if len(scores) != 2 or any(pd.isna(value) or value < 0 for _, value in scores):
        return False
    low, high = sorted(value for _, value in scores)
    # HLTV may report rounds for a best-of-one (including overtime).
    if high > 5:
        return slots == 1 and high >= 13 and high > low
    return low + high == slots


def _hs_coverage(match):
    """Check the official rosters once per series, separately from missing HS."""
    played = set(match.number)
    forfeits = set(match.forfeited_maps) if "forfeited_maps" in match else {0}
    if not played or len(forfeits) != 1 or not forfeits <= set(range(5)):
        return False, set()
    # A "Default" slot is part of the series but has no player scoreboard.
    # A missing played map still fails the independent listed_maps check.
    slots = len(played) + int(forfeits.pop())
    if (slots > 5 or not played <= set(range(1, slots + 1)) or not _series_score_matches(match, slots)
            or ("listed_maps" in match and set(match.listed_maps) != {len(played)})):
        return False, set()
    # Legacy single-team extracts don't carry the opposing roster. All
    # database grades have team IDs and the independent played-map count.
    if "teamid" not in match and "listed_maps" not in match and match.team.nunique() == 1:
        return True, set()
    if "playerid" not in match or match.playerid.isna().any() or match.duplicated(["number", "playerid"]).any():
        return False, set()
    teams = "teamid" if "teamid" in match else "team"
    if match[teams].isna().any() or match[teams].nunique() != 2:
        return False, set()
    if "opponentid" in match and (set(match.opponentid) != set(match[teams])
                                  or (match.opponentid == match[teams]).any()):
        return False, set()
    sides = match.groupby(["number", teams])
    if sides.ngroups != 2 * len(played):
        return False, set()
    mid = match.matchid.iloc[0]
    for (n, tid), side in sides:
        if not _complete_side(mid, n, tid, side.playerid):
            return False, set()
    missing = match.hs.isna() | match.k_page.isna() | (match.hs < 0) | (match.hs > match.k_page)
    return True, set(match.loc[missing, "number"])


def _roster_evidence(rosters, prop, lineup, match, *, absent):
    """Resolve a changed label or one substitution from that kickoff's two lineups."""
    start = prop.start_utc
    if pd.isna(prop.seen_utc) or prop.seen_utc >= start or set(match.date) != {start.date()} or lineup.empty:
        return False
    team, opponent = team_key(prop.team), team_key(prop.opponent)
    own = rosters.get((start, team, opponent), set())
    other = rosters.get((start, opponent, team), set())
    rivals = match[match.team != lineup.team.iloc[0]]
    return (len(own) == len(other) == 5 and not own & other and name_key(prop.player) in own
            and len(own & set(lineup.key)) == (4 if absent else 5)
            and lineup.key.nunique() == 5 and set(rivals.key) == other)


def _reviewed_absence(prop, lineup, match):
    """A known missing player on a named historical offer, never an unknown alias."""
    start = prop.start_utc
    entry = REVIEWED_ABSENCES.get((start, team_key(prop.team), team_key(prop.opponent)))
    if (not entry or pd.isna(prop.seen_utc) or prop.seen_utc >= start
            or not {"teamid", "playerid"} <= set(match.columns)):
        return False
    mid, own, rival, absent = entry
    pid = absent.get(name_key(prop.player))
    day = REVIEWED_DATES.get(mid, start.date())
    return (pid is not None and set(match.matchid) == {mid} and set(match.date) == {day}
            and set(lineup.teamid) == {own} and set(match.teamid) == {own, rival}
            and pid not in set(match.playerid) and not any(name_fit(prop.player, n) for n in match.player))


def _is_kzg_offer(prop):
    return (prop.start_utc == KZG_OFFER[0] and prop.market == "headshots"
            and (prop.start_utc, getattr(prop, "book", None), team_key(prop.team), team_key(prop.opponent),
                 name_key(prop.player), str(prop.maps), prop.line) == KZG_OFFER)


def _kzg_absence(prop, rosters, match):
    """Require the original book witnesses and every ID on the correct, complete map."""
    if (pd.isna(prop.seen_utc) or prop.seen_utc >= prop.start_utc
            or not {"playerid", "teamid", "opponentid", "opponent_score", "listed_maps", "forfeited_maps"}
            <= set(match.columns) or set(match.matchid) != {KZG_MATCH}
            or set(match.date) != {date(2026, 10, 10)} or set(match.number) != {1}
            or set(match.forfeited_maps) != {0} or set(match.teamid) != set(KZG_PLAYERS)
            or 25143 in set(match.playerid) or "vinhy" in set(match.key)):
        return False
    for tid, label, rounds in ((12152, "kzg", 16), (8536, "groundzero", 14)):
        side = match[match.teamid == tid]
        if (set(side.team.map(team_key)) != {label} or set(side.opponent_score) != {rounds}
                or dict(zip(side.playerid, side.key)) != KZG_PLAYERS[tid]):
            return False
    own = rosters.get((prop.start_utc, "kzg", "groundzeroau"))
    other = rosters.get((prop.start_utc, "groundzeroau", "kzg"))
    return (own == {"alecc", "brh2203", "dearlucid", "mingovi", "vinhy"}
            and other == set(KZG_PLAYERS[8536].values()))


def _metanoia_offer(prop):
    """Only these seven closing Underdog CS2 offers covered the reviewed forfeit."""
    return (prop.start_utc == METANOIA_START and str(getattr(prop, "sport", "")) == "CS2"
            and str(getattr(prop, "book", "")) == "underdog" and prop.market == "headshots"
            and str(prop.maps) == "1-2" and pd.notna(prop.line)
            and pd.notna(prop.seen_utc) and prop.seen_utc < METANOIA_START
            and METANOIA_OFFERS.get(prop.line_id) == (prop.player, prop.team, prop.opponent,
                                                       prop.line, str(getattr(prop, "odds_type", ""))))


def _metanoia_conflict(stats, matches, defaults):
    """Stop on a contradictory scoreboard or pre-play default for this meeting."""
    pair = ("lp", "metanoiawolves")
    if METANOIA_MATCH in matches or (METANOIA_START, *pair) in (defaults or {}):
        return True
    for r in _near(stats, METANOIA_START).itertuples(index=False):
        if ({getattr(r, "teamid", None), getattr(r, "opponentid", None)} == {13304, 13726}
                or fixture_pair(str(r.team), str(r.opponent)) == pair):
            return True
    return False


def _ww_transfer(prop, rosters, matches, coverage):
    """Verify the same four official players on every map before and after the move."""
    a, b = team_key(prop.team), team_key(prop.opponent)
    nick = name_key(prop.player)
    if (getattr(prop, "book", None) != "underdog" or str(prop.maps) != "1-2"
            or pd.isna(prop.seen_utc) or prop.seen_utc >= WW_START or {a, b} != set(WW_LISTING)
            or nick not in WW_LISTING[a] or rosters.get((WW_START, a, b)) != WW_LISTING[a]
            or rosters.get((WW_START, b, a)) != WW_LISTING[b]):
        return None
    for mid, (day, count, teams) in WW_ROSTERS.items():
        match = matches.get(mid)
        if (match is None or not {"teamid", "opponentid", "playerid", "listed_maps", "forfeited_maps"}
                <= set(match.columns) or set(match.date) != {day} or set(match.forfeited_maps) != {0}
                or set(match.teamid) != set(teams) or set(match.number) != set(range(1, count + 1))
                or coverage(mid) != (True, set())):
            return None
        for tid, (label, players) in teams.items():
            side = match[match.teamid == tid]
            if set(side.team.map(team_key)) != {label} or set(zip(side.playerid, side.key)) != set(players.items()):
                return None
    current = matches[2400160]
    if nick == "riil3":
        return 2400160, None  # absent from both sides of both verified maps
    team = 12967 if a == "ww" else 14147
    hit = current[(current.teamid == team) & (current.key == nick)]
    return (2400160, hit) if len(hit) == 2 else None


def _reviewed_offer(prop, match, lineup):
    """Return a verified player, an empty frame for the wrong side, or no evidence."""
    start = prop.start_utc
    if (getattr(prop, "book", None) != "underdog" or str(prop.maps) != "1-2"
            or pd.isna(prop.seen_utc) or prop.seen_utc >= start or pd.isna(prop.line)
            or not {"teamid", "playerid"} <= set(match.columns)):
        return None
    rule = REVIEWED_HS_OFFERS.get((start, team_key(prop.team), team_key(prop.opponent),
                                   name_key(prop.player), float(prop.line)))
    if not rule:
        return None
    mid, listed, opponent, nick, pid, actual = rule
    hit = match[match.key == nick]
    if (set(match.matchid) != {mid} or set(match.date) != {REVIEWED_DATES.get(mid, start.date())}
            or set(lineup.teamid) != {listed} or set(match.teamid) != {listed, opponent}
            or set(hit.teamid) != {actual} or set(hit.playerid) != {pid} or set(hit.number) != {1, 2}):
        return None
    return hit[hit.teamid == listed]


def _hs_identity(prop, mine, match):
    """A fuzzy spelling cannot override a reviewed numeric identity."""
    mid = match.matchid.iloc[0]
    key = team_key(prop.team), name_key(prop.player)
    reviewed = REVIEWED_PLAYER_IDS.get((mid, *key))
    if reviewed and set(mine.key) != {reviewed[0]}:
        return False
    player = reviewed or _BOOK_PLAYER_IDS.get(key)
    if player and (not {"playerid", "teamid"} <= set(mine.columns) or set(mine.playerid) != {player[1]}
                   or set(mine.teamid) != {player[2]}):
        return False
    for name, column in ((prop.team, "team"), (prop.opponent, "opponent")):
        key = team_key(name)
        alias = REVIEWED_LABELS.get((mid, key)) or _BOOK_TEAM_IDS.get(key)
        if alias:
            side = match[match.team.isin(mine[column])]
            if ("teamid" not in side or set(side.teamid) != {alias[1]}
                    or not set(side.team.map(team_key)) <= {key, alias[0]}):
                return False
    return True


def _unmapped(row, now, start, note):
    """Apply the usual no-match deadline without attaching an unverified ID."""
    status = "no_match" if now - start > NO_MATCH_AFTER else "pending"
    row.update(status=status, matchid=None, hltv_date=None, note=note)


def grade(history: pd.DataFrame, stats: pd.DataFrame, now: datetime | None = None,
          tz: tzinfo = timezone.utc, verified_defaults=None, archived_headshots=None) -> pd.DataFrame:
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    stats = stats.copy()
    stats["key"] = stats["player"].map(name_key)
    stats["date"] = pd.to_datetime(stats["date"]).dt.date
    stats["_day"] = _day_numbers(stats["date"])
    by_player = dict(tuple(stats.groupby("key"))) if len(stats) else {}
    by_match = dict(tuple(stats.groupby("matchid"))) if len(stats) else {}

    @lru_cache(maxsize=None)
    def coverage(mid):
        return _hs_coverage(by_match[mid])

    near_teams: dict[date, pd.DataFrame] = {}  # per start date: the lines of one day share it
    team_matches: dict[tuple, tuple | None] = {}  # per team, opponent and date: every line of a match shares it

    out = []
    closing = closing_lines(history, tz)
    rematches = _same_day_rematches(stats) if len(stats) and (closing.market == "headshots").any() else {}
    rosters = defaultdict(set)
    # Pre-start snapshots retain the lineup even if a book later moves start
    # time for some players, e.g. Nice Try vs Acend, 04:00 to 04:10.
    starts = pd.to_datetime(history["start_time"]).dt.tz_localize(
        tz, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    seen = pd.to_datetime(history["seen_at"]).dt.tz_localize("UTC")
    offers = history.assign(start_utc=starts)
    for offer in offers.loc[seen < starts].itertuples(index=False):
        if all(isinstance(x, str) and x.strip() for x in (offer.player, offer.team, offer.opponent)):
            rosters[offer.start_utc, team_key(offer.team), team_key(offer.opponent)].add(name_key(offer.player))
    for prop in closing.itertuples(index=False):
        row = {c: getattr(prop, c, "") for c in COLUMNS if hasattr(prop, c)}
        row.update(status="pending", result="", actual=None, map_values="", matchid=None,
                   hltv_date=None, note="")
        start = prop.start_utc
        if pd.isna(start):
            row.update(note="no start time")
            out.append(row)
            continue
        if now < start:
            row.update(note="not started yet")
            out.append(row)
            continue
        hs = prop.market == "headshots"
        if hs and any(pd.isna(x) or not str(x).strip() for x in (prop.player, prop.team, prop.opponent)):
            _unmapped(row, now, start, "Missing player or team identity for headshot line")
            out.append(row)
            continue
        if hs and not re.fullmatch(r"[1-5](?:-[1-5])?", str(prop.maps)):
            _unmapped(row, now, start, "Unrecognized headshot map selection")
            out.append(row)
            continue
        if hs and _metanoia_offer(prop):
            if _metanoia_conflict(stats, by_match, verified_defaults):
                _unmapped(row, now, start, "Conflicting records for the reviewed Map 1 forfeit")
            elif now - start >= NO_MATCH_AFTER:
                row.update(status="void", matchid=METANOIA_MATCH, hltv_date=str(start.date()),
                           note="METANOIA forfeited during Map 1. Maps 1-2 were incomplete.")
            out.append(row)
            continue
        if hs and _is_kzg_offer(prop):
            if (KZG_MATCH in by_match and coverage(KZG_MATCH) == (True, set())
                    and _kzg_absence(prop, rosters, by_match[KZG_MATCH])):
                row.update(status="void", matchid=KZG_MATCH, hltv_date="2026-10-10",
                           note="The listed player did not appear in KZG vs Ground Zero.")
            else:
                _unmapped(row, now, start, "The KZG listing lacks its verified Map 1 roster")
            out.append(row)
            continue
        candidates = by_player.get(name_key(prop.player))
        other, renamed = None, ""
        if candidates is not None:
            candidates = _near(candidates, start)
            if str(prop.opponent or "").strip() and not candidates.empty:
                # never settle on another match the team played that day or the day before/after
                fit = candidates["opponent"].map(lambda o: opponent_fit(prop.opponent, o))
                if not fit.any():
                    other = ", ".join(sorted(candidates["opponent"].dropna().astype(str).unique()))
                    via, renamed = _renamed_team(stats, candidates, prop, start)
                    if via is not None:
                        fit = candidates.index.isin(via.index).astype(int)
                        fit = pd.Series(fit, index=candidates.index)
                candidates = candidates[(fit > 0) & (fit == fit.max())]   # the closest name wins
        direct = candidates is not None and not candidates.empty
        if hs:
            meetings = rematches.get((start.date(), fixture_pair(prop.team, prop.opponent)))
            if meetings is not None:
                selected = _confirmed_kickoff(meetings, prop)
                if selected is None:
                    _unmapped(row, now, start, "Multiple HLTV fixtures without a unique exact kickoff")
                    out.append(row)
                    continue
                if direct:
                    candidates = candidates[candidates.matchid == selected]
                    direct = not candidates.empty
        reviewed_mid = None
        transfer = _ww_transfer(prop, rosters, by_match, coverage) if hs and start == WW_START else None
        if not direct or transfer:
            reviewed = transfer or _reviewed_series(by_match, prop, start)
            if reviewed and (not hs or coverage(reviewed[0])[0]):
                mid, candidates = reviewed
                direct = False
                reviewed_mid = mid
                if candidates is None:
                    row.update(status="void", matchid=int(mid), hltv_date=str(start.date()),
                               note="Did not play. Verified against the recorded HLTV rosters.")
                    out.append(row)
                    continue
                renamed = ("Verified ex-Zero Tenacity to Hype Tech roster change for this WW fixture"
                           if transfer else "Verified by recorded book start, match ID and both HLTV team IDs")
        if candidates is None or candidates.empty:
            key = (str(prop.team), str(prop.opponent), start if hs else start.date(), hs,
                   bool(hs and pd.notna(prop.seen_utc) and prop.seen_utc < start))
            if key not in team_matches:
                if start.date() not in near_teams:
                    near_teams[start.date()] = _near_teams(stats, start)
                team_matches[key] = _team_match(stats, prop, start, near_teams[start.date()])
            team_match = team_matches[key]
            if team_match is None and "playerid" in stats.columns:
                identified = _verified_book_name(by_match, prop, start, near_teams[start.date()])
                rescue = identified or _roster_match(rosters, by_match, prop, start, near_teams[start.date()])
                if rescue is not None:
                    mid, lineup = rescue
                    found = _lineup_player(lineup, prop)
                    if not found.empty and found.playerid.nunique() == 1:
                        candidates = found
                        renamed = ("Verified by team ID and opponent on the match date" if identified
                                   else "Verified by both lineups at the same start time")
                    elif not any(name_fit(prop.player, n) for n in lineup.player):
                        dnp_verified = not identified
                        if identified:
                            dnp_verified = _roster_evidence(rosters, prop, lineup, by_match[mid], absent=True)
                        if dnp_verified and (not hs or coverage(mid)[0]):
                            row.update(status="void", matchid=int(mid), hltv_date=str(start.date()),
                                       note="Did not play (four teammates and five opponents confirmed)")
                            out.append(row)
                            continue
            if team_match is not None:  # his team's match is on HLTV: is he in it under another name?
                match = by_match[team_match[0]]
                lineup = match[match["team"].map(lambda t: opponent_fit(prop.team, t) >= 2)]
                if hs and lineup.team.nunique() != 1:
                    lineup = lineup[lineup.team.map(team_key) == team_key(prop.team)]
                same = _lineup_player(lineup, prop)
                if hs and same.empty and coverage(team_match[0])[0]:
                    reviewed = _reviewed_offer(prop, match, lineup)
                    if reviewed is not None:
                        if reviewed.empty:
                            row.update(status="void", matchid=int(team_match[0]), hltv_date=str(team_match[1]),
                                       note="The player represented the other team in this match.")
                            out.append(row)
                            continue
                        same = reviewed
                        renamed = "Verified listing spelling by match, kickoff, player and team IDs"
                if same.empty:
                    same = lineup[lineup["player"].map(lambda n: name_fit(prop.player, n))]
                if same["player"].nunique() == 1:
                    candidates = same
                    if ((team_key(prop.team),name_key(prop.player)) in _BOOK_PLAYER_IDS
                            and set(same.key) != {name_key(prop.player)}):
                        renamed = "Verified player spelling by HLTV player ID and team"
                else:
                    if hs and (not same.empty or not coverage(team_match[0])[0] or
                               not (_reviewed_absence(prop, lineup, match)
                                    or _roster_evidence(rosters, prop, lineup, match, absent=True))):
                        _unmapped(row, now, start, "Player identity or absence unconfirmed on HLTV")
                        out.append(row)
                        continue
                    names = ", ".join(sorted(lineup["player"].astype(str).unique()))
                    row.update(status="void", matchid=int(team_match[0]), hltv_date=str(team_match[1]),
                               note=f"did not play (HLTV lineup: {names})")
                    out.append(row)
                    continue
        if candidates is None or candidates.empty:
            identity = (start, *sorted((team_key(prop.team), team_key(prop.opponent))))
            confirmed = (verified_defaults or {}).get((start, *fixture_pair(prop.team, prop.opponent)))
            walked = WALKOVERS.get(identity) or confirmed
            # A verified HLTV default and independent zero-round result have
            # both arrived. The two-day timeout is for an unknown result.
            wait = timedelta(hours=3) if confirmed == walked else NO_MATCH_AFTER
            if walked and walked not in by_match and now - start >= wait:
                row.update(status="void", matchid=walked, hltv_date=str(start.date()),
                           note="Walkover before play. No maps played.")
                out.append(row)
                continue
            vs = f" (HLTV has this player's team vs {other} only)" if other else ""
            if now - start > NO_MATCH_AFTER:
                row.update(status="no_match", note=f"no HLTV match for this player vs {prop.opponent} "
                                                   f"within a day of the start{vs}")
            else:
                row.update(note=f"not played or not scraped yet{vs}")
            out.append(row)
            continue

        # A reviewed series already verified this exact kickoff and both
        # full lineups. It never needs a second fixture selection.
        match_id, note = (reviewed_mid, "") if reviewed_mid is not None else _pick_match(candidates, prop)
        if match_id is None:
            _unmapped(row, now, start, note)
            out.append(row)
            continue
        match_rows = by_match[match_id]
        played = sorted(match_rows["number"].unique())
        mine = candidates[candidates["matchid"] == match_id]
        if mine["number"].duplicated().any():  # two players by this name in the match: the line's team's one
            mine = mine[mine["team"].map(lambda t: same_team(prop.team, t))]
        wanted = map_numbers(prop.maps)
        row.update(matchid=int(match_id), hltv_date=str(match_rows["date"].iloc[0]),
                   note="; ".join(x for x in (renamed, note) if x))
        if (mine.empty or mine["number"].duplicated().any()
                or (hs and "playerid" in mine and mine.playerid.nunique() != 1)):
            row.update(note=f"two players named {prop.player} in HLTV match {int(match_id)}: cannot tell which")
            out.append(row)
            continue
        if hs:
            valid, unavailable = coverage(match_id)
            if not valid or not wanted:
                row.update(note="Incomplete or inconsistent HLTV maps or lineups")
                out.append(row)
                continue
            if not _hs_identity(prop, mine, match_rows):
                _unmapped(row, now, start, "Player or team does not match verified HLTV IDs")
                out.append(row)
                continue
            if (direct and team_key(prop.team) not in _BOOK_TEAM_IDS
                    and (match_id, team_key(prop.team)) not in REVIEWED_LABELS and not all(
                    opponent_fits(prop.team, t) for t in set(mine.team))):
                # Validate the selected match. Rejecting a team label must
                # never redirect the line to a different fixture.
                via, reason = _renamed_team(stats, candidates, prop, start, side="team")
                if via is not None and set(via.matchid) == {match_id}:
                    row.update(note=reason)
                elif (mine.team.nunique() == 1 and set(mine.opponent.map(team_key)) == {team_key(prop.opponent)}
                      and _roster_evidence(rosters, prop, match_rows[match_rows.team == mine.team.iloc[0]],
                                           match_rows, absent=False)):
                    row.update(note="Team label verified by both complete lineups at the same kickoff")
                else:
                    _unmapped(row, now, start, "Player and fixture team do not match")
                    out.append(row)
                    continue
            if any(n <= max(played) and n not in played for n in wanted):
                row.update(status="void", note="Requested map was awarded by default")
                out.append(row)
                continue
        mine = mine.set_index("number")

        if len(wanted) >= 3 and wanted[0] == 1:
            # "Maps 1-3" is a series line: it settles on the maps actually played (a 2-0 counts
            # Maps 1-2), like Underdog and the grader do; fewer than two maps is void.
            wanted = [n for n in wanted if n in played] if len(played) >= 2 else wanted
        if not wanted or len(played) < max(wanted):
            row.update(status="void", note=f"only {len(played)} map(s) played")
            out.append(row)
            continue
        missing = [n for n in wanted if n not in mine.index]
        if missing:
            row.update(status="void", note=f"did not play map {', '.join(map(str, missing))}")
            out.append(row)
            continue

        values = []
        for n in wanted:
            r = mine.loc[n]
            if prop.market == "headshots":
                v = None if n in unavailable else r["hs"]
            else:
                v = r["k_stats"] if pd.notna(r["k_stats"]) else r["k_page"]
            values.append(None if pd.isna(v) else int(v))
        if None in values:
            row.update(note=f"{prop.market} for map {wanted[values.index(None)]} not scraped yet")
            out.append(row)
            continue

        actual = sum(values)
        line = float(prop.line)
        row.update(status="graded", actual=actual, map_values="+".join(map(str, values)),
                   result="higher" if actual > line else "lower" if actual < line else "push")
        out.append(row)

    if now >= _ARCHIVE_END:
        _retain_archive(out, closing, archived_headshots)
    df = pd.DataFrame(out, columns=COLUMNS)
    for col in ("actual", "matchid"):
        df[col] = df[col].astype("Int64")
    return df


def summary(graded: pd.DataFrame) -> str:
    counts = graded["status"].value_counts()
    done = graded[graded["status"] == "graded"]
    parts = [f"{counts.get(s, 0)} {s}" for s in ("graded", "void", "pending", "no_match")]
    if len(done):
        higher = (done["result"] == "higher").sum()
        parts.append(f"higher hit {higher}/{len(done)} ({higher / len(done):.0%})")
    return ", ".join(parts)
