"""Reconcile HLTV series even when a scheduled match vanishes between scans.

Only an official HLTV listing creates a fixture. Keep an explicit default
separate from a missing result. Never settle from a lone team name, a missing
page, a series score of 1-0 or a nonfinal API response.
"""
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from psycopg2.extras import execute_values

from .hs_coverage import flag_regrade
from .models import Result
from .props.grade import fixture_pair as pair
from .sources.cito import CitoClient, CitoError, embedded_stats, to_match
from .validate import ERROR, RETRY, validate_match

log = logging.getLogger(__name__)


def official_url(mid, url):
    return bool(re.fullmatch(r"https://www\.hltv\.org/matches/" + str(mid) + r"/[a-z0-9-]+", url or "", re.I))


def remember(db, matches):
    # Live rows can omit or revise their kickoff. Keep the verified pregame
    # time whenever possible. A new team or rescheduled match resets evidence.
    rows, live = {}, []
    for m in matches:
        if m.live:
            live.append(m.match_id)
        a, b = pair(m.team1, m.team2)
        if (not a or a == b or a in ("tba", "tbd") or b in ("tba", "tbd")
                or not m.time or m.time.tzinfo is None or not official_url(m.match_id, m.url)):
            continue
        rows[m.match_id] = (m.match_id, m.time, m.team1, m.team2, m.url, m.event or "", m.format or "", m.live)
    with db.con, db.con.cursor() as cur:
        if rows:
            execute_values(cur, """
                INSERT INTO hs_fixtures AS f(matchid,starts,team1,team2,url,event,format,live_at)
                VALUES %s ON CONFLICT (matchid) DO UPDATE SET
                    starts=EXCLUDED.starts, team1=EXCLUDED.team1, team2=EXCLUDED.team2,
                    url=EXCLUDED.url, event=EXCLUDED.event, format=EXCLUDED.format,
                    seen_at=now(), live_at=NULL, default_at=NULL, checked_at=NULL, confirmed=NULL
                WHERE EXCLUDED.live_at IS NULL AND
                      (f.starts,f.team1,f.team2,f.url,f.event,f.format) IS DISTINCT FROM
                      (EXCLUDED.starts,EXCLUDED.team1,EXCLUDED.team2,EXCLUDED.url,EXCLUDED.event,EXCLUDED.format)
                """, [rows[k] for k in sorted(rows)],
                template="(%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN now() END)")
        if live:
            cur.execute("""UPDATE hs_fixtures SET live_at=now(),seen_at=now(),confirmed=NULL,default_at=NULL
                           WHERE matchid=ANY(%s)""", (live,))
            if cur.rowcount:
                log.debug("Observed %s live fixtures", cur.rowcount)


def mark_defaults(db, results):
    ids = sorted({r.match_id for r in results if (r.format or "").lower() == "def"
                  and sorted((r.score1, r.score2)) == [0, 1]})
    if ids:
        with db.con, db.con.cursor() as cur:
            cur.execute("""UPDATE hs_fixtures SET default_at=now(),checked_at=NULL
                           WHERE matchid=ANY(%s) AND default_at IS NULL AND live_at IS NULL""", (ids,))


def resume_live(db):
    """Short GitHub workers have no shared memory of the previous live list."""
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT matchid,team1,team2,event,url,format FROM hs_fixtures f
            WHERE live_at BETWEEN now()-interval '2 days' AND now()-interval '10 minutes'
              AND default_at IS NULL AND confirmed IS NULL
              AND NOT EXISTS(SELECT FROM upcoming_matches u WHERE u.matchid=f.matchid)
              AND NOT EXISTS(SELECT FROM scrape_queue q WHERE q.matchid=f.matchid)
              AND NOT EXISTS(SELECT FROM match_overview m WHERE m.matchid=f.matchid)
            ORDER BY live_at DESC LIMIT 40""")
        rows = cur.fetchall()
    return db.enqueue([Result(mid, a, 0, b, 0, event, url, fmt)
                       for mid, a, b, event, url, fmt in rows if official_url(mid, url)])


@dataclass(frozen=True)
class Fixture:
    mid: int
    start: datetime
    a: str
    b: str
    url: str
    event: str
    fmt: str
    defaulted: bool

    @property
    def key(self):
        return (self.start, *pair(self.a, self.b))


def due(db):
    """Exactly one scheduled ID with both teams and a matching book kickoff."""
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT DISTINCT start_time,team,opponent FROM prop_grades
             WHERE market='headshots' AND status IN ('pending','no_match') AND matchid IS NULL
             AND start_time BETWEEN now()-interval '29 days' AND now()-interval '3 hours'""")
        offers = {(dt, *pair(a, b)) for dt, a, b in cur.fetchall()}
        if not offers:
            return []
        cur.execute("""SELECT f.matchid,starts,team1,team2,url,event,format,default_at IS NOT NULL,
            (confirmed IS NULL AND (checked_at IS NULL OR checked_at < now()-interval '6 hours')
               AND NOT EXISTS (SELECT FROM match_overview m WHERE m.matchid=f.matchid)
               AND NOT EXISTS (SELECT FROM upcoming_matches u WHERE u.matchid=f.matchid))
            FROM hs_fixtures f WHERE starts=ANY(%s) ORDER BY starts DESC,f.matchid""",
                    (list({dt for dt, _, _ in offers}),))
        seen = {}
        for *cols, ready in cur.fetchall():
            f = Fixture(*cols)
            if f.key in offers:
                seen[f.key] = f if ready and f.key not in seen and official_url(f.mid, f.url) else None
    return [f for f in seen.values() if f is not None][:10]


