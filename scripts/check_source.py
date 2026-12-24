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
paths=['/live/cs2-match-2401425/events','/live/cs2-match-2401425/scoreboard','/live/cs2-match-2401425/player-stats','/games/cs2-match-2401425-map-1/rounds','/games/cs2-match-2401425-map-1/player-stats','/live/cs2-match-2401418/events','/matches/cs2-match-2401418']
for idx,path in enumerate(paths):
    if idx:time.sleep(6.4)
    try:d=client.get('/cs2'+path)
    except CitoError as exc:
        print("CHECK",path,re.findall(r"HTTP [0-9]+",str(exc)),flush=True)
        continue
    c=Counter()
    ex={}
    scan(d,c,ex)
    print("CHECK",path,type(d).__name__,len(d or []),list(d)[:12] if type(d)==dict else list(d[0])[:14] if d and type(d[0])==dict else [],dict(c),flush=True)
    print('COUNTS',str(ex)[:350],flush=True)
print("REMAINING",client.monthly_remaining,flush=True)
