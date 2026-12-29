"""The same SQL must agree for archive counts, recent gaps and publication readiness."""
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest

from hltv_scraper import hs_coverage as coverage, hs_recovery as hs
from hltv_scraper.props.confirmed import REVIEWED_SUBS

READY = run_path(str(Path(__file__).parents[1] / "scripts" / "hs_ready.py"))["READY"]


class Every:
    def __init__(self):
        self.ok = True

    def step(self, value):
        self.ok = self.ok and bool(value)

    def finalize(self):
        return self.ok


def board(mid=101, number=1, teams=None):
    con = sqlite3.connect(":memory:")
    con.create_aggregate("bool_and", 1, Every)
    con.executescript("""
        CREATE TABLE match_maps(matchid, number, mapid, mapstatsid, url);
        CREATE TABLE match_overview(matchid, source, date);
        CREATE TABLE player_stats(matchid, mapid, sideid, playerid, teamid, k);
        CREATE TABLE map_headshots(matchid, mapstatsid, playerid, k, hs);
        CREATE TABLE feed_map_hs(matchid, number, mapid, playerid, teamid, k, hs);
        CREATE TABLE prop_grades(matchid, note, market, status);
    """)
    con.execute("INSERT INTO match_maps VALUES (?, ?, 7, 91, '/stats/matches/mapstatsid/91/first-map')", (mid, number))
    con.execute("INSERT INTO match_overview VALUES (?,'hltv',date('now'))", (mid,))
    con.execute("INSERT INTO prop_grades VALUES (?, ?, 'headshots', 'pending')",
                (mid, f"headshots for map {number} not scraped yet"))
    for team, players in (teams or {11: range(1, 6), 22: range(6, 11)}).items():
        for pid in players:
            con.execute("INSERT INTO player_stats VALUES (?,7,0,?,?,17)", (mid, pid, team))
            con.execute("INSERT INTO map_headshots VALUES (?,91,?,17,9)", (mid, pid))
    return con


def states(db, expected):
    def one(query):
        return db.execute(query.replace("current_date-21", "date('now','-21 days')")).fetchone()[0]
    assert one(f"SELECT count(*) FROM ({coverage.COMPLETE_MAPS})") == expected
    assert one(f"SELECT count(*) FROM match_maps mm WHERE {coverage.INCOMPLETE}") == 1 - expected
    assert one(READY) == expected


@pytest.mark.parametrize("change", [
    "DELETE FROM player_stats WHERE playerid=5",
    "DELETE FROM player_stats",
    "UPDATE player_stats SET teamid=22 WHERE playerid=5",
    "UPDATE player_stats SET teamid=33 WHERE playerid=5",
    "UPDATE player_stats SET playerid=6 WHERE playerid=5",
    "UPDATE map_headshots SET playerid=12 WHERE playerid=5",
    "UPDATE map_headshots SET k=16 WHERE playerid=5",
    "UPDATE map_headshots SET hs=18 WHERE playerid=5",
    "UPDATE map_headshots SET matchid=102 WHERE playerid=5",
    "INSERT INTO player_stats VALUES (101,7,0,11,11,17); INSERT INTO map_headshots VALUES (101,91,11,17,4)",
])
def test_per_map_roster(change):
    db = board()
    states(db, True)
    db.executescript(change)
    states(db, False)


@pytest.mark.parametrize("mid,number,team", REVIEWED_SUBS)
def test_signed_substitution_requires_all_exact_ids_and_five_opponents(mid, number, team):
    players = sorted(REVIEWED_SUBS[mid, number, team])
    db = board(mid, number, {team: players, 22: range(1, 6)})
    states(db, True)
    db.execute("DELETE FROM player_stats WHERE playerid=5")
    states(db, False)
    db.execute("INSERT INTO player_stats VALUES (?,7,0,5,22,17)", (mid,))
    db.execute("UPDATE player_stats SET playerid=99 WHERE playerid=?", (players[-1],))
    db.execute("UPDATE map_headshots SET playerid=99 WHERE playerid=?", (players[-1],))
    states(db, False)
    db.execute("DELETE FROM player_stats WHERE playerid=99")
    states(db, False)


