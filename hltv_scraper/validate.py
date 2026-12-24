"""Sanity checks for scraped data.

``validate_match`` runs on every parsed match before it is stored.
``health_check`` scans the whole database for anything out of place.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from .hs_coverage import MISSING_COUNT
from .models import Match

# Severity levels:
#   retry - data not complete yet (HLTV publishes stats after the match); re-scrape later
#   error - data is inconsistent; stored, but flagged
#   warn  - unusual but possible (forfeited map, stand-in, ...)
RETRY, ERROR, WARN = "retry", "error", "warn"

# ERROR = physically impossible values only. Single CT/T halves cover a handful of rounds, so their
# stats swing wildly (rating 7.89 and round swing +112.25 % on a one-round T half: Vitality vs OG,
# Mirage, 2024-01-22; rating 10.29 on a one-round CT half with 4 kills: NRG vs SKDC, Mirage,
# 2025-10-25) - the error bounds are deliberately loose, and "unusual" is only judged on full-map
# totals, as a warning.
STAT_RANGES = {                  # impossible outside these, any side
    "rating": (0.0, 20.0),
    "adr": (0.0, 1000.0),
    "eadr": (0.0, 1000.0),
    "kast": (0.0, 100.0),
    "ekast": (0.0, 200.0),       # eco-adjusted KAST legitimately exceeds 100 %
    "round_swing": (-1000.0, 1000.0),
}
UNUSUAL_MAP_TOTALS = {           # possible but worth a look, full-map totals only -> warning
    "rating": (0.0, 5.0),
    "adr": (0.0, 250.0),
    "round_swing": (-40.0, 40.0),
}


@dataclass(frozen=True)
class Issue:
    severity: str
    code: str
    message: str


def validate_match(match: Match, today: date | None = None) -> list[Issue]:
    issues: list[Issue] = []
    team_ids = {match.team1.team_id, match.team2.team_id}
    maps = sorted({s.map for s in match.scores if s.map != "All"})

    if today and match.date > today + timedelta(days=1):
        issues.append(Issue(ERROR, "future_date", f"match date {match.date} is in the future"))

    series = {s.team_id: s.score for s in match.scores if s.map == "All" and s.side == "total"}
    if set(series) != team_ids:
        issues.append(Issue(ERROR, "no_series_score", "series score missing for a team"))

    # -- round scores per map ---------------------------------------------
    by_map: dict[str, dict[tuple[int, str], int]] = defaultdict(dict)
    for s in match.scores:
        if s.map != "All":
            by_map[s.map][(s.team_id, s.side)] = s.score
    map_wins = defaultdict(int)
    for name, rows in by_map.items():
        totals = {t: rows.get((t, "total")) for t in team_ids}
        if None in totals.values():
            issues.append(Issue(ERROR, "no_map_total", f"{name}: total rounds missing"))
            continue
        for t in team_ids:
            halves = rows.get((t, "ct"), 0) + rows.get((t, "t"), 0)
            if halves > totals[t]:
                issues.append(Issue(ERROR, "halves_exceed_total",
                                    f"{name}: team {t} halves {halves} > total {totals[t]}"))
        high, low = max(totals.values()), min(totals.values())
        if high < 13 or high == low:
            issues.append(Issue(WARN, "unfinished_map", f"{name}: {high}-{low} is not a finished map"))
        else:
            map_wins[max(totals, key=totals.get)] += 1

    if maps and series and set(series) == team_ids and map_wins:
        # Best-of-one series scores are shown as rounds, so compare only multi-map series. Forfeited
        # maps ("Default") count in the series score but have no map row.
        wins = {t: map_wins.get(t, 0) for t in team_ids}
        explained = (all(wins[t] <= series[t] for t in team_ids)
                     and sum(series.values()) - sum(wins.values()) == match.forfeited_maps)
        if max(series.values()) <= 5 and not explained:
            issues.append(Issue(WARN, "series_mismatch",
                                f"series score {series} does not match map wins {dict(map_wins)}"
                                f"{f' + {match.forfeited_maps} forfeited' if match.forfeited_maps else ''}"))

    # -- player statistics --------------------------------------------------
    if maps and not match.player_stats:
        issues.append(Issue(RETRY, "no_player_stats", "maps were played but no player statistics are published yet"))
        return issues

    stat_maps = {s.map for s in match.player_stats}
    missing = [m for m in maps if m not in stat_maps]
    if missing:
        issues.append(Issue(RETRY, "maps_without_stats", f"no statistics for {', '.join(missing)}"))

    players = defaultdict(set)
    for s in match.player_stats:
        players[(s.map, s.side, s.team_id)].add(s.player_id)
        if s.team_id not in team_ids:
            issues.append(Issue(ERROR, "unknown_team", f"player {s.player_id} listed for team {s.team_id}"))
        if s.rating is None or s.k is None or s.d is None:
            issues.append(Issue(ERROR, "missing_values", f"player {s.player_id} {s.map}/{s.side}: k, d or rating missing"))
        for field, (low, high) in STAT_RANGES.items():
            value = getattr(s, field)
            if value is not None and not low <= value <= high:
                issues.append(Issue(ERROR, "stat_out_of_range",
                                    f"player {s.player_id} {s.map}/{s.side}: {field}={value}"))
        if s.side == "total" and s.map != "All":
            for field, (low, high) in UNUSUAL_MAP_TOTALS.items():
                value = getattr(s, field)
                if value is not None and not low <= value <= high:
                    issues.append(Issue(WARN, "unusual_stat", f"player {s.player_id} {s.map}: {field}={value}"))
    for (map_name, side, team), ids in sorted(players.items()):
        # Series totals ("All") can list 6+ players when a team substitutes between maps.
        if map_name != "All" and len(ids) != 5:
            issues.append(Issue(WARN, "player_count", f"{map_name}/{side}: team {team} has {len(ids)} players"))

    # One issue per code and message is plenty.
    return list(dict.fromkeys(issues))


# -- database-wide health check ----------------------------------------------

HEALTH_CHECKS = [
    # (severity, code, description, SQL returning one number; > 0 means a problem)
    (ERROR, "stale_results",
     "newest stored match is more than 3 days old - is the scheduled update running?",
     "SELECT CASE WHEN max(date) < current_date - 3 THEN current_date - max(date) ELSE 0 END FROM match_overview"),
    (WARN, "stale_rankings", "newest rankings snapshot is more than 8 days old",
     "SELECT CASE WHEN max(date) < current_date - 8 THEN current_date - max(date) ELSE 0 END FROM team_rankings"),
    (ERROR, "matches_without_stats", "stored matches with map scores but no player statistics",
     "SELECT count(*) FROM match_overview mo WHERE EXISTS (SELECT 1 FROM matches m WHERE m.matchid = mo.matchid "
     "AND m.mapid <> 0) AND NOT EXISTS (SELECT 1 FROM player_stats ps WHERE ps.matchid = mo.matchid)"),
    (ERROR, "matches_without_series_score", "stored matches without a series score for both teams",
     "SELECT count(*) FROM match_overview mo WHERE (SELECT count(*) FROM matches m WHERE m.matchid = mo.matchid "
     "AND m.mapid = 0 AND m.sideid = 0) <> 2"),
    (ERROR, "gave_up", "matches that failed on every attempt (see `hltv-scraper queue --show-failed`)",
     "SELECT count(*) FROM scrape_queue WHERE status = 'failed' AND attempts >= %(max_attempts)s"),
    (WARN, "retrying", "matches failing and waiting for another attempt",
     "SELECT count(*) FROM scrape_queue WHERE status = 'failed' AND attempts < %(max_attempts)s"),
    (WARN, "stats_overdue", "finished matches whose statistics are still not published after 6 hours",
     "SELECT count(*) FROM scrape_queue WHERE status = 'waiting' AND found_at < now() - interval '6 hours'"),
    (ERROR, "rating_outliers", "player rows with an impossible rating (below 0 or above 20)",
     "SELECT count(*) FROM player_stats WHERE rating < 0 OR rating > 20"),
    (ERROR, "kast_outliers", "player rows with KAST outside 0-100 % (eKAST: 0-150 %)",
     "SELECT count(*) FROM player_stats WHERE kast < 0 OR kast > 100 OR ekast < 0 OR ekast > 150"),
    (ERROR, "data_errors", "stored matches with open error-level data issues (see data_issues)",
     "SELECT count(DISTINCT matchid) FROM data_issues WHERE severity = 'error'"),
    (WARN, "data_warnings", "stored matches with warnings (see data_issues)",
     "SELECT count(DISTINCT matchid) FROM data_issues WHERE severity = 'warn'"),
    (WARN, "outdated_parse", "matches extracted with an older parser version (fixed by `reparse`)",
     "SELECT count(*) FROM match_overview WHERE source = 'hltv' AND parser_version < %(parser_version)s"),
    (WARN, "fallback_data", "matches stored from the failsafe API, waiting to be replaced by HLTV data",
     "SELECT count(*) FROM match_overview WHERE source <> 'hltv'"),
    (WARN, "database_size", "database above the archive limit (12 GB): new map pages are no longer archived - "
                            "raise the disk size on Render, then HLTV_ARCHIVE_LIMIT_GB",
     "SELECT CASE WHEN pg_database_size(current_database()) > %(archive_limit)s THEN 1 ELSE 0 END"),
    (WARN, "rounds_not_matching_score", "maps whose stored round history does not add up to the map score",
     "SELECT count(*) FROM (SELECT mm.mapstatsid, sum(m.score) AS total FROM match_maps mm JOIN matches m "
     "ON m.matchid = mm.matchid AND m.mapid = mm.mapid AND m.sideid = 0 GROUP BY mm.mapstatsid) s "
     "JOIN (SELECT mapstatsid, count(*) AS n FROM map_rounds GROUP BY mapstatsid) r USING (mapstatsid) WHERE r.n <> s.total"),
    (WARN, "overtime_without_rounds", "overtime maps read by the current overview parser but without a round history",
     "SELECT count(*) FROM (SELECT mm.mapstatsid FROM match_maps mm JOIN matches m ON m.matchid = mm.matchid "
     "AND m.mapid = mm.mapid AND m.sideid = 0 GROUP BY mm.mapstatsid HAVING sum(m.score) > 24) ot "
     "JOIN mapstats_pages pg ON pg.mapstatsid = ot.mapstatsid AND pg.kind = 'overview' "
     "AND pg.parser_version >= %(overview_version)s "
     "WHERE NOT EXISTS (SELECT 1 FROM map_rounds r WHERE r.mapstatsid = ot.mapstatsid)"),
    (WARN, "map_chances_unreadable", "upcoming match pages whose veto simulation could not be loaded or read (last day)",
     "SELECT count(*) FROM map_chances_status WHERE last_error IS NOT NULL AND checked_at > now() - interval '1 day'"),
    (WARN, "map_chances_gone", "5+ upcoming match pages read in the last 6 hours and none had HLTV's veto simulation "
     "(HLTV may have removed or moved the Map chances box)",
     "SELECT CASE WHEN count(*) >= 5 AND NOT bool_or(found) THEN 1 ELSE 0 END FROM map_chances_status "
     "WHERE last_error IS NULL AND checked_at > now() - interval '6 hours'"),
    (WARN, "mapstats_refused", "maps with missing or conflicting headshots during a page refusal",
     "SELECT CASE WHEN EXISTS (SELECT FROM scraper_state WHERE key='refused:overview' "
     f"AND (value::json->>'refused')::int > 0) THEN {MISSING_COUNT} ELSE 0 END"),
    (WARN, "overview_unread", "unread HLTV map pages during a refusal, including separately recovered scores",
     "SELECT count(*) FROM match_maps mm WHERE mm.mapstatsid IS NOT NULL "
     "AND EXISTS (SELECT FROM scraper_state WHERE key='refused:overview' AND (value::json->>'refused')::int>0) "
     "AND NOT EXISTS (SELECT FROM mapstats_pages p WHERE p.mapstatsid=mm.mapstatsid "
     "AND p.matchid=mm.matchid AND p.kind='overview')"),
    (WARN, "weapons_refused", "times in a row HLTV refused a player's weapon page (same rule)",
     "SELECT coalesce(max((value::json->>'refused')::int), 0) FROM scraper_state WHERE key = 'refused:weapons'"),
    (WARN, "stale_upcoming", "upcoming schedule is more than a day old",
     "SELECT CASE WHEN max(scraped_at) < now() - interval '1 day' THEN 1 ELSE 0 END FROM upcoming_matches"),
]


def health_check(db, max_attempts: int = 5) -> list[dict]:
    from .parsers import MAPSTATS_VERSIONS, PARSER_VERSION

    from .db import ARCHIVE_LIMIT_BYTES

    params = {"max_attempts": max_attempts, "parser_version": PARSER_VERSION, "archive_limit": ARCHIVE_LIMIT_BYTES,
              "overview_version": MAPSTATS_VERSIONS["overview"]}
    report = []
    for severity, code, description, sql in HEALTH_CHECKS:
        with db.con.cursor() as cur:
            cur.execute(sql, params)
            value = cur.fetchone()[0] or 0
        db.con.commit()
        report.append({"severity": severity, "check": code, "count": int(value), "ok": value == 0,
                       "description": description})
    return report
