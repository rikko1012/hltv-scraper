"""A protected grade is still a priority if its scoreboard goes missing."""
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from hltv_scraper import hs_backup, hs_recovery as hs, hs_scoreboard
from test_hs_rosters_1229 import board


def fixture():
    con = board()
    con.execute("DELETE FROM prop_grades")
    con.execute("ALTER TABLE prop_grades ADD COLUMN maps TEXT")
    con.execute("INSERT INTO match_maps VALUES (101,2,8,92,'/stats/matches/mapstatsid/92/map-two')")
    con.executemany("INSERT INTO prop_grades VALUES (101,?,'headshots','graded','1-2')",
                    [(f"published {i}",) for i in range(10)])
    return con


def translate(sql):
    return sql.replace("current_date - 21", "date('now','-21 days')").replace("%s", "?")


def test_held_grades_still_receive_priority_on_the_exact_missing_map():
    con = fixture()
    def rows():
        return [(row[0], row[2]) for row in con.execute(translate(hs.GAPS))]
    assert rows() == [(101, 10)]
    con.execute("DELETE FROM map_headshots")
    assert rows() == [(101, 10)]  # One offer covers two maps. Count it once.
    con.execute("INSERT INTO prop_grades VALUES (101, NULL, 'headshots', 'pending', '2')")
    assert rows() == [(101, 11)]
    con.execute("UPDATE match_overview SET date=date('now','-22 days')")
    assert rows() == [(101, 1)]  # Only actual pending outside the recovery window.
    con.execute("DELETE FROM prop_grades WHERE status='pending'")
    assert rows() == []


def test_published_offer_missing_its_page_is_still_recoverable():
    con = fixture()
    con.execute("UPDATE match_maps SET mapstatsid=NULL,url=NULL WHERE number=2")
    assert con.execute(translate(hs.GAPS)).fetchone()[2] == 10
    con.execute("UPDATE prop_grades SET maps='1'")
    assert con.execute(translate(hs.GAPS)).fetchall() == []
    con.execute("UPDATE prop_grades SET maps='2-3'")
    assert con.execute(translate(hs.GAPS)).fetchone()[2] == 10
    con.execute("UPDATE match_overview SET date=date('now','+1 day')")
    assert con.execute(translate(hs.GAPS)).fetchall() == []


def test_secondary_check_is_scoped_to_one_official_match():
    con = fixture()
    assert list(con.execute(translate(hs.GAP_FOR_MATCH), (101,))) == list(con.execute(translate(hs.GAPS)))
    assert list(con.execute(translate(hs.GAP_FOR_MATCH), (102,))) == []
    for first in range(1, 6):
        for last in range(first, 6):
            scope = str(first) if first == last else f"{first}-{last}"
            con.execute("UPDATE prop_grades SET maps=?", (scope,))
            expected = 10 if first <= 2 <= last else 0
            assert con.execute(translate(hs.GAP_FOR_MATCH), (101,)).fetchone()[2] == expected


@pytest.mark.parametrize("scope,status,market,expected", [
    ("1", "graded", "headshots", 0), ("2", "graded", "headshots", 1),
    ("3", "graded", "headshots", 0), ("1-3", "graded", "headshots", 1),
    ("1-2", "void", "headshots", 0), ("2", "graded", "kills", 0),
    (None, "graded", "headshots", 0), ("1-2", "no_match", "headshots", 0),
    ("1", "pending", "headshots", 1),
])
def test_only_supported_scope_is_prioritized(scope, status, market, expected):
    con = fixture()
    con.execute("DELETE FROM prop_grades")
    con.execute("INSERT INTO prop_grades VALUES (101,NULL,?,?,?)", (market, status, scope))
    con.execute("INSERT INTO prop_grades VALUES (999,NULL,'headshots','graded','2')")
    assert con.execute(translate(hs.GAPS)).fetchone()[2] == expected


def test_report_distinguishes_protected_and_pending_in_one_snapshot(tmp_path, monkeypatch):
    con = fixture()
    con.execute("INSERT INTO prop_grades VALUES (101,NULL,'headshots','pending','2')")
    class Cursor:
        def execute(self, sql, args=()):
            self.result = con.execute(translate(sql), args)

        def fetchall(self):
            return self.result.fetchall()
    ctx = nullcontext()
    ctx.cursor = lambda: nullcontext(Cursor())
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(hs, "publication_state", lambda _cur: ([], 0))
    hs.report(SimpleNamespace(con=ctx), dry=True)
    report = (tmp_path/"hs-gap.md").read_text()
    assert "1 pending" in report and "10 previously graded" in report
    assert "Map 1" not in report and report.count("[Map 2]") == 1


def test_saved_offer_is_due_after_an_hour_without_weakening_source_holds(db, tmp_path, monkeypatch):
    from test_feed_hs import feed
    from hltv_scraper.sources import cito
    detail, stats = feed()
    match = cito.to_match(detail, stats)
    mid = match.match_id
    db.save_match(match, source="cito")
    monkeypatch.chdir(tmp_path)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
        cur.execute("DELETE FROM feed_map_hs WHERE number=2")
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,maps,status,matchid)
                       VALUES ('prizepicks','a','headshots','1-2','graded',%s)""", (mid,))
        cur.execute("INSERT INTO scraper_state(key,value,updated_at) VALUES (%s,'checked',now()-interval '59 minutes')",
                    (f"demo-check:{mid}",))
        cur.execute(hs.GAPS + hs.DUE)
        assert cur.fetchall() == []
        cur.execute("UPDATE scraper_state SET updated_at=now()-interval '61 minutes' WHERE key=%s",
                    (f"demo-check:{mid}",))
        cur.execute(hs.GAPS + hs.DUE)
        assert [(r[0], r[2]) for r in cur.fetchall()] == [(mid, 1)]
        cur.execute(hs.GAPS + hs_scoreboard.DUE)
        assert not cur.fetchall()  # Independent source requires HLTV.
        cur.execute("INSERT INTO scraper_state(key,value,updated_at) VALUES (%s,'checked',now()-interval '61 minutes')",
                    (f"hs-api-check:{mid}",))
    client = cito.CitoClient("test")
    called = []
    monkeypatch.setattr(client, "get", lambda path: called.append(path) or detail)
    hs_backup.recover_api(db, hs.GAPS, False, client, lambda _: None)
    assert called == [f"/cs2/matches/cs2-match-{mid}"]
    with db.con, db.con.cursor() as cur:
        cur.execute(hs.GAPS)
        assert cur.fetchall() == []
        cur.execute("SELECT count(*) FROM feed_map_hs WHERE number=2")
        assert cur.fetchone()[0] == 10
        cur.execute("SELECT status FROM prop_grades")
        assert cur.fetchall() == [("graded",)]
