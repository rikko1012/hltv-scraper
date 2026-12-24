import re, time
from collections import Counter
from hltv_scraper.sources.cito import CitoClient,CitoError
client=CitoClient.from_env(reserve=200)
def scan(t,counts,examples):
    if type(t)==list:
        for a in t:scan(a,counts,examples)
    if type(t)==dict:
        for k,v in t.items():
            if re.match(r"(head.?shot|head.?shot.?kill|is.?headshot|ctHeadshots|tHeadshots|hs|headshots|kills|scoreboard|events|playerStats|eventsLocked|dataAvailable|unavailableReason|killCount)$",k,re.I):
                if type(v) in (str, bool) and k in ('unavailableReason','eventsLocked','dataAvailable'): counts[(k,v)]+=1
                elif v is not None:counts[(k,type(v).__name__)]+=1
                if k.lower() in ('headshot','headshots','isheadshot','hs','ctheadshots','theadshots') and v is not None:
                    examples[k]=[j for j in t if not j=='name'][:28]
            scan(v,counts,examples)
paths=[f"/live/cs2-match-{mid}/{p}" for mid in [2401425,2401418] for p in ["snapshots","maps","scoreboard"]]
for idx,path in enumerate(paths):
    if idx:time.sleep(6.4)
    try:d=client.get('/cs2'+path,**({'limit':100} if 'snapshots' in path else {}))
    except CitoError as exc:
        print("CHECK",path,re.findall(r"HTTP [0-9]+",str(exc)),flush=True)
        continue
    if path.endswith('/scoreboard') and isinstance(d,dict):
        print('DETAIL',d.get('matchId'),d.get('currentGame'),d.get('status'),d.get('game'),[(p.get('id'),p.get('teamId'),p.get('kills'),p.get('headshots'),p.get('roundsPlayed')) for p in d.get('players',[])] ,flush=True)
    if path.endswith('/snapshots') and d:
        print('DETAIL snapshot',list(d[0])[:45],str([(a.get('map'),a.get('currentRound'),a.get('capturedAt')) for a in [d[0],d[-1]]]),flush=True)
    c=Counter()
    ex={}
    scan(d,c,ex)
    print("CHECK",path,type(d).__name__,len(d or []),list(d)[:12] if type(d)==dict else list(d[0])[:14] if d and type(d[0])==dict else [],dict(c),flush=True)
    print('COUNTS',str(ex)[:350],flush=True)
print("REMAINING",client.monthly_remaining,flush=True)
