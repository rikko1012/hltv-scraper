import pytest
from hltv_scraper.hs_backup import recover_api, apply
from hltv_scraper.hs_recovery import GAPS
from test_mapstats import _k27


def test_hosted(db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    m, nuke = _k27(db)
    mid = m.match_id
    key = f"cs2-match-{mid}"
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("""SELECT mm.number,ps.playerid,ps.teamid,ps.k FROM player_stats ps
                       JOIN match_maps mm USING(matchid,mapid) WHERE mm.mapstatsid=%s AND sideid=0""",
                    (nuke.mapstats_id,))
        data = cur.fetchall()
    mk = key + "-map-" + str(data[0][0])
    detail = dict(id=key, maps=[dict(id=mk, mapName="Nuke")])
    rows = [dict(matchId=key, mapId=mk, playerId=f"cs2-player-{pid}",
                 teamId=f"cs2-team-{tid}", kills=k, headshots=k//2) for _,pid,tid,k in data]
    for change in (dict(kills=-1), dict(headshots=None), dict(headshots=500), dict(teamId="x"),
                   dict(playerId="y"), dict(mapId="z"), dict(matchId="wrong")):
        assert apply(db, mid, detail, [dict(rows[0], **change)] + rows[1:], False) == (0,0)
    assert apply(db, mid, detail, rows[:-1], False) == (0,0)
    assert db.maps_without_headshots() == 3
    calls = []

    class Client:
        has_budget = True
        reserve = 80
        monthly_remaining = 100

        def get(self, path):
            calls.append(path)
            return rows if path.endswith("/player-stats") else detail

    for _ in range(2):
        recover_api(db, GAPS, False, Client(), lambda _: None)
    assert len(calls) == 2
    assert (tmp_path / "hs-updated").exists()
    assert db.maps_without_headshots() == 2
    assert apply(db, mid, detail, rows, False) == (0,10)
    rows[0]["headshots"] = rows[0]["kills"]
    with pytest.raises(ValueError):
        apply(db, mid, detail, rows, False)


def test_old_pending_remains_in_recovery(db):
    m, _ = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date-30")
        cur.execute(GAPS)
        assert not cur.fetchall()
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                       VALUES ('pp','old','headshots','pending',%s)""", (m.match_id,))
        cur.execute(GAPS)
        assert cur.fetchone()[0] == m.match_id
