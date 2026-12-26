from hltv_scraper.demos import DemoMap, DemoPlayer
from hltv_scraper.hs_recovery import verified, recover, GAPS, DUE


def replay(roster):
    return DemoMap("map.dem", "Nuke", {str(i): DemoPlayer(nick, str(i), k, k//2)
                                        for i, nick, k in roster})


def test_exact_scoreboard():
    roster = [(p, f"nick{p}", 10) for p in range(10)]
    m = replay(roster)
    assert len(verified([m], "Nuke", roster)) == 10
    m.players["0"].name = "[TAG] nick0"
    assert len(verified([m], "Nuke", roster)) == 10
    m.complete_flags = False
    assert not verified([m], "Nuke", roster)
    m.complete_flags = True
    assert not verified([m], "Dust 2", roster)
    assert not verified([m, m], "Nuke", roster)
    assert not verified([m], "Nuke", roster[:-1])
    for nick, k, hs in [("other",10,5), ("nick1",10,5), ("nick0",11,5), ("nick0",10,11)]:
        m.players["0"] = DemoPlayer(nick, "0", k, hs)
        assert not verified([m], "Nuke", roster)


def test_coverage_excludes_retired_ids_and_partial_or_disputed_maps(db):
    from test_mapstats import _k27
    from hltv_scraper.mcp_server import MISSING_SQL
    from hltv_scraper.validate import health_check
    m, nuke = _k27(db)
    sid = nuke.mapstats_id
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=current_date")
        c.execute("""INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs)
                     SELECT %s,matchid,playerid,k,k/2 FROM match_maps JOIN player_stats USING(matchid,mapid)
                     WHERE sideid=0 AND mapstatsid=%s""", (9001, sid))
        c.execute("""INSERT INTO map_headshots SELECT %s,matchid,playerid,k,hs FROM map_headshots
                     WHERE mapstatsid=9001 ORDER BY playerid LIMIT 9""", (sid,))
    db.set_state("refused:overview", '{"refused":1}')
    assert db.mapstats_coverage()["maps_with_headshots"] == 0
    assert db.headshot_coverage()["maps_with_headshots"] == 0
    assert db.maps_without_headshots() == len(db.headshots_todo()) == 3
    assert len(db.frame(MISSING_SQL, {"days": 1})) == 3
    with db.con, db.con.cursor() as c:
        c.execute("""INSERT INTO map_headshots SELECT %s,matchid,playerid,k,hs FROM map_headshots
                     WHERE mapstatsid=9001 ORDER BY playerid DESC LIMIT 1""", (sid,))
    assert db.maps_without_headshots() == len(db.headshots_todo()) == 2
    assert db.mapstats_coverage()["maps_with_headshots"] == 1
    counts = {r["check"]: r["count"] for r in health_check(db)}
    assert counts["mapstats_refused"] == 2 and counts["overview_unread"] == 3
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE map_headshots SET k=k+1 WHERE mapstatsid=%s", (sid,))
    assert db.maps_without_headshots() == len(db.frame(MISSING_SQL, {"days": 1})) == 3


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

def test_workflow_replay_unavailable(db, monkeypatch, tmp_path):
    import gzip
    from test_mapstats import _k27
    from hltv_scraper import hs_recovery as hs

    m, _ = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("INSERT INTO raw_pages(matchid,url,html_gz) VALUES (%s,%s,%s)",
                    (m.match_id, "https://www.hltv.org/matches/2398978/example",
                     gzip.compress(b'<a data-demo-link="/download/demo/123"></a>')))
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                       VALUES ('pp','1','headshots','pending',%s)""", (m.match_id,))
    calls = []

    def refused(link, *args):
        calls.append(link)
        raise hs.demos.BlockedError("refused")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HLTV_DB_DSN", "fixture")
    monkeypatch.setenv("HS_WRITE", "1")
    monkeypatch.setattr(hs, "Database", lambda *a, **kw: db)
    monkeypatch.setattr(hs.demos, "download", refused)
    hs.main()
    hs.main()
    assert calls == ["https://www.hltv.org/download/demo/123"]
    assert "2398978" in (tmp_path / "hs-gap.md").read_text()
    assert not (tmp_path / "hs-updated").exists()
    assert db.maps_without_headshots() == 3


def test_partial_map_is_reported_and_conflicting_replay_never_overwrites(db):
    from test_mapstats import _k27
    m, nuke = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("UPDATE match_maps SET mapstatsid=NULL WHERE mapstatsid<>%s", (nuke.mapstats_id,))
        cur.execute('''SELECT ps.playerid,p.name,ps.k FROM player_stats ps JOIN maps m USING(mapid)
                       JOIN players p USING(playerid) WHERE m.name='Nuke' AND sideid=0 ORDER BY ps.k DESC''')
        roster = cur.fetchall()
        pid, nick, k = roster[0]
        cur.execute("INSERT INTO map_headshots(mapstatsid,matchid,playerid,k,hs) VALUES (%s,%s,%s,%s,0)",
                    (nuke.mapstats_id, m.match_id, pid, k))
        cur.execute(GAPS)
        assert len(cur.fetchall()) == 1
    demo = replay(roster)
    assert recover(db, m.match_id, [demo], "fixture", dry=False) == 0
    demo.players[str(pid)].headshots = 0
    assert recover(db, m.match_id, [demo], "fixture", dry=False) == 1
    with db.con, db.con.cursor() as cur:
        cur.execute(GAPS)
        assert not cur.fetchall()
        cur.execute("SELECT count(*), min(hs) FROM map_headshots")
        assert cur.fetchone() == (10, 0)

def test_regrade_quick_read_only_when_requested_map_ready(db, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.hs_ready import READY
    from test_mapstats import _k27
    m, nuke = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid,note)
                       VALUES ('pp','1','headshots','pending',%s,'headshots for map 1 not scraped yet')""",
                    (m.match_id,))
        cur.execute(READY)
        assert not cur.fetchone()[0]
        cur.execute("""SELECT ps.playerid,p.name,ps.k FROM player_stats ps JOIN maps m USING(mapid)
                       JOIN players p USING(playerid) WHERE m.name='Nuke' AND sideid=0""")
        maps = [replay(cur.fetchall())]
    assert recover(db, m.match_id, maps, "fixture", dry=False) == 1
    with db.con, db.con.cursor() as cur:
        cur.execute(READY)
        assert cur.fetchone()[0]
        cur.execute("UPDATE prop_grades SET note='headshots for map 2 not scraped yet'")
        cur.execute(READY)
        assert not cur.fetchone()[0]


