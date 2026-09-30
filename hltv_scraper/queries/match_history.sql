-- Results of one team, newest first. Params: teamid, mapid, sideid, start_date, months
SELECT m.matchid,
       mp.name   AS map,
       s.name    AS side,
       t1.name   AS team,
       m.score,
       t2.name   AS opponent,
       m2.score  AS score_opponent,
       mo.date,
       mo.event
FROM matches m
JOIN matches m2         ON m2.matchid = m.matchid AND m2.teamid <> m.teamid
                       AND m2.mapid = m.mapid AND m2.sideid = m.sideid
JOIN teams t1           ON t1.teamid = m.teamid
JOIN teams t2           ON t2.teamid = m2.teamid
JOIN maps mp            ON mp.mapid = m.mapid
JOIN sides s            ON s.sideid = m.sideid
JOIN match_overview mo  ON mo.matchid = m.matchid
WHERE m.teamid = %(teamid)s
  AND m.mapid = %(mapid)s
  AND m.sideid = %(sideid)s
  AND mo.date BETWEEN %(start_date)s::date - make_interval(months => %(months)s) AND %(start_date)s::date
ORDER BY mo.date DESC, m.matchid DESC;
