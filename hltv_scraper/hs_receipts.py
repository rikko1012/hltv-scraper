"""Recover an already verified HLTV table without downloading the page again."""
import json
import re

from psycopg2.extras import execute_values
from .hs_coverage import flag_regrade


def decode(roster, packed, check):
    if (len(roster) != 10 or len({p for p, _ in roster}) != 10
            or not isinstance(packed, str) or not re.fullmatch(r"[0-9]{40}", packed)):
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


def record(cur, sid, mid, mapid, number, roster, packed, check):
    """Keep one compact receipt in the transaction that confirmed the scoreboard."""
    key = f"verified-hs:{sid}"
    body = json.dumps([mid, mapid, number, roster, packed, check], separators=(",", ":"))
    cur.execute("INSERT INTO scraper_state(key,value) VALUES (%s,%s) ON CONFLICT DO NOTHING", (key,body))
    if not cur.rowcount:
        cur.execute("SELECT value FROM scraper_state WHERE key=%s", (key,))
        if cur.fetchone() != (body,):
            raise ValueError("Verified scoreboard receipt conflict")


def restore(db, gaps, dry=True):
    """A newer full overview takes precedence. Only fill holes in unchanged source maps."""
    saved = 0
    with db.con, db.con.cursor() as c:
        c.execute("WITH missing AS (" + gaps + """)
            SELECT mm.mapstatsid, mm.matchid, mm.mapid, mm.number, s.value
            FROM missing JOIN match_maps mm USING(matchid)
            JOIN match_overview mo USING(matchid)
            JOIN scraper_state s ON s.key='verified-hs:'||mm.mapstatsid
            WHERE mo.source='hltv' AND NOT EXISTS (
                SELECT FROM mapstats_pages pg WHERE pg.mapstatsid=mm.mapstatsid AND pg.kind='overview')
            ORDER BY mm.matchid,mm.number FOR SHARE OF mm""")
        for sid, mid, mapid, number, receipt in c.fetchall():
            c.execute("""SELECT playerid,teamid,k FROM player_stats WHERE matchid=%s AND mapid=%s
                         AND sideid=0 ORDER BY playerid FOR SHARE""", (mid, mapid))
            roster = c.fetchall()
            try:
                m, map_key, n, original, packed, checksum = json.loads(receipt)
                if ([m,map_key,n] != [mid,mapid,number] or original != [list(x) for x in roster]):
                    raise ValueError("Map or roster changed")
                rows = decode([(p,k) for p,_,k in roster], packed, checksum)
            except (TypeError, ValueError):
                print("::warning::Stored HLTV receipt no longer matches map", sid)
                continue
            expected = {(mid, *r) for r in rows}
            c.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s FOR SHARE", (sid,))
            old = set(c.fetchall())
            if old - expected or old == expected or dry:
                continue
            execute_values(c, """INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs) VALUES %s
                           ON CONFLICT DO NOTHING""", [(sid,*r) for r in expected-old])
            saved += c.rowcount
            c.execute("SELECT matchid,playerid,k,hs FROM map_headshots WHERE mapstatsid=%s", (sid,))
            if set(c.fetchall()) != expected:
                raise RuntimeError("Recovered headshot table failed readback")
        if saved:
            flag_regrade(c)
    return saved
