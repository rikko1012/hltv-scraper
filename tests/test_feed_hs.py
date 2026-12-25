"""Exact HS counts when HLTV map pages do not yet exist."""
from dataclasses import replace
from pathlib import Path

import pytest

from hltv_scraper.hs_backup import apply, recover_api
from hltv_scraper.hs_recovery import GAPS
from hltv_scraper.props import grade, history
from hltv_scraper.sources import cito
from test_failsafe import payload


def feed():
    detail = payload("match")["data"]
    rows = payload("stats")["data"]
    for m in detail["maps"]:
        m["playerStats"] = [s for s in rows if s["mapId"] == m["id"]]
    return detail, rows


def test_embedded_stats_only_one_request(monkeypatch):
    client = cito.CitoClient("test")
    detail, rows = feed()
    calls = []
    monkeypatch.setattr(client, "get", lambda p: calls.append(p) or detail)
    m = client.match(2398326)
    assert calls == ["/cs2/matches/cs2-match-2398326"]
    assert [(mm.map, mm.number, mm.mapstats_id, len(mm.feed_headshots)) for mm in m.maps] == [
        ("Dust 2", 1, None, 10), ("Mirage", 2, None, 10)]
    with pytest.raises(cito.CitoError):
        client.match(2398327)
    rows[0]["headshots"] = None
    assert cito.embedded_stats(detail) is None


def test_complete_embedded_map_survives_followup_outage(db, tmp_path, monkeypatch):
    detail, rows = feed()
    monkeypatch.chdir(tmp_path)
    m = cito.to_match(detail, [dict(s, headshots=None) for s in rows])
    db.save_match(m, source="cito")
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date")
    for p in detail["maps"][0]["playerStats"]:
        p["headshots"] = None
    client = cito.CitoClient("test")
    def fetch(path):
        if path.endswith("/player-stats"):
            raise cito.CitoError("unavailable", status=503)
        return detail
    monkeypatch.setattr(client,"get", fetch)
    recover_api(db, GAPS, False, client, lambda _: None)
    with db.con, db.con.cursor() as c:
        c.execute("SELECT number,count(*) FROM feed_map_hs GROUP BY number")
        assert c.fetchall() == [(2,10)]
        c.execute(GAPS)
        assert c.fetchone()[0] == m.match_id
    assert (tmp_path / "hs-updated").exists()
    assert db.get_state(f"hs-api-check:{m.match_id}") is None


@pytest.mark.parametrize("code", [404, 410, 403, 429, 500])
def test_one_unlisted_match_cannot_block_others_but_global_errors_stop(db, tmp_path, monkeypatch, code):
    from test_mapstats import _k27
    detail, rows = feed()
    m = cito.to_match(detail, [dict(s, headshots=None) for s in rows])
    db.save_match(m, source="cito")
    other,_ = _k27(db)
    monkeypatch.chdir(tmp_path)
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date")
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                     VALUES ('pp','1','headshots','pending',%s)""", (other.match_id,))
    calls = []
    client = cito.CitoClient("test")
    def fetch(path):
        calls.append(path)
        if path.endswith(f"-{other.match_id}"):
            raise cito.CitoError("unavailable", status=code)
        return detail
    def unsupported(mids):
        raise cito.CitoError("single match endpoint only", status=405)
    monkeypatch.setattr(client, "scoreboards", unsupported)
    monkeypatch.setattr(client,"get", fetch)
    recover_api(db, GAPS, False, client, lambda _: None)
    if code in (404,410):
        assert len(calls) == 2 and calls[-1].endswith(f"-{m.match_id}")
        assert db.get_state(f"hs-api-check:{other.match_id}") == "not listed"
        assert (tmp_path / "hs-updated").exists()
        with db.con, db.con.cursor() as c:
            c.execute("SELECT count(*) FROM feed_map_hs WHERE matchid=%s", (m.match_id,))
            assert c.fetchone() == (20,)
    else:
        assert len(calls) == 1 and not (tmp_path / "hs-updated").exists()
        assert db.get_state(f"hs-api-check:{other.match_id}") is None


def test_batched_scores_bind_ids_and_limits(monkeypatch):
    detail, _ = feed()
    client = cito.CitoClient("test")
    calls = []
    def fetch(path, **query):
        calls.append((path,query))
        return [detail]
    monkeypatch.setattr(client, "get", fetch)
    assert client.scoreboards([101,2398326]) == {2398326:detail}
    assert calls == [("/cs2/matches",{"ids":"cs2-match-101,cs2-match-2398326","expand":"full"})]
    for ids in [[],[0,1],[1,1],list(range(1,12)),[True]]:
        with pytest.raises(ValueError):
            client.scoreboards(ids)
    with pytest.raises(cito.CitoError):
        client.scoreboards([101])
    monkeypatch.setattr(client,"get",lambda *a,**k:[detail,detail])
    with pytest.raises(cito.CitoError):
        client.scoreboards([2398326])
    client._track({"X-Cito-Credits-Remaining":"79", "X-RateLimit-Monthly-Remaining":"100"})
    assert client.monthly_remaining == 79


def test_batch_finishes_available_rows_after_last_credit(db, tmp_path, monkeypatch):
    from test_mapstats import _k27
    detail, rows = feed()
    m = cito.to_match(detail, [dict(s, headshots=None) for s in rows])
    db.save_match(m, source="cito")
    other,_ = _k27(db)
    monkeypatch.chdir(tmp_path)
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date")
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                     VALUES ('pp','1','headshots','pending',%s)""", (other.match_id,))
    client = cito.CitoClient("test",reserve=80)
    def fetch(path, **params):
        assert path == "/cs2/matches" and params["expand"] == "full"
        client.monthly_remaining = client.reserve
        return [detail]
    monkeypatch.setattr(client,"get",fetch)
    recover_api(db, GAPS, False, client, lambda _: None)
    assert db.get_state(f"hs-api-check:{other.match_id}") == "not listed"
    with db.con, db.con.cursor() as c:
        c.execute("SELECT count(*) FROM feed_map_hs WHERE matchid=%s", (m.match_id,))
        assert c.fetchone() == (20,)


