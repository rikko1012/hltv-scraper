"""Promote a quick book scan to grading when a formerly missing map has arrived."""
import os

import psycopg2

READY = """
SELECT EXISTS (
    SELECT 1 FROM prop_grades p
    JOIN match_maps mm ON mm.matchid=p.matchid
      AND p.note='headshots for map ' || mm.number || ' not scraped yet'
    WHERE p.market='headshots' AND p.status='pending'
      AND mm.mapstatsid IS NOT NULL
      AND (SELECT count(*) FROM map_headshots h
           WHERE h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid)=10
      AND NOT EXISTS (
          SELECT FROM player_stats ps WHERE ps.matchid=p.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
          AND NOT EXISTS (SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid
                          AND h.playerid=ps.playerid AND h.k=ps.k AND h.hs BETWEEN 0 AND ps.k)
      )
)
"""

if __name__ == "__main__":
    with psycopg2.connect(os.environ["EXTERNAL_DSN"], connect_timeout=5) as con, con.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='5s'")
        cur.execute(READY)
        if cur.fetchone()[0]:
            print("New headshot results available for pending grades")
            with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                print("ready=true", file=out)
