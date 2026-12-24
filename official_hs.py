"""HLTV map K (hs), sorted by numeric player id. Checksum includes all ten original IDs and counts."""
import os
from pathlib import Path
from psycopg2.extras import execute_values
from hltv_scraper.db import Database

def decode(roster, packed, check):
    if len(roster)!=10 or len(packed)!=40 or not packed.isdecimal():
        raise ValueError("Incomplete map")
    signature=0
    rows=[]
    for i,(pid,k) in enumerate(roster):
        a,b=divmod(int(packed[i*4:i*4+4]),100)
        if k!=a or b>a:
            raise ValueError(f"kill mismatch {pid}: {k} vs {a} ({b})")
        for item in (pid,a,b):
            signature=(signature*31+item)%1000000007
        rows.append((pid,k,b))
    if signature!=check:
        raise ValueError("player ID or data checksum mismatch")
    return rows

def main():
    db=Database({"dsn":os.environ["HLTV_DB_DSN"]})
    failed=[]
    for line in Path("official-hs.txt").read_text().splitlines():
        raw,packed,check=line.split()
        sid=int(raw)
        with db.con,db.con.cursor() as c:
            c.execute("""SELECT matchid,mapid,url FROM match_maps WHERE mapstatsid=%s FOR SHARE""",(sid,))
            (mid,mapid,url),=c.fetchall()
            if f"/mapstatsid/{sid}/" not in url:
                raise ValueError("wrong map")
            c.execute("""SELECT playerid,k FROM player_stats WHERE matchid=%s AND mapid=%s AND sideid=0
                         ORDER BY playerid FOR SHARE""",(mid,mapid))
            try:
                rows=decode(c.fetchall(),packed,int(check))
            except ValueError as e:
                print("REJECT",sid,e)
                failed.append(sid)
                continue
            c.execute("SELECT playerid,k,hs FROM map_headshots WHERE mapstatsid=%s FOR UPDATE",(sid,))
            old=set(c.fetchall())
            if old-set(rows):
                print("CONFLICT",sid)
                failed.append(sid)
                continue
            if len(old)<10:
                execute_values(c,"INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs) VALUES %s",
                               [(sid,mid,*r) for r in rows if r not in old])
                c.execute("INSERT INTO scraper_state(key,value) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                          (f"hltv-score:{sid}",url))
            c.execute("SELECT playerid,k,hs FROM map_headshots WHERE mapstatsid=%s ORDER BY playerid",(sid,))
            if c.fetchall()!=rows:
                raise ValueError("readback mismatch")
            print("VERIFIED",sid,mid,"added",10-len(old),flush=True)
    with db.con,db.con.cursor() as cur:
        cur.execute("""SELECT count(*),count(h.hs),count(*) FILTER (WHERE ps.k IS DISTINCT FROM h.k)
                       FROM match_overview mo JOIN match_maps mm USING(matchid)
                       JOIN player_stats ps ON ps.matchid=mo.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
                       LEFT JOIN map_headshots h ON mm.mapstatsid=h.mapstatsid AND h.playerid=ps.playerid
                       WHERE mo.date BETWEEN '2026-12-21' AND '2026-12-24'""")
        print("AUDIT eligible,stored,kill mismatches",cur.fetchone())
    if failed:
        raise SystemExit(str(failed))

if __name__=="__main__":
    main()
