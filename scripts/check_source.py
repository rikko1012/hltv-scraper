import time,os,psycopg2
from hltv_scraper.sources.cito import CitoClient,CitoError
from hltv_scraper.hs_backup import verified
con=psycopg2.connect(os.environ['DSN'])
con.set_session(readonly=True,autocommit=True)
cur=con.cursor()
cur.execute("SET statement_timeout = 8000")
for sql in [
"""select source, count(*), count(*) filter(where not exists(select 1 from match_maps mm where mm.matchid=mo.matchid)), max(date)
 from match_overview mo where date>=current_date-21 group by 1""",
"""select mo.date,count(*),count(mm.mapstatsid), count(*) filter(where h.n=10),count(*) filter(where m.n=10),count(*) filter(where mp.html_gz is not null)
from match_overview mo join match_maps mm using(matchid)
left join lateral (select count(*) n from map_headshots h where h.mapstatsid=mm.mapstatsid)h on true
left join lateral (select count(*) n from map_player_stats ps where ps.mapstatsid=mm.mapstatsid and ps.sideid=0 and ps.hs is not null)m on true
left join mapstats_pages mp on mp.mapstatsid=mm.mapstatsid and mp.kind='overview'
where mo.date>=current_date-8 group by mo.date order by 1 desc""",
"""select status,count(*),count(matchid) from prop_grades where market='headshots' and start_time>=current_date-14 group by status""",
"""select key, updated_at from scraper_state where key in ('refused:overview','refused:economy','failsafe:listings','demo-refused')"""]:
    try:
        cur.execute(sql)
        print('READ',cur.fetchall(), flush=True)
    except psycopg2.Error as e: print('QUERY',e.pgcode)
c=CitoClient.from_env(reserve=150)
for mid,ext in [(2401425,''),(2401425,'/demos'),(2401418,''),(2401418,'/demos'),(2401114,''),(2401114,'/demos'),(2401112,'')]:
    if not c.has_budget: break
    key='cs2-match-'+str(mid)
    try:
        d=c.get('/cs2/matches/'+key+ext)
        if ext:
            print('DEMOS',mid,d.get('unavailableReason'),[(m.get('mapId'),m.get('parsed'),m.get('parseStatus'),m.get('unavailableReason')) for m in d.get('demos',[])],flush=True)
        else:
            print('MATCH',mid,d.get('status'),list(d)[:50],flush=True)
            for m in d.get('maps',[]):
                rows=m.get('playerStats') or []
                print('MAP',m.get('id'),m.get('mapName'),m.get('resultType'),m.get('status'),len(rows),sum(type(s.get('headshots')) is int for s in rows),[k for k in m if 'stat' in k.lower() or 'demo' in k.lower()],flush=True)
                if not rows: continue
                n=int(m['id'].split('-')[-1])
                cur.execute("""select ps.playerid,ps.teamid,ps.k,h.hs from match_maps mm join player_stats ps on ps.matchid=mm.matchid and ps.mapid=mm.mapid and ps.sideid=0 join map_headshots h on h.mapstatsid=mm.mapstatsid and h.playerid=ps.playerid where mm.matchid=%s and mm.number=%s""",(mid,n))
                table=cur.fetchall()
                v=verified(mid,n,m['mapName'],d,rows,[r[:3] for r in table])
                print('EXACT',mid,n,len(v),len(set(v)-{(p,k,h) for p,t,k,h in table}),[k for k in rows[0] if 'head' in k.lower()],flush=True)
    except CitoError as e: print('FEED_ERROR',mid,ext,str(e).split(': ')[1][:38] if ': ' in str(e) else type(e).__name__)
    time.sleep(6.5)
print('REMAINING',c.monthly_remaining)
