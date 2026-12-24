"""Recover missing HS from current Cito map scoreboards. Never mark an HLTV page read."""
import json
import os
import time

from psycopg2.extras import execute_values
from psycopg2.extensions import parse_dsn

from hltv_scraper.db import Database
from hltv_scraper.parsers.common import map_key
from hltv_scraper.sources.cito import CitoClient, CitoError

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


def recover(db, mid, rows, detail, dry=True):
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT number,mapid,mapstatsid FROM match_maps mm WHERE matchid=%s
                       AND mapstatsid IS NOT NULL AND NOT EXISTS
                       (SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid) FOR SHARE""", (mid,))
        for number, mapid, sid in cur.fetchall():
            cur.execute("""SELECT playerid,teamid,k FROM player_stats
                           WHERE matchid=%s AND mapid=%s AND sideid=0 FOR SHARE""", (mid,mapid))
            hits = verified(mid, number, rows, cur.fetchall())
            if hits:
                cur.execute("SELECT name FROM maps WHERE mapid=%s", (mapid,))
                name = cur.fetchone()[0]
                maps = [m for m in detail.get("maps",[]) if m.get("id")==f"cs2-match-{mid}-map-{number}"]
                if (len(maps)!=1 or maps[0].get("isForfeit") or
                        map_key(maps[0].get("mapNameCanonical") or maps[0].get("mapName") or "") != map_key(name)):
                    print("MAP mismatch",mid,number)
                    continue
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
    db = Database({"dsn":os.environ["HLTV_DB_DSN"]}, waits=())
    client = CitoClient.from_env(reserve=80)
    assert client
    with db.con,db.con.cursor() as cur:
        cur.execute(GAPS+" AND p.lines>0 ORDER BY waiting DESC")
        due = cur.fetchall()
    scope={2401112,2401418,2401425,2401111,2401113,2401114,2401412,2401417,2401424,2401413}
    for mid, date, n in due:
        if mid not in scope or not "2026-12-21" <= date.isoformat() <= "2026-12-24":
            continue
        rows=client.get(f"/cs2/matches/cs2-match-{mid}/player-stats")
        if not isinstance(rows,list) or not any(type(row.get("headshots")) is int for row in rows):
            print("NO DATA",mid,flush=True)
        else:
            time.sleep(6.3)
            detail=client.get(f"/cs2/matches/cs2-match-{mid}")
            if detail and detail.get("id")==f"cs2-match-{mid}":
                recover(db,mid,rows,detail,dry=os.environ.get("RECONCILE")!="verified-only")
            else:
                print("missing match id",mid)
        time.sleep(6.3)
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT count(*) FROM scraper_state WHERE key LIKE 'hs-import:%'")
        print("SAVED",cur.fetchone()[0])

if __name__=="__main__":
    main()

