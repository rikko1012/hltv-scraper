-- Average rating of a player. Params: playerid, mapid, sideid, start_date, months
SELECT p.name,
       round(avg(ps.rating)::numeric, 3) AS avg_rating,
       count(ps.rating)                  AS n_games
FROM player_stats ps
JOIN players p          ON p.playerid = ps.playerid
JOIN match_overview mo  ON mo.matchid = ps.matchid
WHERE ps.playerid = %(playerid)s
  AND ps.mapid = %(mapid)s
  AND ps.sideid = %(sideid)s
  AND mo.date BETWEEN %(start_date)s::date - make_interval(months => %(months)s) AND %(start_date)s::date
GROUP BY p.name;
