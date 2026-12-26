"""Recovery from the existing match API when primary map pages and demos lack HS."""
import json
import os
import re
import time
from collections import Counter
from pathlib import Path

from psycopg2.extras import execute_values

from .parsers.common import canonical_map_name, map_key
from .hs_coverage import flag_regrade
from .sources.cito import CitoClient, CitoError, completed_map, embedded_stats


def bind_steam_ids(mid, number, detail, rows, lineup, scores):
    """Resolve replay IDs against the official map only. Never save a global alias.

    Some replay scoreboards use Steam64 for all or part of the roster.
    Require the correct result for both sides, then an exact one-to-one match
    on team, nickname, kills and deaths. The usual HS checks still apply.
    """
    key = f"cs2-match-{mid}"
    mk = f"{key}-map-{number}"
    maps = [m for m in detail.get("maps") or [] if m.get("id") == mk]
    if (len(maps) != 1 or not completed_map(maps[0], mid, number)
            or detail.get("id") != key or detail.get("status") != "completed"
            or detail.get("isForfeit") or detail.get("statsEligible") is False):
        return []
    score_by_id = {f"cs2-team-{t}": s for t, s in scores}
    if len(score_by_id) != 2 or len(scores) != 2 or len(set(score_by_id.values())) != 2:
        return []
    host = [(detail.get(f"team{i}Id"), maps[0].get(f"team{i}Score")) for i in (1, 2)]
    if any(type(v) is not int or v < 0 for _, v in host) or dict(host) != score_by_id:
        return []
    if len(lineup) != 10 or len({p for p, *_ in lineup}) != 10:
        return []
    expected = {}
    for pid, team, k, d, nick in lineup:
        tid = f"cs2-team-{team}"
        if (tid not in score_by_id or not nick or type(k) is not int or type(d) is not int
                or not nick.strip() or (tid, nick.casefold()) in expected):
            return []
        expected[tid, nick.casefold()] = (pid, k, d)
    bound, ids = [], set()
    for row in rows:
        if row.get("mapId") != mk:
            continue
        raw, name = row.get("playerId"), row.get("playerName")
        if (not isinstance(raw, str) or raw in ids or not isinstance(name, str)
                or row.get("matchId") != key or row.get("isForfeit") or row.get("statsEligible") is False):
            return []
        ids.add(raw)
        person = expected.pop((row.get("teamId"), name.casefold()), None)
        if not person:
            return []
        pid, k, d = person
        if (type(row.get("kills")) is not int or row["kills"] != k
                or type(row.get("deaths")) is not int or row["deaths"] != d):
            return []
        if raw != f"cs2-player-{pid}":
            if not re.fullmatch(r"cs2-player-steam-7656119[0-9]{10}", raw):
                return []
            player = row.get("player")
            if (not isinstance(player, dict) or player.get("id") != raw
                    or str(player.get("nickname")).casefold() != name.casefold()):
                return []
        bound.append(dict(row, playerId=f"cs2-player-{pid}"))
    return bound if not expected else []


