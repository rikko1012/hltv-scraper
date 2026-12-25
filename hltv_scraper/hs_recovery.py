"""Repair CS2 map scores from exact archived scoreboards, then replays."""
import gzip
import json
import os
import re
import tempfile
import time
from pathlib import Path

from psycopg2.extras import execute_values

from . import demos, hs_receipts
from .db import Database
from .hs_coverage import INCOMPLETE, flag_regrade
from .parsers.common import map_key

GAPS = f"""
SELECT DISTINCT mo.matchid, mo.date, coalesce(p.lines,0) AS waiting
FROM match_overview mo JOIN match_maps mm USING(matchid)
LEFT JOIN (SELECT matchid,count(*) AS lines FROM prop_grades
           WHERE market='headshots' AND status='pending' GROUP BY matchid) p USING(matchid)
WHERE (mo.date >= current_date - 21 OR p.lines > 0) AND mo.source IN ('hltv','cito')
  AND (mm.mapstatsid IS NOT NULL OR mo.source='cito' OR p.lines > 0)
  AND {INCOMPLETE}
"""
DUE = """
 AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='demo-check:'||mo.matchid
                 AND s.updated_at > now() - CASE WHEN p.lines > 0
                     THEN interval '60 minutes' ELSE interval '12 hours' END)
 ORDER BY waiting DESC, mo.date DESC, mo.matchid DESC LIMIT 5
"""


def verified(maps, name, expected):
    matching = [m for m in maps if map_key(m.map) == map_key(name)]
    if len(matching) != 1 or len(expected) != 10 or not matching[0].complete_flags:
        return []
    players = matching[0].players
    if len(players) != 10:
        return []
    by_name = {demos._key(p.name): p for p in players.values()}
    if len(by_name) != 10 or "" in by_name:
        return []
    result = []
    for pid, nick, kills in expected:
        key = demos._key(nick)
        if key not in by_name and len(key) >= 3:
            # Allow a separated team tag, never infer player identity from kills alone.
            candidates = [k for k, p in by_name.items()
                          if key in [demos._key(t) for t in re.split(r"[\s|\[\]]+", p.name)]]
            if len(candidates) != 1:
                return []
            key = candidates[0]
        player = by_name.pop(key, None)
        if not player or player.kills != kills or not 0 <= player.headshots <= kills:
            return []
        result.append((pid, kills, player.headshots))
    return result if any(row[2] for row in result) else []


