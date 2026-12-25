"""Recovery from the existing match API when primary map pages and demos lack HS."""
import json
import os
import time
from pathlib import Path

from psycopg2.extras import execute_values

from .parsers.common import map_key
from .hs_coverage import flag_regrade
from .sources.cito import CitoClient, CitoError, completed_map, embedded_stats


def verified(mid, number, name, detail, rows, expected):
    key = f"cs2-match-{mid}"
    mk = f"{key}-map-{number}"
    if (not isinstance(detail, dict) or detail.get("id") != key
            or detail.get("status", "completed") != "completed" or not isinstance(rows, list)):
        return []
    played = [m for m in detail.get("maps") or [] if m.get("id") == mk]
    if len(played) != 1 or not completed_map(played[0], mid, number):
        return []
    if map_key(played[0].get("mapNameCanonical") or played[0].get("mapName") or "") != map_key(name):
        return []
    roster = {f"cs2-player-{pid}": (pid, f"cs2-team-{tid}", k) for pid, tid, k in expected}
    teams = [e[1] for e in expected]
    if (len(roster) != 10 or len(expected) != 10 or len(set(teams)) != 2
            or any(teams.count(t) != 5 for t in set(teams))):
        return []
    hits = []
    for r in rows:
        if r.get("mapId") != mk:
            continue
        p = roster.pop(r.get("playerId"), None)
        hs, k = r.get("headshots"), r.get("kills")
        if (not p or r.get("matchId") != key or r.get("teamId") != p[1] or type(k) is not int or k != p[2]
                or r.get("statsEligible") is False or r.get("isForfeit")
                or type(hs) is not int or not 0 <= hs <= k):
            return []
        hits.append((p[0], k, hs))
    return hits if not roster and any(h for _, _, h in hits) else []


