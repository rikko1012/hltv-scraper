"""One definition of complete HS coverage on the maps still linked to a series.

Always bind by match + map + player. Old IDs are deliberately retained in the
archive. An official row with a conflicting kill total must cause a retry.
"""

from uuid import uuid4

from .props.confirmed import REVIEWED_SUBS


def flag_regrade(cur, match_id=None):
    """Commit with the score. A superseded Actions run cannot lose a grade request.

    Routine historical reparses do not need fresh publication. A specific
    recovery (no date filter) always does. Only the exact revision that a
    completed grading run observed can be acknowledged by that run.
    """
    cur.execute("""INSERT INTO scraper_state(key,value)
                   SELECT 'hs:regrade',%s
                   WHERE %s::int IS NULL OR EXISTS (
                      SELECT FROM match_overview WHERE matchid=%s AND date>=current_date-2)
                   ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=clock_timestamp()""",
                (uuid4().hex, match_id, match_id))


# Match the grader's per-map substitution rules. Only checked-in integer IDs
# enter this SQL, never upstream strings. Exclude a missing sixth as well as
# a replacement for one of the signed players. The other side still needs five.
_SUBS = "\n".join(
    f"""WHEN mm.matchid={mid} AND mm.number={number} THEN
        count(*)={5 + len(ids)}
        AND count(*) FILTER (WHERE ps.teamid={team})={len(ids)}
        AND count(*) FILTER (WHERE ps.teamid={team}
            AND ps.playerid IN ({','.join(map(str, sorted(ids)))}))={len(ids)}"""
    for (mid, number, team), ids in REVIEWED_SUBS.items()
)

# For ten rows with two distinct team IDs, the sum is five times the
# sum of the distinct IDs exactly when both teams have five players.
_ROSTER = f"""
count(*)=count(DISTINCT ps.playerid) AND count(DISTINCT ps.teamid)=2
AND CASE {_SUBS}
    ELSE count(*)=10 AND sum(ps.teamid)=5*(CAST(min(ps.teamid) AS bigint)+max(ps.teamid)) END
"""

_SCORES = """
bool_and(CASE WHEN h.playerid IS NOT NULL THEN
    (ps.k=h.k AND h.hs BETWEEN 0 AND ps.k) IS TRUE
    ELSE EXISTS (SELECT 1 FROM feed_map_hs f WHERE f.matchid=mm.matchid
          AND f.number=mm.number AND f.mapid=mm.mapid AND f.playerid=ps.playerid
          AND f.teamid=ps.teamid AND f.k=ps.k AND f.hs BETWEEN 0 AND ps.k) END)
"""

# Keep historical 4v5 results in the archive. Build the small set of recent
# invalid roster keys once, with the date index. Both key columns are NOT NULL.
# Older maps explicitly targeted by a grading check still use INCOMPLETE.
COMPLETE_MAPS = f"""
SELECT mm.matchid, mm.number, mm.mapstatsid
FROM match_maps mm
JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid
                         AND h.playerid=ps.playerid
WHERE mm.mapstatsid IS NOT NULL
AND (mm.matchid,mm.number) NOT IN (
    SELECT mm.matchid,mm.number FROM match_maps mm
    JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
    WHERE mm.matchid IN (SELECT matchid FROM match_overview WHERE date>=current_date-21)
      AND mm.mapstatsid IS NOT NULL
    GROUP BY mm.matchid,mm.number HAVING NOT ({_ROSTER})
)
GROUP BY mm.matchid, mm.number, mm.mapstatsid
HAVING {_SCORES}
"""

MISSING_COUNT = f"""(SELECT count(*) FROM match_maps WHERE mapstatsid IS NOT NULL)
                      - (SELECT count(*) FROM ({COMPLETE_MAPS}) verified)"""

# Use the short per-map probe only on the recent / pending subset.
INCOMPLETE = f"""
NOT EXISTS (
    SELECT count(*) FROM player_stats ps
    LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=ps.matchid AND h.playerid=ps.playerid
    WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
    HAVING {_ROSTER} AND {_SCORES})
"""
