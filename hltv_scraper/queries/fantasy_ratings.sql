-- Series-level rating of every player in a fantasy draft. Players without
-- games in the window are still listed (avg_rating NULL, n_games 0).
-- Params:
--   fantasyid, start_date, months
--   vs           only games against this team id (NULL = any opponent)
--   event_only   only games against other teams in the same fantasy
--   win          TRUE = won series only, FALSE = lost only, NULL = both
WITH fantasy_players AS (
    SELECT DISTINCT playerid FROM fantasies WHERE fantasyid = %(fantasyid)s
),
games AS (
    SELECT ps.playerid, ps.rating
    FROM player_stats ps
    JOIN match_overview mo ON mo.matchid = ps.matchid
    JOIN matches own       ON own.matchid = ps.matchid AND own.teamid = ps.teamid
                          AND own.mapid = 0 AND own.sideid = 0
    JOIN matches opp       ON opp.matchid = ps.matchid AND opp.teamid <> ps.teamid
                          AND opp.mapid = 0 AND opp.sideid = 0
    WHERE ps.playerid IN (SELECT playerid FROM fantasy_players)
      AND ps.mapid = 0
      AND ps.sideid = 0
      AND mo.date BETWEEN %(start_date)s::date - make_interval(months => %(months)s) AND %(start_date)s::date
      AND (%(vs)s::int IS NULL OR opp.teamid = %(vs)s)
      AND (NOT %(event_only)s OR opp.teamid IN (SELECT teamid FROM fantasies WHERE fantasyid = %(fantasyid)s))
      AND (%(win)s::boolean IS NULL OR (own.score > opp.score) = %(win)s)
)
SELECT fp.playerid,
       round(avg(g.rating)::numeric, 3)         AS avg_rating,
       round(stddev_pop(g.rating)::numeric, 3)  AS stddev_rating,
       count(g.rating)                          AS n_games
FROM fantasy_players fp
LEFT JOIN games g USING (playerid)
GROUP BY fp.playerid
ORDER BY fp.playerid;
