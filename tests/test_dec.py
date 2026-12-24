import pytest
from reconcile_dec import verified, recover, GAPS, DUE


def feed(mid, number, roster):
    return [dict(mapId=f"cs2-match-{mid}-map-{number}",matchId=f"cs2-match-{mid}",
                 teamId=f"cs2-team-{tid}",playerId=f"cs2-player-{pid}",kills=k,headshots=k//2)
            for pid,tid,k in roster]


@pytest.mark.parametrize("change", [dict(kills=12),dict(headshots=None),dict(headshots=True),
    dict(headshots=13),dict(headshots=-1),dict(teamId="cs2-team-100"),dict(playerId="cs2-player-3"),
    dict(matchId="cs2-match-21"), dict(mapId="cs2-match-20-map-2")])
def test_exact_scoreboard(change):
    roster=[(p,p%2,10) for p in range(10)]
    rows=feed(20,1,roster)
    assert len(verified(20,1,rows,roster))==10
    for bad in [rows[:-1], rows+rows[:1], {"dataAvailable":False}, []]:
        assert not verified(20,1,bad,roster)
    rows[0].update(change)
    assert not verified(20,1,rows,roster)


def test_recover_once(db):
    from test_mapstats import _k27
    m,nuke=_k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS+DUE)
        cur.execute("SELECT playerid,teamid,k FROM player_stats JOIN maps USING(mapid) WHERE name='Nuke' AND sideid=0")
        rows=feed(m.match_id,nuke.number,cur.fetchall())
    detail={"maps":[{"id":rows[0]["mapId"],"mapName":"Nuke"}]}
    recover(db,m.match_id,rows,detail,True)
    assert db.maps_without_headshots()==3
    recover(db,m.match_id,rows,detail,False)
    assert db.maps_without_headshots()==2
    assert db.get_state(f"hs-import:{nuke.mapstats_id}")
    recover(db,m.match_id,rows,detail,False)
    assert len(db.mapstats_todo("overview"))==3

