-- Per-player aggregates used for the weighted performance score.
-- Params: start_date, months, min_maps, teamids (array of team ids or NULL for all)
WITH maps_played AS (
    SELECT ps.playerid, ps.teamid, ps.matchid, ps.mapid, ps.k, ps.d, ps.rating, ps.adr, ps.kast,
           ps.roundswing, (own.score > opp.score) AS won
    FROM player_stats ps
    JOIN match_overview mo ON mo.matchid = ps.matchid
    JOIN matches own       ON own.matchid = ps.matchid AND own.teamid = ps.teamid
                          AND own.mapid = ps.mapid AND own.sideid = 0
    JOIN matches opp       ON opp.matchid = ps.matchid AND opp.teamid <> ps.teamid
                          AND opp.mapid = ps.mapid AND opp.sideid = 0
    WHERE ps.mapid <> 0
      AND ps.sideid = 0
      AND mo.date BETWEEN %(start_date)s::date - make_interval(months => %(months)s) AND %(start_date)s::date
      AND (%(teamids)s::int[] IS NULL OR ps.teamid = ANY(%(teamids)s::int[]))
)
SELECT p.playerid,
       p.name                                                   AS player,
       (SELECT t.name FROM maps_played x JOIN teams t USING (teamid) JOIN match_overview mo USING (matchid)
         WHERE x.playerid = p.playerid ORDER BY mo.date DESC LIMIT 1) AS team,
       count(*)                                                 AS maps_played,
       round(100.0 * avg(won::int), 1)                          AS winrate,
       round(sum(mp.k)::numeric / nullif(sum(mp.d), 0), 3)      AS kd_ratio,
       round(avg(mp.rating)::numeric, 3)                        AS rating,
       round(avg(mp.adr)::numeric, 1)                           AS adr,
       round(avg(mp.kast)::numeric, 1)                          AS kast,
       round(avg(mp.roundswing)::numeric, 2)                    AS round_swing
FROM maps_played mp
JOIN players p USING (playerid)
GROUP BY p.playerid, p.name
HAVING count(*) >= %(min_maps)s
ORDER BY rating DESC NULLS LAST;