def test_official_recovery_strict_and_repeatable(db, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    import pytest
    from scripts.hs_official import import_map
    from test_mapstats import _k27

    m, nuke = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("""SELECT ps.playerid,ps.k FROM player_stats ps JOIN maps m USING(mapid)
                       WHERE m.name='Nuke' AND sideid=0 ORDER BY playerid""")
        roster = cur.fetchall()
    def submit(delta=0, corrupt=0):
        pairs = ""
        check = 0
        for pid, k in roster:
            hs = min(k, k//2+delta)
            pairs += f"{k:02d}{hs:02d}"
            for n in (pid, k, hs):
                check = (check*31+n)%1000000007
        return import_map(db, nuke.mapstats_id, pairs, check+corrupt)
    with pytest.raises(ValueError):
        submit(corrupt=1)
    assert submit() == 10
    assert submit() == 0
    with pytest.raises(ValueError):
        submit(delta=1)
    assert submit() == 0
    from hltv_scraper.hs_receipts import restore
    sid = nuke.mapstats_id
    assert db.get_state(f"verified-hs:{sid}")
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_headshots WHERE mapstatsid=%s AND playerid=%s", (sid,roster[0][0]))
    assert restore(db, GAPS) == 0
    assert restore(db, GAPS, False) == 1
    assert restore(db, GAPS, False) == 0
    assert submit() == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_headshots WHERE mapstatsid=%s", (sid,))
        cur.execute("UPDATE player_stats SET k=k+1 WHERE playerid=%s", (roster[1][0],))
    assert restore(db, GAPS, False) == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE player_stats SET k=k-1 WHERE playerid=%s", (roster[1][0],))
    assert restore(db, GAPS, False) == 10
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE map_headshots SET hs=%s WHERE mapstatsid=%s AND playerid=%s",
                    (roster[1][1]//2 + 1, sid,roster[1][0]))
        cur.execute("DELETE FROM map_headshots WHERE mapstatsid=%s AND playerid=%s", (sid,roster[0][0]))
    assert restore(db, GAPS, False) == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_headshots WHERE mapstatsid=%s", (sid,))
        cur.execute("INSERT INTO mapstats_pages(mapstatsid,matchid,kind,parser_version) VALUES (%s,%s,'overview',1)",
                    (sid,m.match_id))
    assert restore(db, GAPS, False) == 0


def test_rebuild_from_hltv_without_downloads(db):
    from test_mapstats import _k27, OVERVIEW, load, parse_mapstats_detail
    from hltv_scraper.hs_recovery import restore_scoreboards

    m, nuke = _k27(db)
    sid = nuke.mapstats_id
    db.save_mapstats_overview(m.match_id, sid, parse_mapstats_detail(load(OVERVIEW)))
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("SELECT playerid,k,hs FROM map_headshots ORDER BY playerid")
        truth = cur.fetchall()
        cur.execute("DELETE FROM map_headshots WHERE playerid=%s", (truth[0][0],))
        cur.execute("UPDATE map_headshots SET hs=k+1 WHERE playerid=%s", (truth[1][0],))
    assert restore_scoreboards(db, False) == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_headshots WHERE playerid=%s", (truth[1][0],))
    assert restore_scoreboards(db) == 0
    assert restore_scoreboards(db, False) == 2
    assert restore_scoreboards(db, False) == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT playerid,k,hs FROM map_headshots ORDER BY playerid")
        assert cur.fetchall() == truth


def test_regrade_acks_only_the_exact_published_revision(db, monkeypatch):
    import pandas as pd
    import pytest
    import psycopg2
    from pathlib import Path
    from hltv_scraper.hs_coverage import flag_regrade
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.hs_ready import check
    lines = pd.DataFrame()
    grades = pd.DataFrame([dict(book="pp", line_id="1", market="headshots", status="graded")])
    with db.con, db.con.cursor() as c:
        assert check(c) == (False, None)
        flag_regrade(c)
        ready, first = check(c)
        assert ready and len(first) == 32
        assert check(c) == (True, first)  # a lost job does not consume it
        flag_regrade(c)
        _, second = check(c)
        assert second != first
    for data,revision in ((grades,first), (lines,second), (None,second)):
        db.save_props(lines, data, None, hs_revision=revision)
        assert db.get_state("hs:regrade") == second
    with pytest.raises(psycopg2.IntegrityError):
        db.save_props(lines, grades, {None:{"ok": True}}, hs_revision=second)
    assert db.get_state("hs:regrade") == second
    db.save_props(lines, grades, None, hs_revision=second)
    assert db.get_state("hs:regrade") is None
    db.save_props(lines, lines, None)
    with db.con, db.con.cursor() as c:
        c.execute("SELECT count(*) FROM prop_grades")
        assert c.fetchone() == (1,)


def test_alert_needs_current_committed_publication_and_no_unresolved_offers(db, monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts.hs_ready import published
    with db.con, db.con.cursor() as cur:
        assert not published(cur)
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,start_time)
                       VALUES ('pp','good','headshots','graded',now()-interval '6 hours')""")
        assert published(cur)
        cur.execute("INSERT INTO scraper_state(key,value) VALUES ('hs:regrade','in flight')")
        assert not published(cur)
        cur.execute("DELETE FROM scraper_state WHERE key='hs:regrade'")
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,start_time)
                       VALUES ('ud','missing','headshots','pending',now()-interval '7 hours')""")
        assert not published(cur)


def test_unattached_or_delayed_scores_cannot_pass_on_an_empty_map_queue(db, tmp_path, monkeypatch):
    from hltv_scraper.hs_recovery import report
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    with db.con, db.con.cursor() as c:
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,start_time) VALUES
            ('pp','archive','headshots','no_match','2026-10-10 10:00Z'),
            ('pp','later','headshots','pending',now()+interval '1 hour'),
            ('pp','kills','kills','pending',now()-interval '7 hours')""")
    report(db,False)
    alert = tmp_path / "hs-gap.md"
    assert not alert.exists()
    assert "before December 2026** 1" in (tmp_path / "summary").read_text()
    with db.con, db.con.cursor() as c:
        c.execute("""INSERT INTO prop_grades(book,line_id,market,status,start_time) VALUES
            ('pp','lost','headshots','no_match','2026-12-02 10:00Z'),
            ('pp','overdue','headshots','pending',now()-interval '7 hours'),
            ('pp','unknown','headshots','pending',NULL)""")
        c.execute("UPDATE prop_grades SET updated_at=now()-interval '2 hours'")
        c.execute("""INSERT INTO scraper_state(key,value,updated_at)
                     VALUES ('hs:regrade','unpublished',now()-interval '1 hour')""")
    report(db,False)
    assert (tmp_path / "hs-publication-failed").exists()
    assert all(x in alert.read_text() for x in ("1 unmatched","1 headshot lines pending",
                                                "1 unsettled","90 minutes","45 minutes"))
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE prop_grades SET status='graded', updated_at=now() WHERE market='headshots'")
        c.execute("DELETE FROM scraper_state WHERE key='hs:regrade'")
    report(db,False)
    assert not alert.exists()
    assert not (tmp_path / "hs-publication-failed").exists()
