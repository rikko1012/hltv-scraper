"""Import visible HLTV K (hs) tables after an exact roster and kill-count check.

Input is one map per line: mapstatsid, ten zero-padded KKHH pairs in ascending
numeric player ID order, then the rolling checksum of (playerid,k,hs) triples.
The checksum detects transcription errors. It does not authenticate the source.
Only a trusted operator reading official scoreboards should run this workflow.
"""
import os
import re
from pathlib import Path

from psycopg2.extras import execute_values
from hltv_scraper.db import Database


def decode(roster, packed, check):
    if len(roster) != 10 or not re.fullmatch(r"[0-9]{40}", packed):
        raise ValueError("Incomplete map")
    signature = 0
    rows = []
    for i, (pid, kills) in enumerate(roster):
        k, hs = divmod(int(packed[i*4:i*4+4]), 100)
        if kills != k or hs > k:
            raise ValueError("Kills differ from HLTV or invalid headshot count")
        for item in (pid, k, hs):
            signature = (signature * 31 + item) % 1000000007
        rows.append((pid, k, hs))
    if signature != check or not any(row[2] for row in rows):
        raise ValueError("Roster or results checksum mismatch, or no headshots")
    return rows


def import_map(db, sid, packed, check):
    with db.con, db.con.cursor() as c:
        c.execute("""SELECT mm.matchid,mm.mapid,mm.url FROM match_maps mm
                     JOIN match_overview mo USING(matchid)
                     WHERE mm.mapstatsid=%s AND mo.source='hltv' AND mo.date>=current_date-21
                     FOR SHARE OF mm""", (sid,))
        (mid, mapid, url), = c.fetchall()
        if f"/mapstatsid/{sid}/" not in (url or ""):
            raise ValueError("Wrong map")
        c.execute("""SELECT playerid,k FROM player_stats WHERE matchid=%s AND mapid=%s AND sideid=0
                     ORDER BY playerid FOR SHARE""", (mid, mapid))
        rows = decode(c.fetchall(), packed, check)
        c.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s FOR UPDATE", (sid,))
        old = set(c.fetchall())
        expected = {(mid, *row) for row in rows}
        if old - expected:
            raise ValueError("Conflicting results, no changes made")
        if old == expected:
            return 0
        execute_values(c, "INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs) VALUES %s",
                       [(sid, *r) for r in expected - old])
        c.execute("INSERT INTO scraper_state(key,value) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                  (f"hltv-score:{sid}", url))
        c.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s", (sid,))
        if set(c.fetchall()) != expected:
            raise RuntimeError("Readback mismatch")
        return len(expected - old)


if __name__ == "__main__":
    lines = os.environ["SCORES"].strip().splitlines()
    if not 1 <= len(lines) <= 60:
        raise ValueError("Expected one to sixty maps")
    db = Database({"dsn": os.environ["HLTV_DB_DSN"]})
    failed = 0
    for line in lines:
        try:
            sid, packed, check = line.split()
            added = import_map(db, int(sid), packed, int(check))
            print("VERIFIED", int(sid), "added", added)
            if added:
                Path("hs-updated").touch()
        except ValueError as error:
            failed += 1
            print("Rejected map", failed, type(error).__name__)
    if failed:
        raise SystemExit(f"{failed} maps rejected. Inspect the official tables again.")
