from hltv_scraper.demos import DemoMap, DemoPlayer
from hltv_scraper.hs_recovery import verified, recover, GAPS, DUE


def replay(roster):
    return DemoMap("map.dem", "Nuke", {str(i): DemoPlayer(nick, str(i), k, k//2)
                                        for i, nick, k in roster})


def test_exact_scoreboard():
    roster = [(p, f"nick{p}", 10) for p in range(10)]
    m = replay(roster)
    assert len(verified([m], "Nuke", roster)) == 10
    assert not verified([m], "Dust 2", roster)
    assert not verified([m, m], "Nuke", roster)
    assert not verified([m], "Nuke", roster[:-1])
    for nick, k, hs in [("other",10,5), ("nick1",10,5), ("nick0",11,5), ("nick0",10,11)]:
        m.players["0"] = DemoPlayer(nick, "0", k, hs)
        assert not verified([m], "Nuke", roster)


def test_recover_once(db):
    from test_mapstats import _k27
    m, nuke = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS + DUE)
        cur.execute("""SELECT ps.playerid,p.name,ps.k FROM player_stats ps JOIN maps m USING(mapid)
                       JOIN players p USING(playerid) WHERE m.name='Nuke' AND sideid=0""")
        maps = [replay(cur.fetchall())]
    recover(db, m.match_id, maps, "fixture")
    assert db.maps_without_headshots() == 3
    recover(db, m.match_id, maps, "fixture", dry=False)
    assert db.maps_without_headshots() == 2
    assert db.get_state(f"demo-import:{nuke.mapstats_id}")
    recover(db, m.match_id, maps, "fixture", dry=False)
    assert len(db.mapstats_todo("overview")) == 3