def verified(mid, number, name, detail, rows, expected):
    key = f"cs2-match-{mid}"
    mk = f"{key}-map-{number}"
    if (not isinstance(detail, dict) or detail.get("id") != key
            or detail.get("isForfeit") or detail.get("statsEligible") is False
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


def _rejection_counts(mid, number, name, detail, rows, roster, steam_unbound=False):
    """Explain a failed check on the rows already received. No scoring decisions here."""
    key = f"cs2-match-{mid}"
    mk = f"{key}-map-{number}"
    maps = detail.get("maps") or []
    if len(maps) > 12 or len(rows) > 120:
        return {"diagnostic_limit": 1}
    counts = Counter()
    if (detail.get("id") != key or detail.get("isForfeit") or detail.get("statsEligible") is False
            or detail.get("status", "completed") != "completed"):
        counts["match_ineligible"] = 1
    played = [m for m in maps if m.get("id") == mk]
    if len(played) != 1:
        counts["duplicate_map" if played else "missing_map"] = 1
    else:
        if not completed_map(played[0], mid, number):
            counts["map_ineligible"] = 1
        label = played[0].get("mapNameCanonical") or played[0].get("mapName") or ""
        if map_key(label) != map_key(name):
            same = canonical_map_name(label) == canonical_map_name(name)
            counts["map_alias" if same else "map_name"] = 1
    expected = {f"cs2-player-{pid}": (f"cs2-team-{tid}", k) for pid, tid, k in roster}
    teams = Counter(tid for _, tid, _ in roster)
    if len(expected) != 10 or sorted(teams.values()) != [5, 5]:
        counts["official_roster"] = 1
    if steam_unbound:
        counts["unbound_replay"] = 1
    known = set()
    for row in rows:
        if row.get("mapId") != mk:
            continue
        counts["rows"] += 1
        if row.get("matchId") != key or row.get("isForfeit") or row.get("statsEligible") is False:
            counts["row_ineligible"] += 1
        k, hs = row.get("kills"), row.get("headshots")
        if type(k) is not int or type(hs) is not int or not 0 <= hs <= k:
            counts["invalid_counts"] += 1
        elif hs > 0:
            counts["positive_hs"] += 1
        if steam_unbound:
            continue
        pid = row.get("playerId")
        if pid not in expected:
            counts["unknown_player"] += 1
            continue
        if pid in known:
            counts["duplicate_player"] += 1
        known.add(pid)
        team, kills = expected[pid]
        if row.get("teamId") != team:
            counts["team_mismatch"] += 1
        if type(k) is not int or k != kills:
            counts["kills_mismatch"] += 1
    if not counts["rows"]:
        counts["missing_rows"] = 1
    elif not counts["invalid_counts"] and not counts["positive_hs"]:
        counts["all_zero_hs"] = 1
    if not steam_unbound and len(known) < len(expected):
        counts["missing_players"] = len(expected) - len(known)
    return dict(counts)


def apply(db, mid, detail, rows, dry=True):
    saved = matched = 0
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT mm.number,mm.mapid,mm.mapstatsid,m.name,mo.source FROM match_maps mm JOIN maps m USING(mapid)
                       JOIN match_overview mo USING(matchid) WHERE mm.matchid=%s AND mo.source IN ('hltv','cito')
                       FOR SHARE OF mm""", (mid,))
        for number, mapid, sid, name, source in cur.fetchall():
            cur.execute("""SELECT ps.playerid,ps.teamid,ps.k,ps.d,p.name
                           FROM player_stats ps JOIN players p USING(playerid)
                           WHERE matchid=%s AND mapid=%s AND sideid=0 FOR SHARE OF ps""", (mid, mapid))
            lineup = cur.fetchall()
            roster = [p[:3] for p in lineup]
            candidate = rows
            steam = any(r.get("mapId") == f"cs2-match-{mid}-map-{number}"
                        and str(r.get("playerId")).startswith("cs2-player-steam-") for r in rows)
            if steam:
                if source != "hltv":
                    continue
                cur.execute("""SELECT teamid,score FROM matches WHERE matchid=%s AND mapid=%s
                               AND sideid=0 FOR SHARE""", (mid, mapid))
                candidate = bind_steam_ids(mid, number, detail, rows, lineup, cur.fetchall())
                print("Replay players matched to HLTV", mid, number, len(candidate))
            hits = verified(mid, number, name, detail, candidate, roster)
            if not hits:
                try:
                    counts = _rejection_counts(mid, number, name, detail, candidate or rows, roster,
                                               steam_unbound=steam and not candidate)
                except (AttributeError, IndexError, KeyError, TypeError, ValueError):
                    counts = {"unreadable": 1}
                print("Backup HS rejected", mid, "map", number, json.dumps(counts, sort_keys=True))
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
                        (f"hs-api:{sid}", json.dumps(dict(source="cito", matchid=mid, number=number,
                                                         id_scheme="replay" if steam else "hltv",
                                                         added=sorted(missing)))))
            saved += len(missing)
        if saved:
            flag_regrade(cur)
    return saved, matched


def _save_available(db, mid, detail, rows, dry):
    if not isinstance(rows, list) or not any(isinstance(r, dict) and type(r.get("headshots")) is int for r in rows):
        print("Backup HS rejected", mid, "no integer headshot rows")
        return 0
    saved, matched = apply(db, mid, detail, rows, dry)
    print("Backup HS", mid, "saved", saved, "matched existing", matched)
    if saved:
        Path("hs-updated").touch()
    return saved


def _followup_due(db, gaps, mid, embedded):
    # A complete-looking embedded response can still miss a played map or
    # disagree with the official roster. Never use that response as evidence
    # of a successful write. Bound extra checks on persistent disagreements.
    extra = """
        AND NOT EXISTS (SELECT FROM scraper_state s
                         WHERE s.key='hs-api-secondary:'||mo.matchid
                           AND s.updated_at > now()-interval '12 hours')
    """ if embedded else ""
    with db.con, db.con.cursor() as cur:
        cur.execute(gaps + " AND mo.matchid=%s" + extra + " LIMIT 1", (mid,))
        return cur.fetchone() is not None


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
            embedded = rows is not None
            if not embedded:
                # One incomplete map does not invalidate other complete, independently
                # matched maps. Save those before asking for a second response.
                rows = [r for m in detail.get("maps") or []
                        for r in (embedded_stats({"id":detail["id"], "maps":[m]}) or [])]
            _save_available(db, mid, detail, rows, dry)
            # Keep existing partial-response retries. For a syntactically complete
            # embedded response, only a pending offer and a remaining verified
            # gap justify spending another credit. Never combine player rows.
            eligible = (detail.get("status", "completed") == "completed"
                        and not detail.get("isForfeit") and detail.get("statsEligible") is not False)
            if (eligible and secondary_ok and client.has_budget
                    and (waiting or (not embedded and batch is None))
                    and _followup_due(db, gaps, mid, embedded)):
                if embedded and not dry:
                    db.set_state(f"hs-api-secondary:{mid}", "checked")
                print("Backup HS checking player stats", mid,
                      "unverified embedded rows" if embedded else "incomplete embedded rows")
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