def apply(db, mid, detail, rows, dry=True):
    saved = matched = 0
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT mm.number,mm.mapid,mm.mapstatsid,m.name FROM match_maps mm JOIN maps m USING(mapid)
                       JOIN match_overview mo USING(matchid) WHERE mm.matchid=%s AND mo.source IN ('hltv','cito')
                       FOR SHARE OF mm""", (mid,))
        for number, mapid, sid, name in cur.fetchall():
            cur.execute("""SELECT playerid,teamid,k FROM player_stats
                           WHERE matchid=%s AND mapid=%s AND sideid=0 FOR SHARE""", (mid, mapid))
            roster = cur.fetchall()
            hits = verified(mid, number, name, detail, rows, roster)
            if not hits:
                continue
            if sid is None:
                teams = {pid: tid for pid,tid,_ in roster}
                written, known = db.store_feed_hs(cur, mid, number, mapid,
                    [(pid,teams[pid],k,hs) for pid,k,hs in hits], dry)
                saved += written
                matched += known
                continue
            cur.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s FOR SHARE", (sid,))
            existing = set(cur.fetchall())
            complete = {(mid, *hit) for hit in hits}
            if existing - complete:
                raise ValueError(f"Conflicting scoreboard for {sid}")
            matched += len(existing)
            missing = complete - existing
            if dry or not missing:
                continue
            execute_values(cur, "INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs) VALUES %s",
                           [(sid, *r) for r in missing])
            cur.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s", (sid,))
            if set(cur.fetchall()) != complete:
                raise RuntimeError("HS readback failed")
            cur.execute("""INSERT INTO scraper_state(key,value) VALUES (%s,%s)
                           ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()""",
                        (f"hs-api:{sid}", json.dumps(dict(source="cito", matchid=mid, number=number, added=sorted(missing)))))
            saved += len(missing)
        if saved:
            flag_regrade(cur)
    return saved, matched


def _save_available(db, mid, detail, rows, dry):
    if not isinstance(rows, list) or not any(isinstance(r, dict) and type(r.get("headshots")) is int for r in rows):
        return 0
    saved, matched = apply(db, mid, detail, rows, dry)
    print("Backup HS", mid, "saved", saved, "matched existing", matched)
    if saved:
        Path("hs-updated").touch()
    return saved


def recover_api(db, gaps, dry, client=None, sleep=time.sleep):
    with db.con, db.con.cursor() as cur:
        cur.execute(gaps + " LIMIT 1")
        if not cur.fetchone():
            return
    client = client or CitoClient.from_env(reserve=80)
    if not client:
        print("::warning::No backup feed configured")
        return
    # Separate retries from the demo cooldown. Keep capacity for regular match collection.
    with db.con, db.con.cursor() as cur:
        cur.execute(gaps + """
          AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='hs-api-check:'||mo.matchid
                          AND s.updated_at > now() - CASE WHEN p.lines > 0
                     THEN interval '60 minutes' ELSE interval '12 hours' END)
          -- The configured plan includes 30 days. Keep an older pending match
          -- from failing an entire fresh batch. Archive recovery has no cutoff.
          AND mo.date >= current_date-29
          ORDER BY waiting DESC, mo.date DESC, mo.matchid DESC LIMIT 10""")
        due = cur.fetchall()
    reset = time.strftime("%Y-%m", time.gmtime())
    budget_key = "hs-api-budget:" + reset
    previous = db.get_state(budget_key)
    if previous and int(previous) <= client.reserve:
        print("::warning::Monthly backup allowance reserved for regular collection")
        return
    batch = None
    if len(due) > 1 and client.has_budget:
        try:
            batch = client.scoreboards([mid for mid, _, _ in due])
        except CitoError as exc:
            if exc.status not in (400, 404, 405):
                print("::warning::Scoreboard batch unavailable or invalid, deferring the request")
                return
            sleep(6.3)
        finally:
            if not dry and client.monthly_remaining is not None:
                db.set_state(budget_key, str(client.monthly_remaining))
    secondary_ok = True
    for idx, (mid, _, waiting) in enumerate(due):
        if batch is None and not client.has_budget:
            break
        outcome = "checked"
        try:
            if idx and batch is None:
                sleep(6.3)
            path = f"/cs2/matches/cs2-match-{mid}"
            if batch is not None and mid not in batch:
                raise CitoError("Not listed in batch", status=404)
            detail = client.get(path) if batch is None else batch[mid]
            if not isinstance(detail, dict) or detail.get("id") != f"cs2-match-{mid}":
                raise ValueError("Wrong match ID")
            rows = embedded_stats(detail)
            if rows is None:
                # One incomplete map does not invalidate other complete, independently
                # matched maps. Save those before asking for a second response.
                partial = [r for m in detail.get("maps") or []
                           for r in (embedded_stats({"id":detail["id"], "maps":[m]}) or [])]
                _save_available(db, mid, detail, partial, dry)
                with db.con, db.con.cursor() as cur:
                    cur.execute(gaps + " AND mo.matchid=%s LIMIT 1", (mid,))
                    missing = cur.fetchone()
                # Background maps without offers are checked in the next batch.
                # Never spend the whole allowance on individual follow-ups.
                if missing and client.has_budget and secondary_ok and (batch is None or waiting):
                    sleep(6.3)
                    rows = client.get(path + "/player-stats")
            _save_available(db, mid, detail, rows, dry)
        except CitoError as exc:
            if exc.status in (404, 410):
                outcome = "not listed"
                print("Match not available on backup feed", mid)
            else:
                print("::warning::Backup feed unavailable or quota reserved")
                if batch is None:
                    break
                # Finish checking every match already returned, with no more calls.
                secondary_ok = False
                continue
        except (ValueError, TypeError, AttributeError):
            outcome = "rejected"
            print("::warning::Rejected inconsistent backup data for", mid)
        finally:
            if not dry and client.monthly_remaining is not None:
                db.set_state(budget_key, str(client.monthly_remaining))
        if not dry:
            db.set_state(f"hs-api-check:{mid}", outcome)


if __name__ == "__main__":
    from .hs_recovery import Database, GAPS, report
    dry = os.getenv("HS_WRITE") != "1"
    db = Database({"dsn": os.environ["HLTV_DB_DSN"]}, waits=())
    db.init_schema()
    try:
        recover_api(db, GAPS, dry)
        from .hs_fixtures import recover_missing
        recover_missing(db, dry)
    finally:
        report(db, dry)
    Path("hs-checked").touch()