def same_series(f, detail):
    if not isinstance(detail, dict) or detail.get("id") != f"cs2-match-{f.mid}" or detail.get("status") != "completed":
        return False
    try:
        start = datetime.fromisoformat(str(detail["startsAt"]).replace("Z", "+00:00"))
        return (start.tzinfo is not None and abs(start-f.start) < timedelta(hours=6)
                and pair(detail["team1Name"], detail["team2Name"]) == f.key[1:])
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


def preplay_default(f, detail):
    """Require a scheduled ID, HLTV def marker AND independently recorded zero rounds."""
    if (not f.defaulted or not same_series(f, detail) or detail.get("isForfeit") is not True
            or detail.get("resultType") != "forfeit" or detail.get("playerStats")
            or (detail.get("team1Score"), detail.get("team2Score")) not in ((0, 1), (1, 0))):
        return False
    maps = detail.get("maps")
    if not isinstance(maps, list) or not 1 <= len(maps) <= 5:
        return False
    for n, m in enumerate(maps, start=1):
        if (not isinstance(m, dict) or m.get("id") != f"cs2-match-{f.mid}-map-{n}"
                or m.get("matchId") != detail["id"] or m.get("mapNumber") != n
                or m.get("playerStats") != [] or m.get("statsEligible") is not False
                or m.get("team1Score") is not None or m.get("team2Score") is not None):
            return False
        if n == 1:
            if (m.get("resultType") != "forfeit" or m.get("forfeitStage") != "before_start"
                    or m.get("isForfeit") is not True or m.get("status") != "completed"
                    or type(m.get("roundsPlayed")) is not int or m["roundsPlayed"] != 0):
                return False
        elif (m.get("resultType") != "not_played" or m.get("status") != "map_not_played"
              or m.get("isForfeit") is not False or m.get("roundsPlayed") is not None):
            return False
    return True


def confirm(db, f, detail):
    if not preplay_default(f, detail):
        return False
    evidence = {"match":detail["id"], "type":"before_start", "rounds":0,
                "maps":[m["id"] for m in detail["maps"]], "startsAt":detail["startsAt"]}
    with db.con, db.con.cursor() as cur:
        cur.execute("""UPDATE hs_fixtures SET confirmed=%s,checked_at=now()
            WHERE matchid=%s AND starts=%s AND team1=%s AND team2=%s AND default_at IS NOT NULL
              AND live_at IS NULL AND confirmed IS NULL
              AND NOT EXISTS(SELECT FROM match_overview WHERE matchid=%s)
              AND NOT EXISTS(SELECT FROM upcoming_matches WHERE matchid=%s)""",
                    (json.dumps(evidence), f.mid, f.start, f.a, f.b, f.mid, f.mid))
        if not cur.rowcount:
            return False
        flag_regrade(cur)
    return True


def confirmed_walkovers(db):
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT starts,team1,team2,matchid,
                (confirmed IS NOT NULL AND default_at IS NOT NULL AND live_at IS NULL
                AND confirmed->>'type'='before_start' AND confirmed->>'rounds'='0'
                AND confirmed->>'match'='cs2-match-'||matchid
                AND NOT EXISTS(SELECT FROM match_overview WHERE matchid=f.matchid)
                AND NOT EXISTS(SELECT FROM upcoming_matches WHERE matchid=f.matchid))
              FROM hs_fixtures f
              WHERE starts IN (SELECT starts FROM hs_fixtures WHERE confirmed IS NOT NULL)""")
        matches = {}
        for dt, a, b, mid, verified in cur.fetchall():
            key = (dt, *pair(a, b))
            matches[key] = mid if verified and key not in matches else None
        return {key: mid for key, mid in matches.items() if mid}


def recover_missing(db, dry, client=None):
    """One budgeted batch only when the whole series is missing after kickoff."""
    waiting = due(db)
    if not waiting:
        return
    client = client or CitoClient.from_env(reserve=80)
    budget_key = "hs-api-budget:" + time.strftime("%Y-%m", time.gmtime())
    if not client or not client.has_budget or int(db.get_state(budget_key) or 1000) <= client.reserve:
        print("::warning::Series still missing. Backup unavailable or monthly allowance reserved.")
        return
    try:
        batch = client.scoreboards([f.mid for f in waiting])
    except CitoError:
        print("::warning::Could not verify missing series against feed")
        return
    finally:
        if not dry and client.monthly_remaining is not None:
            db.set_state(budget_key, str(client.monthly_remaining))
    for f in waiting:
        d = batch.get(f.mid)
        if not same_series(f, d):
            print("No completed matching series", f.mid)
        elif f.defaulted:
            if not dry and confirm(db, f, d):
                print("Confirmed zero-round walkover", f.mid)
                Path("hs-updated").touch()
        elif d.get("resultType") == "played" and d.get("isForfeit") is False:
            try:
                match = to_match(d, embedded_stats(d))
                if (match.match_id != f.mid or not match.maps or not all(m.feed_headshots for m in match.maps)
                        or any(i.severity in (RETRY, ERROR) for i in validate_match(match, today=datetime.now(timezone.utc).date()))):
                    raise ValueError("Incomplete map data")
            except (CitoError, KeyError, TypeError, ValueError, AttributeError):
                print("Confirmed series, awaiting complete map data", f.mid)
                match = None
            if not dry:
                # Use the existing primary queue even if the backup has no HS.
                db.enqueue([Result(f.mid, f.a, 0, f.b, 0, f.event, f.url, f.fmt)])
                if match is not None:
                    db.save_match(match, issues=validate_match(match), source="cito")
                    if db.match_source(f.mid) == "cito":
                        Path("hs-updated").touch()
                        print("Stored complete series pending primary result", f.mid)
        if not dry:
            with db.con, db.con.cursor() as cur:
                cur.execute("UPDATE hs_fixtures SET checked_at=now() WHERE matchid=%s AND starts=%s",
                            (f.mid, f.start))