@pytest.mark.parametrize("bad", ["missing", "forfeit", "status", "order", "identity", "duplicate",
                                 "series", "count", "team", "bad_hs", "negative", "eligible", "map_status"])
def test_reject_inconsistent_match(bad):
    detail, rows = feed()
    if bad == "missing":
        rows.pop()
    elif bad == "forfeit":
        detail["maps"][1]["isForfeit"] = True
    elif bad == "status":
        detail["status"] = "live"
    elif bad == "order":
        detail["maps"][0]["mapNumber"] = 2
    elif bad == "identity":
        rows[1]["matchId"] = "cs2-match-1"
    elif bad == "duplicate":
        rows[1]["playerId"] = rows[0]["playerId"]
    elif bad == "series":
        detail["team2Score"] = 1
    elif bad == "count":
        rows[0]["kills"] = None
    elif bad == "team":
        rows[0]["teamId"] = detail["team2Id"]
    elif bad == "bad_hs":
        rows[0]["headshots"] = rows[0]["kills"] + 1
    elif bad == "negative":
        rows[0]["headshots"] = -1
    elif bad == "eligible":
        detail["maps"][0]["statsEligible"] = False
    else:
        detail["maps"][0]["status"] = "live"
    with pytest.raises(cito.CitoError):
        cito.to_match(detail, rows)


