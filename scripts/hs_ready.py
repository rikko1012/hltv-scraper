"""Promote a quick book scan to grading when a formerly missing map has arrived."""
import os
import re

import psycopg2

READY = """
SELECT EXISTS (
    SELECT 1 FROM prop_grades p
    JOIN match_maps mm ON mm.matchid=p.matchid
      AND p.note='headshots for map ' || mm.number || ' not scraped yet'
    WHERE p.market='headshots' AND p.status='pending'
      AND (SELECT count(*)=10 AND count(DISTINCT ps.playerid)=10 AND
                  bool_and(coalesce(h.k=ps.k AND h.hs BETWEEN 0 AND ps.k, f.hs IS NOT NULL, false))
           FROM player_stats ps
           LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid AND h.playerid=ps.playerid
           LEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid
                AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
           WHERE ps.matchid=p.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
      )
)
"""

def check(cur):
    cur.execute("SELECT value FROM scraper_state WHERE key='hs:regrade'")
    marker = cur.fetchone()
    if marker and re.fullmatch("[a-f0-9]{32}", marker[0] or ""):
        return True, marker[0]
    cur.execute(READY)
    return cur.fetchone()[0], None


if __name__ == "__main__":
    with psycopg2.connect(os.environ["EXTERNAL_DSN"], connect_timeout=5) as con, con.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='5s'")
        ready, revision = check(cur)
        if ready:
            print("Fresh results require grading")
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                print("ready=true", file=out)
                if revision:
                    print("revision=" + revision, file=out)
