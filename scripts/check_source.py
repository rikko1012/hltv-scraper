from datetime import date,datetime,timedelta,timezone
import time,os,psycopg2
from hltv_scraper.props.grade import team_key,same_team
from hltv_scraper.sources.cito import CitoClient,CitoError
from collections import defaultdict,Counter
c=psycopg2.connect(os.environ['DSN'])
c.set_session(readonly=True,autocommit=True)
cur=c.cursor()
cur.execute("""select start_time,team,opponent,market,count(*) from prop_grades
where status='no_match' and start_time>=current_date-85 group by 1,2,3,4""")
offers=defaultdict(Counter)
for start,team,opp,market,n in cur.fetchall():
    offers[(start,*sorted((team_key(team),team_key(opp))))][market]+=n
dates=sorted({r[0].date() for r in offers})
client=CitoClient.from_env(reserve=220)
out=[]
n=0
while dates:
    day=dates[0]
    end=max(r for r in dates if r<=day+timedelta(days=2))
    dates=[r for r in dates if r>end]
    for page in [1,2]:
        if n:time.sleep(6.5)
        n+=1
        d=client.get('/cs2/matches',date_start=day.isoformat(),date_end=end.isoformat(),limit=200,page=page)
        print('CHECK',day,end,page,len(d),client.monthly_remaining,flush=True)
        out.extend(d)
        if len(d)<200:break
    if n>=24:break
ct=Counter()
for (dt,a,b),count in sorted(offers.items(),reverse=True):
    hits=[]
    for x in out:
        start=datetime.fromisoformat(x['startsAt'].replace('Z','+00:00'))
        if abs(start-dt)>timedelta(hours=30):continue
        s,t=x['team1Name'],x['team2Name']
        if (same_team(a,s) and same_team(b,t)) or (same_team(b,s) and same_team(a,t)):
            hits.append((x['id'],str(start)[5:16],s,t,x.get('resultType'),x.get('isForfeit'),[(m.get('resultType'),m.get('forfeitStage'),m.get('roundsPlayed')) for m in x.get('maps') or [] if m.get('resultType')!='not_played']))
    print('SAMPLE',str(dt)[5:16],a,b,count['headshots'],count['kills'],hits,flush=True)
    ct[hits[0][4] if len(hits)==1 else str(len(hits))]+=count['headshots']
print("VERIFY",ct,len(out),n,client.monthly_remaining,flush=True)