def test_archived_pending_match_stays_visible_without_blocking_current_feed(db, tmp_path, monkeypatch):
    detail, rows = feed()
    m = cito.to_match(detail, [dict(s, headshots=None) for s in rows])
    db.save_match(m, source="cito")
    monkeypatch.chdir(tmp_path)
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date-30")
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                     VALUES ('pp','old','headshots','pending',%s)""", (m.match_id,))
        c.execute(GAPS)
        assert c.fetchone()[0] == m.match_id
    client = cito.CitoClient("test")
    monkeypatch.setattr(client, "get", lambda *a, **kw: pytest.fail("outside the provider history window"))
    recover_api(db, GAPS, False, client, lambda _: None)
    assert db.get_state(f"hs-api-check:{m.match_id}") is None
    assert not (tmp_path / "hs-updated").exists()


def test_recovery_after_incomplete_match(db, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.hs_ready import READY
    d, rows = feed()
    monkeypatch.chdir(tmp_path)
    partial = [dict(rows[0], headshots=None)] + rows[1:]
    m = cito.to_match(d, partial)
    db.save_match(m, source="cito")
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date RETURNING date")
        m.date = cur.fetchone()[0]
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid,note)
                       VALUES ('pp','1','headshots','pending',%s,'headshots for map 1 not scraped yet')""",
                    (m.match_id,))
        cur.execute(READY)
        assert not cur.fetchone()[0]
        cur.execute(GAPS)
        assert cur.fetchone()[0] == m.match_id
        cur.execute("SELECT number,count(*) FROM feed_map_hs GROUP BY number")
        assert cur.fetchall() == [(2,10)]
    calls = []
    client = cito.CitoClient("test")
    monkeypatch.setattr(client, "get", lambda p: calls.append(p) or d)
    assert apply(db, m.match_id, d, rows) == (0,10)
    recover_api(db, GAPS, False, client, lambda _: None)
    assert len(calls) == 1 and (tmp_path / "hs-updated").exists()
    assert apply(db, m.match_id, d, rows, False) == (0,20)
    with db.con, db.con.cursor() as cur:
        cur.execute(READY)
        assert cur.fetchone()[0]
        cur.execute(GAPS)
        assert not cur.fetchall()
        cur.execute("SELECT count(*) FROM map_headshots")
        assert cur.fetchone() == (0,)
        cur.execute("SELECT hs1,hs2,hs_1_2 FROM player_series WHERE playerid=24045")
        assert cur.fetchone() == (5,12,17)
        cur.execute(history.SQL, {"keys":["h0nest"],"since":m.date})
        assert sorted(r[-1] for r in cur.fetchall()) == [5,12]
    stats = grade.load_stats(db, m.date, m.date)
    assert len(stats) == 20 and sorted(stats[stats.playerid == 24045].hs) == [5,12]
    # A primary refresh preserves identical rows and supersedes them on first official HS.
    m.maps = [replace(mm, mapstats_id=number) for number,mm in enumerate(m.maps, 100)]
    db.save_match(m, source="hltv")
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT hs_1_2 FROM player_series WHERE playerid=24045")
        assert cur.fetchone() == (17,)
        cur.execute("INSERT INTO map_headshots VALUES (100,%s,24045,7,4)", (m.match_id,))
        cur.execute("SELECT hs_1_2 FROM player_series WHERE playerid=24045")
        assert cur.fetchone() == (16,)
        cur.execute("UPDATE map_headshots SET k=8 WHERE mapstatsid=100")
        cur.execute("SELECT hs_1_2 FROM player_series WHERE playerid=24045")
        assert cur.fetchone() == (None,)
        cur.execute(history.SQL, {"keys":["h0nest"],"since":m.date})
        assert {r[-1] for r in cur.fetchall()} == {None,12}
        cur.execute(grade.STATS_SQL, {"start":m.date,"end":m.date})
        assert {r[-1] for r in cur.fetchall() if r[3]==24045} == {None,12}
        cur.execute("UPDATE map_headshots SET k=7 WHERE mapstatsid=100")
        cur.execute("UPDATE player_stats SET k=k+1 WHERE k=20 AND playerid=24045")
        cur.execute("SELECT hs_1_2 FROM player_series WHERE playerid=24045")
        assert cur.fetchone() == (None,)
        cur.execute(GAPS)
        assert cur.fetchone()[0] == m.match_id

def test_pending_retry_does_not_wait_for_background_cooldown(db, tmp_path, monkeypatch):
    detail, rows = feed()
    monkeypatch.chdir(tmp_path)
    m = cito.to_match(detail, [dict(s, headshots=None) for s in rows])
    db.save_match(m, source="cito")
    key = f"hs-api-check:{m.match_id}"
    db.set_state(key, "not listed")
    client = cito.CitoClient("test")
    calls = []
    monkeypatch.setattr(client, "get", lambda path: calls.append(path) or detail)
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date")
        c.execute("UPDATE scraper_state SET updated_at=now()-interval '2 hours' WHERE key=%s", (key,))
    recover_api(db, GAPS, False, client, lambda _: None)
    assert not calls
    with db.con, db.con.cursor() as c:
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                     VALUES ('pp','retry','headshots','pending',%s)""", (m.match_id,))
    recover_api(db, GAPS, False, client, lambda _: None)
    assert calls == [f"/cs2/matches/cs2-match-{m.match_id}"]
