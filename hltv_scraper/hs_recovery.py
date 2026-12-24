"""Fill missing CS2 map scores from first-party replay processing."""
import gzip
import json
import os
import re
import tempfile
import time
from pathlib import Path

from psycopg2.extras import execute_values

from . import demos
from .db import Database
from .parsers.common import map_key

GAPS = """
SELECT DISTINCT mo.matchid, mo.date, coalesce(p.lines,0) AS waiting
FROM match_overview mo JOIN match_maps mm USING(matchid)
LEFT JOIN (SELECT matchid,count(*) AS lines FROM prop_grades
           WHERE market='headshots' AND status='pending' GROUP BY matchid) p USING(matchid)
WHERE (mo.date >= current_date - 21 OR p.lines > 0) AND mo.source='hltv' AND mm.mapstatsid IS NOT NULL
  AND (NOT EXISTS (SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid)
       OR EXISTS (SELECT FROM player_stats ps WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid
                  AND ps.sideid=0 AND NOT EXISTS (SELECT FROM map_headshots h
                      WHERE h.mapstatsid=mm.mapstatsid AND h.playerid=ps.playerid
                      AND h.matchid=mm.matchid AND h.k=ps.k AND h.hs BETWEEN 0 AND ps.k)))
"""
DUE = """
 AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='demo-check:'||mo.matchid
                 AND s.updated_at > now()-interval '12 hours')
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
    return saved


def main():
    dry = os.getenv("HS_WRITE") != "1"
    db = Database({"dsn": os.environ["HLTV_DB_DSN"]}, waits=())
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


def report(db, dry):
    Path("hs-gap.md").unlink(missing_ok=True)
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS)
        gaps = cur.fetchall()
    print("HS series still incomplete", len(gaps), "dry run", dry)
    if gaps:
        print("::warning::Incomplete headshot results. See job summary.")
        with open("hs-gap.md", "w") as f:
            print("Missing headshots on completed matches. Automatic retries continue.", file=f)
            for mid, day, n in sorted(gaps):
                print(f"* {day} match {mid}, {n} pending headshot offers at last grading", file=f)
                with db.con, db.con.cursor() as cur:
                    cur.execute("""SELECT number,url FROM match_maps WHERE matchid=%s ORDER BY number""", (mid,))
                    for number, url in cur.fetchall():
                        if url and re.fullmatch(r"/stats/matches/mapstatsid/[0-9]+/[a-zA-Z0-9-]+", url):
                            print(f"  * [Map {number}](https://www.hltv.org{url})", file=f)


if __name__ == "__main__":
    main()