def test_historical_short_roster_without_missing_slots_stays_archived_but_not_ready():
    db = board()
    db.execute("DELETE FROM player_stats WHERE playerid=5")
    db.execute("DELETE FROM map_headshots WHERE playerid=5")
    db.execute("UPDATE match_overview SET date=date('now','-22 days')")
    archive = coverage.COMPLETE_MAPS.replace("current_date-21", "date('now','-21 days')")
    assert db.execute(archive).fetchall() == [(101, 1, 91)]
    assert not db.execute(READY).fetchone()[0]
    db.execute("DELETE FROM map_headshots WHERE playerid=6")
    assert not db.execute(archive).fetchall()


def test_fallback_must_match_map_team_and_kills_and_never_hide_a_dispute():
    db = board()
    db.execute("INSERT INTO feed_map_hs SELECT matchid,1,mapid,playerid,teamid,k,5 FROM player_stats")
    db.execute("UPDATE map_headshots SET k=1 WHERE playerid=5")
    states(db, False)
    db.execute("DELETE FROM map_headshots")
    states(db, True)
    for field in ("teamid", "matchid", "number", "playerid", "mapid", "k", "hs"):
        db.execute("SAVEPOINT original")
        db.execute(f"UPDATE feed_map_hs SET {field}=999 WHERE playerid=5")
        states(db, False)
        db.execute("ROLLBACK TO original")


@pytest.mark.parametrize("url,linked", [
    ("/stats/matches/mapstatsid/92/second-map", True),
    ("/stats/matches/mapstatsid/91/wrong-map", False),
    (None, False),
])
def test_issue_links_only_the_missing_map_with_the_exact_stats_id(tmp_path, monkeypatch, url, linked):
    db = board()
    db.execute("ALTER TABLE prop_grades ADD COLUMN maps TEXT")
    db.execute("DELETE FROM prop_grades")
    db.execute("INSERT INTO match_maps VALUES (101,2,8,92,?)", (url,))

    class Cursor:
        def execute(self, sql, args=()):
            self.result = db.execute(sql.replace("%s", "?").replace("current_date - 21", "date('now','-21 days')"), args)

        def fetchall(self):
            return self.result.fetchall()

    con = nullcontext()
    con.cursor = lambda: nullcontext(Cursor())
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(hs, "publication_state", lambda cur: ([], 0))
    hs.report(SimpleNamespace(con=con), dry=True)
    issue = (tmp_path / "hs-gap.md").read_text()
    assert "0 pending headshot offers" in issue and "Map 1" not in issue and "Map 2" in issue
    assert ("[Map 2]" in issue) == linked
    assert ("/mapstatsid/92/second-map" in issue) == linked
    assert "wrong-map" not in issue


def test_postgres_archive_gap_and_ready_agree_on_partial_lineup(db):
    from test_mapstats import _k27
    m, nuke = _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("DELETE FROM match_maps WHERE mapstatsid<>%s", (nuke.mapstats_id,))
        cur.execute("""INSERT INTO map_headshots
                       SELECT mm.mapstatsid,mm.matchid,ps.playerid,ps.k,ps.k/2 FROM match_maps mm
                       JOIN player_stats ps USING(matchid,mapid) WHERE ps.sideid=0""")
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid,note)
                       VALUES ('pp','1','headshots','pending',%s,'headshots for map 1 not scraped yet')""",
                    (m.match_id,))
        for complete in (True, False):
            cur.execute(coverage.COMPLETE_MAPS)
            assert bool(cur.fetchall()) == complete
            cur.execute(hs.GAPS)
            assert bool(cur.fetchall()) != complete
            cur.execute(READY)
            assert cur.fetchone()[0] == complete
            if complete:
                cur.execute("""DELETE FROM player_stats WHERE ctid IN (
                    SELECT ps.ctid FROM player_stats ps JOIN match_maps mm USING(matchid,mapid)
                    WHERE ps.sideid=0 LIMIT 1)""")
