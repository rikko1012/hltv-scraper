-- Win rate of a team on a map (mapid 0 = series), optionally against one opponent.
-- Params: teamid, mapid, opponentid (NULL for everyone), start_date, months
SELECT mp.name                                               AS map,
       count(*) FILTER (WHERE m.score > m2.score)            AS n_wins,
       count(*)                                              AS n_games,
       round(100.0 * count(*) FILTER (WHERE m.score > m2.score) / count(*), 1) AS win_prct
FROM matches m
JOIN matches m2         ON m2.matchid = m.matchid AND m2.teamid <> m.teamid
                       AND m2.mapid = m.mapid AND m2.sideid = m.sideid
JOIN maps mp            ON mp.mapid = m.mapid
JOIN match_overview mo  ON mo.matchid = m.matchid
WHERE m.teamid = %(teamid)s
  AND m.sideid = 0
  AND (%(mapid)s::int IS NULL OR m.mapid = %(mapid)s)
  AND (%(opponentid)s::int IS NULL OR m2.teamid = %(opponentid)s)
  AND mo.date BETWEEN %(start_date)s::date - make_interval(months => %(months)s) AND %(start_date)s::date
GROUP BY mp.mapid, mp.name
ORDER BY mp.mapid;
