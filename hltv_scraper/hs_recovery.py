"""Recover missing HS from current Cito map scoreboards. Never mark an HLTV page read."""
import json
import os
import time

from psycopg2.extras import execute_values
from psycopg2.extensions import parse_dsn

from .db import Database
from .sources.cito import CitoClient, CitoError

GAPS = """
SELECT DISTINCT mo.matchid, mo.date, coalesce(p.lines,0) AS waiting
FROM match_overview mo JOIN match_maps mm USING(matchid)
LEFT JOIN (SELECT matchid,count(*) AS lines FROM prop_grades
           WHERE market='headshots' AND status='pending' GROUP BY matchid) p USING(matchid)
WHERE mo.date >= current_date - 21 AND mo.source='hltv' AND mm.mapstatsid IS NOT NULL
  AND NOT EXISTS (SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid)
"""
DUE = """
 AND p.lines > 0
 AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='hs-check:'||mo.matchid
                 AND s.updated_at > now()-interval '48 hours')
 ORDER BY waiting DESC, mo.date DESC, mo.matchid DESC LIMIT 10
"""


def verified(mid, number, rows, expected):
    """Require the exact ten (player, team, kills) triples from this played map."""
    match = f"cs2-match-{mid}"
    key = f"{match}-map-{number}"
    roster = {f"cs2-player-{pid}": (pid, f"cs2-team-{tid}", k) for pid, tid, k in expected}
    if len(roster) != 10 or len(expected) != 10 or not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if row.get("mapId") != key:
            continue
        player = roster.pop(row.get("playerId"), None)
        hs, k = row.get("headshots"), row.get("kills")
        if (not player or row.get("matchId") != match or row.get("teamId") != player[1]
                or type(k) is not int or k != player[2] or type(hs) is not int or not 0 <= hs <= k):
            return []
        result.append((player[0], k, hs))
    return result if not roster and any(hs for _, _, hs in result) else []


def recover(db, mid, rows, dry=False):
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT number,mapid,mapstatsid FROM match_maps mm WHERE matchid=%s
                       AND mapstatsid IS NOT NULL AND NOT EXISTS
                       (SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid) FOR SHARE""", (mid,))
        for number, mapid, sid in cur.fetchall():
            cur.execute("""SELECT playerid,teamid,k FROM player_stats
                           WHERE matchid=%s AND mapid=%s AND sideid=0 FOR SHARE""", (mid,mapid))
            hits = verified(mid, number, rows, cur.fetchall())
            print("HS",mid,number,sid,"verified",len(hits),flush=True)
            if not hits or dry:
                continue
            execute_values(cur, """INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs)
                           VALUES %s ON CONFLICT DO NOTHING""", [(sid,mid,*hit) for hit in hits])
            if cur.rowcount != len(hits):
                raise RuntimeError("concurrent scoreboard write, rolling back series")
            cur.execute("""INSERT INTO scraper_state(key,value) VALUES (%s,%s)
                           ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()""",
                        (f"hs-import:{sid}",json.dumps(dict(source="cito",matchid=mid,number=number,rows=hits))))


def main():
    dry = os.getenv("HS_WRITE") != "1"
    db = Database(parse_dsn(os.environ["HLTV_DB_DSN"]), waits=())
    client = CitoClient.from_env(reserve=60)
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS+DUE)
        due = cur.fetchall()
        cur.execute("""SELECT count(*) FROM scraper_state WHERE key LIKE 'hs-check:%%'
                       AND updated_at > now()-interval '24 hours'""")
        due = due[:max(0, 10-cur.fetchone()[0])]
    if client:
        for idx,(mid,_,_) in enumerate(due):
            if not client.has_budget:
                break
            if idx:
                time.sleep(6.2)
            try:
                rows = client.get(f"/cs2/matches/cs2-match-{mid}/player-stats")
            except CitoError:
                print("::warning::Cito unavailable, deferring to next scan")
                break
            recover(db,mid,rows,dry)
            if not dry:
                db.set_state(f"hs-check:{mid}", "checked")
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS+" AND mo.date < current_date")
        gaps = cur.fetchall()
    print("HS older series still incomplete",len(gaps),"dry run",dry)
    if gaps and not dry:
        with open("hs-gap.md","w") as f:
            print("Missing player headshots for completed series. Retries continue automatically.",file=f)
            for mid,day,n in sorted(gaps):
                print(f"* {day} match {mid}, {n} pending headshot offers at last grading",file=f)


if __name__ == "__main__":
    main()

