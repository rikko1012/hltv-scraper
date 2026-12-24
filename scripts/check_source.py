import time,os
from collections import Counter
from hltv_scraper.sources.cito import CitoClient, CitoError
client=CitoClient.from_env(reserve=200)
ids=[2400837,2401021,2400969,2400961,2401230,2401112,2401418,2401425,2399934,2399932]
try:
 d=client.get('/cs2/matches',ids=','.join(f'cs2-match-{x}' for x in ids),expand='full')
 print('CHECK batch',len(d),client.monthly_remaining,flush=True)
 for x in d:
    result=[(a.get('mapNumber'),a.get('mapName'),a.get('resultType'),a.get('forfeitStage'),a.get('roundsPlayed'),len(a.get('playerStats') or []),sum(type(st.get('headshots'))==int for st in a.get('playerStats') or [])) for a in x.get('maps',[])]
    print('VERIFY',x.get('id'),x.get('status'),x.get('startsAt'),x.get('team1Name'),x.get('team2Name'),x.get('isForfeit'),x.get('resultType'),x.get('forfeitedMaps'),result,flush=True)
except CitoError as ex:
 print("CHECK batch unavailable",str(ex)[:135])
time.sleep(6.4)
d=client.get('/cs2/matches',**{'from':'2026-12-03','to':'2026-12-05','limit':200})
print('CHECK date',len(d),Counter(x.get("resultType") for x in d),flush=True)
for x in d:
 if x.get('isForfeit') or x['id'] in (f'cs2-match-{mid}' for mid in ids):
    print('VERIFY window',x['id'],x.get('status'),x.get('startsAt'),x.get('team1Name'),x.get('team2Name'),x.get('resultType'),[(m.get('mapNumber'),m.get('resultType'),m.get("forfeitStage"),m.get("roundsPlayed")) for m in x.get("maps",[])],flush=True)
print('REMAINING',client.monthly_remaining)
