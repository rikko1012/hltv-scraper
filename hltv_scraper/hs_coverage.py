"""One definition of complete HS coverage on the maps still linked to a series.

Always bind by match + map + player. Old IDs are deliberately retained in the
archive. An official row with a conflicting kill total must cause a retry.
"""

# Across the archive, group one join instead of probing the whole roster for
# every map. A map with no player rows never appears in this result.
COMPLETE_MAPS = """
SELECT mm.matchid, mm.number, mm.mapstatsid
FROM match_maps mm
JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid
                         AND h.playerid=ps.playerid
WHERE mm.mapstatsid IS NOT NULL
GROUP BY mm.matchid, mm.number, mm.mapstatsid
HAVING bool_and(CASE WHEN h.playerid IS NOT NULL THEN
    (ps.k=h.k AND h.hs BETWEEN 0 AND ps.k) IS TRUE
    ELSE EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=mm.matchid
          AND f.number=mm.number AND f.mapid=mm.mapid AND f.playerid=ps.playerid
          AND f.teamid=ps.teamid AND f.k=ps.k AND f.hs BETWEEN 0 AND ps.k) END)
"""

MISSING_COUNT = f"""(SELECT count(*) FROM match_maps WHERE mapstatsid IS NOT NULL)
                      - (SELECT count(*) FROM ({COMPLETE_MAPS}) verified)"""

# Use the short per-map probe only on the recent / pending subset.
INCOMPLETE = """
(NOT EXISTS (SELECT FROM player_stats ps WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0)
    OR EXISTS (
      SELECT FROM player_stats ps
      LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=ps.matchid AND h.playerid=ps.playerid
      WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
        AND CASE WHEN h.playerid IS NOT NULL THEN (h.k=ps.k AND h.hs BETWEEN 0 AND ps.k) IS NOT TRUE
                 ELSE NOT EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=ps.matchid AND f.number=mm.number
                      AND f.mapid=ps.mapid AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
                      AND f.hs BETWEEN 0 AND ps.k) END))
"""
