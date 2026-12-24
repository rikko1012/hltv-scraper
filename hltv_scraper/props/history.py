"""Per-series map history of the players behind logged lines (e.g. every Maps 1-3 line), from the HLTV data.

One row per player and series: the maps in veto order (Map 1, 2, 3) with kills and headshot kills, the series
score, how many maps were played, and the totals over Maps 1-2 and over Maps 1-3 as played (a 2-0 counts its two
maps; a map whose headshots are not scraped yet leaves the headshot totals empty). Players are found by name and
the team the line is for (namesakes on other teams are left out).
"""

from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from .grade import name_key, opponent_fit

SQL = """
SELECT p.playerid, p.name AS player, mo.matchid, mo.date, mo.event, mo.lan, t.name AS team,
       (SELECT t2.name FROM matches m2 JOIN teams t2 USING (teamid)
        WHERE m2.matchid = mo.matchid AND m2.mapid = 0 AND m2.sideid = 0 AND m2.teamid <> ps.teamid LIMIT 1) AS opponent,
       (SELECT m3.score FROM matches m3 WHERE m3.matchid = mo.matchid AND m3.mapid = 0 AND m3.sideid = 0
                                          AND m3.teamid = ps.teamid LIMIT 1) AS won,
       (SELECT m4.score FROM matches m4 WHERE m4.matchid = mo.matchid AND m4.mapid = 0 AND m4.sideid = 0
                                          AND m4.teamid <> ps.teamid LIMIT 1) AS lost,
       mm.number, mp.name AS map, ps.k,
       CASE WHEN h.playerid IS NULL THEN f.hs
            WHEN h.k=ps.k AND h.hs BETWEEN 0 AND ps.k THEN h.hs END AS hs
FROM players p
JOIN player_stats ps ON ps.playerid = p.playerid AND ps.sideid = 0
JOIN match_maps mm ON mm.matchid = ps.matchid AND mm.mapid = ps.mapid
JOIN maps mp ON mp.mapid = mm.mapid
JOIN match_overview mo ON mo.matchid = ps.matchid
JOIN teams t ON t.teamid = ps.teamid
LEFT JOIN map_headshots h ON h.mapstatsid = mm.mapstatsid AND h.playerid = ps.playerid AND h.matchid = mm.matchid
LEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid
     AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
WHERE lower(regexp_replace(p.name, '[^a-zA-Z0-9]', '', 'g')) = ANY(%(keys)s) AND mo.date >= %(since)s
"""


def players_of(lines: pd.DataFrame, maps: str | None = "1-3") -> pd.DataFrame:
    """The distinct (player, team) of the lines on ``maps`` (all lines when None)."""
    df = lines if maps is None else lines[lines["maps"].astype(str) == maps]
    return df[["player", "team"]].dropna().drop_duplicates().sort_values(["team", "player"]).reset_index(drop=True)


def series_history(db, players: pd.DataFrame, months: int = 12, today: date | None = None) -> pd.DataFrame:
    since = (today or date.today()) - timedelta(days=round(months * 30.5))
    keys = sorted({name_key(p) for p in players["player"]})
    raw = db.frame(SQL, {"keys": keys, "since": since})
    cols = ["player", "team", "hltv_player", "hltv_team", "opponent", "date", "event", "lan", "matchid", "series",
            "maps_played", "map1", "map2", "map3", "k1", "k2", "k3", "hs1", "hs2", "hs3",
            "kills_1_2", "hs_1_2", "kills_1_3", "hs_1_3"]
    if raw.empty:
        return pd.DataFrame(columns=cols)
    raw["key"] = raw["player"].map(name_key)
    out = []
    for want in players.itertuples(index=False):
        mine = raw[raw["key"] == name_key(want.player)]
        if mine.empty:
            continue
        # the HLTV player(s) by that name who played for the line's team; namesakes elsewhere are left out
        fits = mine.groupby("playerid")["team"].apply(lambda ts: any(opponent_fit(want.team, t) >= 2 for t in set(ts)))
        mine = mine[mine["playerid"].isin(fits[fits].index)]
        for (pid, mid), g in mine.groupby(["playerid", "matchid"]):
            g = g.set_index("number")
            first = g.iloc[0]
            row = {"player": want.player, "team": want.team, "hltv_player": first["player"], "hltv_team": first["team"],
                   "opponent": first["opponent"], "date": first["date"], "event": first["event"], "lan": first["lan"],
                   "matchid": int(mid), "series": f"{first['won']}-{first['lost']}" if pd.notna(first["won"]) else "",
                   "maps_played": int(g.index.max())}
            for n in (1, 2, 3):
                row[f"map{n}"] = g["map"].get(n)
                row[f"k{n}"] = int(g["k"][n]) if n in g.index and pd.notna(g["k"][n]) else None
                row[f"hs{n}"] = int(g["hs"][n]) if n in g.index and pd.notna(g["hs"][n]) else None
            for upto in (2, 3):
                played = [n for n in range(1, upto + 1) if n in g.index]
                if upto == 2 and len(played) < 2:
                    row["kills_1_2"] = row["hs_1_2"] = None
                    continue
                ks = [row[f"k{n}"] for n in played]
                hs = [row[f"hs{n}"] for n in played]
                row[f"kills_1_{upto}"] = sum(ks) if None not in ks else None
                row[f"hs_1_{upto}"] = sum(hs) if None not in hs else None
            out.append(row)
    df = pd.DataFrame(out, columns=cols)
    return df.sort_values(["team", "player", "date"], ascending=[True, True, False]).reset_index(drop=True)