def recover(db, mid, maps, link, dry=True):
    saved = 0
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT mm.number,mm.mapid,mm.mapstatsid,m.name FROM match_maps mm JOIN maps m USING(mapid)
                       WHERE matchid=%s AND mapstatsid IS NOT NULL FOR SHARE OF mm""", (mid,))
        for number, mapid, sid, name in cur.fetchall():
            cur.execute("""SELECT ps.playerid,p.name,ps.k FROM player_stats ps JOIN players p USING(playerid)
                           WHERE matchid=%s AND mapid=%s AND sideid=0 FOR SHARE OF ps""", (mid, mapid))
            hits = verified(maps, name, cur.fetchall())
            print("HS", mid, number, sid, "verified", len(hits), flush=True)
            if not hits or dry:
                continue
            cur.execute("SELECT playerid,k,hs,matchid FROM map_headshots WHERE mapstatsid=%s FOR SHARE", (sid,))
            prior = cur.fetchall()
            existing = {(pid, k, hs) for pid, k, hs, _ in prior}
            if any(match_id != mid for *_, match_id in prior) or existing.difference(hits):
                print("::warning::Existing results conflict with replay", sid)
                continue
            missing = [hit for hit in hits if hit not in existing]
            if not missing:
                continue
            execute_values(cur, """INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs)
                           VALUES %s ON CONFLICT DO NOTHING""", [(sid, mid, *hit) for hit in missing])
            if cur.rowcount != len(missing):
                raise RuntimeError("Concurrent scoreboard write, rolling back series")
            saved += 1
            cur.execute("""INSERT INTO scraper_state(key,value) VALUES (%s,%s)
                           ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=now()""",
                        (f"demo-import:{sid}", json.dumps(dict(replay=link, matchid=mid, number=number, rows=hits))))
        if saved:
            flag_regrade(cur)
    return saved


def restore_scoreboards(db, dry=True):
    """Rebuild missing rows from saved, validated HLTV all-side stats, never from ratios."""
    saved = 0
    with db.con, db.con.cursor() as cur:
        cur.execute("WITH missing AS (" + GAPS + """)
            SELECT mm.matchid,mm.mapid,mm.mapstatsid FROM missing
            JOIN match_maps mm USING(matchid)
            JOIN mapstats_pages pg ON pg.mapstatsid=mm.mapstatsid AND pg.matchid=mm.matchid
            WHERE pg.kind='overview' AND pg.parser_version>0
            ORDER BY missing.waiting DESC, missing.date DESC, mm.number
            FOR SHARE OF mm""")
        for mid, mapid, sid in cur.fetchall():
            cur.execute("""SELECT playerid,teamid,k FROM player_stats WHERE matchid=%s
                           AND mapid=%s AND sideid=0 FOR SHARE""", (mid, mapid))
            expected = cur.fetchall()
            cur.execute("""SELECT playerid,teamid,k,hs FROM map_player_stats
                           WHERE mapstatsid=%s AND matchid=%s AND sideid=0 FOR SHARE""", (sid, mid))
            rows = cur.fetchall()
            if (len(expected) != 10 or len(rows) != 10 or len({p for p, _, _ in expected}) != 10
                    or set(expected) != {r[:3] for r in rows} or not any(r[3] for r in rows)
                    or any(type(hs) is not int or type(k) is not int or not 0 <= hs <= k for _, _, k, hs in rows)):
                continue
            canonical = {(mid,pid,k,hs) for pid, _, k, hs in rows}
            cur.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s FOR SHARE", (sid,))
            previous = set(cur.fetchall())
            if previous - canonical:
                print("::warning::Conflicting stored results", sid)
                continue
            if previous == canonical or dry:
                continue
            execute_values(cur, """INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs)
                            VALUES %s ON CONFLICT DO NOTHING""", [(sid,*r) for r in canonical - previous])
            saved += cur.rowcount
            cur.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s", (sid,))
            if set(cur.fetchall()) != canonical:
                raise RuntimeError("Restored scoreboard readback mismatch")
        if saved:
            flag_regrade(cur)
    return saved


def main():
    dry = os.getenv("HS_WRITE") != "1"
    db = Database({"dsn": os.environ["HLTV_DB_DSN"]}, waits=())
    db.init_schema()
    restored = restore_scoreboards(db, dry)
    print("Headshot counts restored from HLTV archive", restored)
    if restored:
        Path("hs-updated").touch()
    recovered = hs_receipts.restore(db, GAPS, dry)
    print("Headshot counts restored from verified HLTV receipts", recovered)
    if recovered:
        Path("hs-updated").touch()
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS + DUE)
        due = cur.fetchall()
    cooldown = db.get_state("demo-refused")
    if cooldown and float(cooldown) > time.time():
        print("Replay source cooling down after refusal")
        due = []
    for mid, _, _ in due:
        with db.con, db.con.cursor() as cur:
            cur.execute("SELECT url,html_gz FROM raw_pages WHERE matchid=%s", (mid,))
            page = cur.fetchone()
        link = demos.demo_link(gzip.decompress(bytes(page[1])).decode(errors="replace")) if page else None
        if link:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    archive = demos.download(link, Path(tmp) / "demo.bin", {}, "PropGrader/1.0", page[0])
                    maps = [demos.read_demo(path) for path in demos.unpack(archive, Path(tmp) / "maps")]
                if recover(db, mid, maps, link, dry):
                    Path("hs-updated").touch()
            except demos.BlockedError:
                if not dry:
                    db.set_state("demo-refused", str(time.time() + 12 * 3600))
                print("::warning::Replay download refused. Ending downloads for this scan.")
                break
            except (demos.DemoError, OSError, ValueError, RuntimeError) as exc:
                print("::warning::Replay unavailable", mid, type(exc).__name__)
        if not dry:
            db.set_state(f"demo-check:{mid}", link or "no demo")
    report(db, dry)


def publication_state(cur):
    """Catch offers omitted before the map join and stale publication.

    The initial audit found no unresolved December HS fixtures. Keep all
    future incidents open until resolved, including those that age out of
    the normal 21-day map scan. Report the older backlog separately.
    """
    cur.execute("""SELECT
        count(*) FILTER (WHERE status='pending' AND start_time<now()-interval '6 hours'),
        count(*) FILTER (WHERE status='no_match' AND start_time>=timestamptz '2026-12-01 00:00Z'),
        count(*) FILTER (WHERE status='no_match' AND start_time<timestamptz '2026-12-01 00:00Z'),
        count(*) FILTER (WHERE status IN ('pending','no_match') AND start_time IS NULL),
        coalesce(max(updated_at)<now()-interval '90 minutes',
                 EXISTS(SELECT FROM prop_lines WHERE market='headshots')),
        EXISTS(SELECT FROM scraper_state WHERE key='hs:regrade' AND updated_at<now()-interval '45 minutes')
        FROM prop_grades WHERE market='headshots'""")
    pending, lost, archive, undated, stale, delayed = cur.fetchone()
    issues = []
    if pending:
        issues.append(f"{pending} headshot lines pending more than 6 hours after the listed start")
    if lost:
        issues.append(f"{lost} unmatched headshot lines since December 1, 2026")
    if undated:
        issues.append(f"{undated} unsettled headshot lines without a start time")
    if stale:
        issues.append("No fresh headshot grading publication in 90 minutes")
    if delayed:
        issues.append("A committed score has waited more than 45 minutes for publication")
    return issues, archive


def report(db, dry):
    Path("hs-gap.md").unlink(missing_ok=True)
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS)
        gaps = cur.fetchall()
        issues, archive = publication_state(cur)
    print("HS series still incomplete", len(gaps), "dry run", dry)
    print("Headshot publication issues", len(issues), "unmatched before December 2026", archive)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with db.con, db.con.cursor() as cur:
            cur.execute("""SELECT count(*), count(pg.mapstatsid), max(pg.fetched_at)
                FROM match_maps mm JOIN match_overview mo USING(matchid)
                LEFT JOIN mapstats_pages pg ON pg.matchid=mm.matchid AND pg.mapstatsid=mm.mapstatsid
                     AND pg.kind='overview'
                WHERE mo.source='hltv' AND mm.mapstatsid IS NOT NULL AND mo.date>=current_date-7""")
            total, pages, last = cur.fetchone()
        last_scan = json.loads(db.get_state("map-scan:overview") or "{}")
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"**Completed series missing headshots** {len(gaps)}", file=summary)
            print(f"\n**Unmatched headshot lines before December 2026** {archive}", file=summary)
            print(f"\n**HLTV overview pages** {pages}/{total} since seven days ago. Last read {last}.", file=summary)
            if last_scan:
                print(f"\nLast overview scan {last_scan['checked']} | {last_scan['stored']} saved, "
                      f"{last_scan['failed']} failed, {last_scan['unread']} unread. "
                      f"{last_scan['reason'] or 'Finished'}.", file=summary)
            if pages < total:
                print("::warning::Some map details are unavailable even if headshots were recovered separately.")
    # Each pass replaces the previous result. Only the final report drives CI.
    failed = Path("hs-publication-failed")
    failed.unlink(missing_ok=True)
    if issues:
        failed.touch()
    if gaps or issues:
        print("::warning::Incomplete headshot results. See job summary.")
        with open("hs-gap.md", "w") as f:
            print("Headshot results need attention. Automatic retries continue.", file=f)
            for issue in issues:
                print(f"* {issue}", file=f)
            for mid, day, n in sorted(gaps):
                print(f"* {day} match {mid}, {n} pending headshot offers at last grading", file=f)
                with db.con, db.con.cursor() as cur:
                    cur.execute("""SELECT number,url FROM match_maps WHERE matchid=%s ORDER BY number""", (mid,))
                    for number, url in cur.fetchall():
                        if url and re.fullmatch(r"/stats/matches/mapstatsid/[0-9]+/[a-zA-Z0-9-]+", url):
                            print(f"  * [Map {number}](https://www.hltv.org{url})", file=f)


if __name__ == "__main__":
    main()
