"""Integration tests against a real PostgreSQL (set HLTV_TEST_DSN)."""

from dataclasses import replace
from datetime import date

import psycopg2
import pytest
from conftest import load
from hltv_scraper.analysis import fantasy_sheets, player_performance, write_workbook
from hltv_scraper.db import Database
from hltv_scraper.models import MapScore, RankedTeam, Result
from hltv_scraper.parsers import parse_fantasy, parse_match, parse_rankings

DAY = date(2026, 6, 20)


def seeded(db):
    db.save_rankings(parse_rankings(load("rankings.html")), on=date(2026, 6, 10))
    match = parse_match(load("match_tyloo_9z.html"), 2394892)
    db.save_match(match)
    return match


def count(db, table):
    return db.frame(f"SELECT count(*) AS n FROM {table}")["n"][0]


def test_rankings_resolve_missing_ids_by_name(db):
    teams = parse_rankings(load("rankings.html"))
    db.save_rankings(teams, on=date(2026, 6, 1))
    assert count(db, "team_rankings") == 3  # TYLOO has no id and is unknown yet
    seeded(db)  # the match page teaches us TYLOO's id
    db.save_rankings(teams, on=date(2026, 6, 11))
    latest = db.latest_ranking()
    assert latest["name"].tolist() == ["Vitality", "Spirit", "9z", "TYLOO"]
    assert db.latest_ranking(top=2)["teamid"].tolist() == [9565, 7020]


def test_match_page_refetch_preserves_ranking_clock_and_replaces_html(db):
    html = load("match_tyloo_9z.html")
    match = parse_match(html, 2394892)
    db.save_match(match, html, "first")

    def clocks():
        with db.con, db.con.cursor() as cur:
            cur.execute("SELECT fetched_at, earliest_known_at, url FROM raw_pages WHERE matchid = 2394892")
            return cur.fetchone()

    first, earliest, url = clocks()
    assert first == earliest and url == "first"
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT first_rank_snapshot FROM raw_pages WHERE matchid = 2394892")
        snap = cur.fetchone()[0]
        assert snap == {"day": None, "ranks": {str(t.team_id): None for t in (match.team1, match.team2)}}
    db.save_match(match, html.replace("TYLOO", "UPDATED"), "correction")
    latest, retained, url = clocks()
    assert latest >= first and retained == first and url == "correction"
    (_, _, archived), = db.raw_pages()
    assert "UPDATED" in archived
    db.save_match(match)  # a parser replay is not a new page
    assert clocks() == (latest, retained, url)


def test_existing_fetch_survives_migration_and_repeated_refetches(db):
    html = load("match_tyloo_9z.html")
    match = parse_match(html, 2394892)
    with db.con, db.con.cursor() as cur:
        cur.execute("ALTER TABLE raw_pages DROP COLUMN earliest_known_at, DROP COLUMN first_rank_snapshot")
        cur.execute("INSERT INTO raw_pages (matchid, url, html_gz, fetched_at) "
                    "VALUES (2394892, 'old', %s, '2026-12-03 23:59:00+00') RETURNING fetched_at", (b"old",))
        first = cur.fetchone()[0]
    db.init_schema(force=True)
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT fetched_at, earliest_known_at FROM raw_pages WHERE matchid = 2394892")
        assert cur.fetchone() == (first, None)
    for name in ("a", "b"):
        db.save_match(match, html, name)
        with db.con, db.con.cursor() as cur:
            cur.execute("SELECT fetched_at, earliest_known_at FROM raw_pages WHERE matchid = 2394892")
            updated, retained = cur.fetchone()
            assert updated != first and retained == first
            cur.execute("SELECT first_rank_snapshot FROM raw_pages WHERE matchid = 2394892")
            assert cur.fetchone()[0] is None  # no original rank evidence was available


def test_in_place_rank_changes_never_rewrite_first_match_evidence(db):
    html = load("match_tyloo_9z.html")
    match = parse_match(html, 2394892)
    db.save_match(match)
    a, b = match.team1.team_id, match.team2.team_id
    with db.con, db.con.cursor() as cur:
        cur.execute("INSERT INTO team_rankings (date, teamid, rank) VALUES "
                    "('2001-12-04', %s, 198), ('2001-12-04', %s, 147), ('2100-01-01', %s, 99)", (a,b,a))
    db.save_match(match, html, "first")
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE team_rankings SET rank = 201 WHERE teamid = %s", (a,))
    db.save_match(match, html, "second")
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT first_rank_snapshot, url FROM raw_pages WHERE matchid = 2394892")
        assert cur.fetchone() == ({"day": "2001-12-04", "ranks": {str(a): 198, str(b): 147}}, "second")


def test_save_match_is_idempotent(db):
    match = seeded(db)
    counts = {t: count(db, t) for t in ("match_overview", "matches", "player_stats", "players")}
    assert counts == {"match_overview": 1, "matches": 14, "player_stats": 90, "players": 10}
    db.save_match(match)
    assert {t: count(db, t) for t in counts} == counts
    assert db.known_match_ids() == {2394892}


def test_new_maps_are_registered(db):
    match = seeded(db)
    extra = replace(match, match_id=1, scores=[MapScore(4863, "Brand New", "total", 13)], player_stats=[], players={})
    db.save_match(extra)
    assert "Brand New" in db.table("maps")["name"].tolist()


def test_queries(db):
    seeded(db)
    wr = db.query("winrate", teamid=9996, mapid=None, opponentid=None, start_date=DAY)
    assert dict(zip(wr["map"], wr["win_prct"])) == {"All": 100, "Overpass": 100, "Inferno": 100}
    wr = db.query("winrate", teamid=4863, mapid=0, opponentid=9996, start_date=DAY)
    assert (wr["n_wins"][0], wr["n_games"][0]) == (0, 1)
    assert db.query("winrate", teamid=4863, mapid=0, opponentid=None, start_date=date(2027, 1, 1)).empty

    hist = db.query("match_history", teamid=4863, mapid=0, sideid=0, start_date=DAY)
    assert hist[["team", "score", "opponent", "score_opponent", "event"]].values.tolist() == [
        ["TYLOO", 0, "9z", 2, "IEM Cologne Major 2026 Stage 2"]
    ]
    rating = db.query("player_rating", playerid=19645, mapid=0, sideid=0, start_date=DAY)
    assert float(rating["avg_rating"][0]) == 1.06

    perf = player_performance(db, min_maps=1, start_date=DAY)
    assert len(perf) == 10 and perf["maps_played"].eq(2).all()
    assert perf["score_performance"].between(0, 1).all()
    assert perf.set_index("player").loc["JamYoung", "team"] == "TYLOO"
    only_9z = player_performance(db, min_maps=1, team_ids=[9996], start_date=DAY)
    assert set(only_9z["team"]) == {"9z"}


def test_fantasy_import_and_spreadsheet(db, tmp_path, monkeypatch):
    seeded(db)
    picks = parse_fantasy(load("fantasy.html"))
    skipped = db.save_fantasy(picks)
    assert [p.team for p in skipped] == ["Unknown Five"]
    assert count(db, "fantasies") == 3

    ratings = db.query("fantasy_ratings", fantasyid=612, vs=None, event_only=False, win=None, start_date=DAY)
    by_player = ratings.set_index("playerid")
    assert float(by_player.loc[19645, "avg_rating"]) == 1.06 and by_player.loc[19645, "n_games"] == 1
    won = db.query("fantasy_ratings", fantasyid=612, vs=None, event_only=True, win=True, start_date=DAY)
    assert won.set_index("playerid").loc[19645, "n_games"] == 0  # TYLOO lost
    assert won.set_index("playerid").loc[12092, "n_games"] == 1  # 9z won

    monkeypatch.setattr("hltv_scraper.db.date", type("D", (), {"today": staticmethod(lambda: DAY)}))
    sheets = fantasy_sheets(db, 612)
    overview = sheets["Overview"].set_index("player")
    assert overview.loc["JamYoung", "avg_points"] == (1.06 - 1) * 50
    assert sheets["Head to Head Teams"].set_index("Team \\ Opponent").loc["9z", "TYLOO"] == "100.0 (1)"
    path = write_workbook(sheets, tmp_path / "out.xlsx")
    assert path.stat().st_size > 0


def test_queue_archive_and_reparse(db):
    from hltv_scraper import pipeline
    from hltv_scraper.models import Result

    html = load("match_tyloo_9z.html")
    result = Result(2394892, "TYLOO", 0, "9z", 2, "IEM Cologne", "https://www.hltv.org/matches/2394892/x", "bo3")
    other = replace(result, match_id=2394000, url="https://www.hltv.org/matches/2394000/y")
    assert db.enqueue([result, other]) == 2
    assert db.enqueue([result]) == 0
    assert [r.match_id for r in db.pending()] == [2394892, 2394000]

    db.mark_failed(2394000, "BlockedError: nope")
    db.save_match(pipeline.build_match(html + "<script>var x = 1;</script>", result), html, result.url)
    assert [r.match_id for r in db.pending()] == [2394000]
    assert db.pending(max_attempts=1) == []
    assert db.reset_failed() == 1 and len(db.pending(max_attempts=1)) == 1
    summary = dict(zip(db.queue_summary()["status"], db.queue_summary()["matches"]))
    assert summary == {"done": 1, "pending": 1}

    # wipe the extracted data, then rebuild it from the archive alone
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM match_overview")
    assert count(db, "player_stats") == 0
    report = pipeline.reparse(db)
    assert report.scraped == [2394892] and not report.failed
    assert count(db, "player_stats") == 90 and count(db, "matches") == 14
    (_, _, archived), = db.raw_pages()
    assert "<script" not in archived and "stats-content" in archived


def test_validation_issues_and_health_check(db):
    from hltv_scraper.validate import health_check, validate_match

    match = parse_match(load("match_tyloo_9z.html"), 2394892)
    assert validate_match(match, today=DAY) == []  # the real page is clean

    broken = replace(match, player_stats=[replace(s, rating=25.0) if i == 0 else s
                                          for i, s in enumerate(match.player_stats)])
    issues = validate_match(broken, today=DAY)
    assert [i.code for i in issues] == ["stat_out_of_range"]
    db.save_match(broken, issues=issues)
    assert db.table("data_issues")["code"].tolist() == ["stat_out_of_range"]

    report = {r["check"]: r for r in health_check(db)}
    assert report["rating_outliers"]["count"] == 1 and not report["rating_outliers"]["ok"]
    assert report["data_errors"]["count"] == 1
    assert report["matches_without_stats"]["ok"] and report["gave_up"]["ok"]

    db.save_match(match, issues=validate_match(match, today=DAY))  # fixed on re-save
    report = {r["check"]: r for r in health_check(db)}
    assert report["rating_outliers"]["ok"] and report["data_errors"]["ok"]


def test_waiting_matches_do_not_use_attempts(db):
    from hltv_scraper.models import Result

    r = Result(1, "A", 0, "B", 0, "E", "https://www.hltv.org/matches/1/a-vs-b", "bo3")
    db.enqueue([r])
    db.mark_waiting(1, "no stats yet", minutes=10)
    assert db.pending() == []  # not due for 10 minutes
    q = db.table("scrape_queue").iloc[0]
    assert (q.status, q.attempts) == ("waiting", 0)
    db.mark_waiting(1, "no stats yet", minutes=0)
    assert [p.match_id for p in db.pending()] == [1]


def test_revalidation_clears_flags_when_rules_change(db):
    from hltv_scraper import pipeline
    from hltv_scraper.validate import Issue

    match = parse_match(load("match_tyloo_9z.html"), 2394892)
    high_ekast = replace(match, player_stats=[replace(s, ekast=120.0) if i == 0 else s
                                              for i, s in enumerate(match.player_stats)])
    # stored with a flag from an older, stricter rule
    db.save_match(high_ekast, issues=[Issue("error", "stat_out_of_range", "ekast=120.0")])
    assert pipeline.revalidate(db) == 1
    assert db.table("data_issues").empty
    assert max(s.ekast for s in db.load_match(2394892).player_stats) == 120.0
    reloaded = db.load_match(2394892)
    assert len(reloaded.player_stats) == 90 and len(reloaded.scores) == 14


def test_failsafe_rows_are_tagged_and_replaced_by_hltv(db):
    import json

    from hltv_scraper.models import Result
    from hltv_scraper.sources import cito
    from hltv_scraper.validate import health_check

    with open("tests/fixtures/cito/match.json") as f1, open("tests/fixtures/cito/stats.json") as f2:
        backup = cito.to_match(json.load(f1)["data"], json.load(f2)["data"])
    db.enqueue([Result(2398326, "Iowa Stormboar", 0, "Without a Roof", 2, "CROSSFIRE", "https://www.hltv.org/matches/2398326/x", "bo3")])
    db.save_match(backup, source="cito")
    assert db.match_source(2398326) == "cito"
    q = db.table("scrape_queue").iloc[0]
    assert q.status == "fallback" and q.attempts == 0
    report = {r["check"]: r for r in health_check(db)}
    assert report["fallback_data"]["count"] == 1 and report["outdated_parse"]["ok"]

    db.mark_fallback(2398326, "still blocked")
    assert db.pending() == []  # retried in an hour, without using attempts

    real = replace(parse_match(load("match_tyloo_9z.html"), 2398326), date=backup.date)
    db.save_match(real, source="hltv")
    assert db.match_source(2398326) == "hltv"
    assert db.table("scrape_queue").iloc[0].status == "done"
    assert count(db, "player_stats") == 90  # backup rows fully replaced


def test_scraper_state(db):
    assert db.get_state("x") is None
    db.set_state("x", "1")
    db.set_state("x", "2")
    assert db.get_state("x") == "2"


def test_forfeited_maps_round_trip(db):
    match = replace(parse_match(load("match_tyloo_9z.html"), 2394892), forfeited_maps=1)
    db.save_match(match)
    assert db.load_match(2394892).forfeited_maps == 1


def test_enqueue_counts_every_row(db):
    from hltv_scraper.models import Result

    many = [Result(i, "A", 2, "B", 0, "E", f"https://www.hltv.org/matches/{i}/x", "bo3") for i in range(1, 251)]
    assert db.enqueue(many) == 250
    assert db.enqueue(many[:10]) == 0


def test_queue_shards_split_without_overlap(db):
    from hltv_scraper.models import Result

    db.enqueue([Result(i, "A", 2, "B", 0, "E", f"https://www.hltv.org/matches/{i}/x", "bo3") for i in range(1, 101)])
    shards = [{r.match_id for r in db.pending(shard=(i, 4))} for i in range(4)]
    assert sum(len(s) for s in shards) == 100 and len(set().union(*shards)) == 100
    assert len(db.pending()) == 100
    # what one machine of eight left behind (it died) is spread over the machines of a run of four,
    # not handed to a single one of them
    eighth = {r.match_id for r in db.pending(shard=(1, 8))}
    assert len(eighth) > 5 and len([s for s in shards if s & eighth]) > 1


def test_map_order_and_headshots(db):
    from conftest import FakeFetcher
    from hltv_scraper import pipeline

    seeded(db)
    assert db.frame("SELECT number, mapstatsid FROM match_maps ORDER BY number").values.tolist() == [[1, 231120], [2, 231123]]
    todo = db.headshots_todo(days=100000)
    assert [t[1] for t in todo] == [231120, 231123]

    def page(match_id, map_id, bump=0):
        rows = "".join(f'<tr><td><a href="/stats/players/{p}/x">x</a></td><td class="st-kills traditional-data">'
                       f"{k + bump} ({k // 2})</td></tr>" for p, k in db.map_kills(match_id, map_id).items())
        return f'<table class="stats-table totalstats">{rows}</table>'

    (m1, s1, u1, map1), (m2, s2, u2, map2) = todo
    pages = {pipeline.HLTV + u1: page(m1, map1), pipeline.HLTV + u2: page(m2, map2, bump=1)}  # map 2 disagrees
    stored, failed = pipeline.scrape_headshots(db, lambda: FakeFetcher(pages), days=100000)
    assert (stored, failed) == (1, 1)
    assert count(db, "map_headshots") == 10
    assert db.frame("SELECT attempts FROM mapstats_page_status")["attempts"].tolist() == [1]
    db.save_match(seeded(db))  # a re-save keeps map order and stored headshots
    assert count(db, "match_maps") == 2 and count(db, "map_headshots") == 10


def test_headshots_limit_and_time_budget(db):
    from conftest import FakeFetcher
    from hltv_scraper import pipeline

    seeded(db)
    fetcher = FakeFetcher({})
    ticks = iter([0, 1000])
    assert pipeline.scrape_headshots(db, lambda: fetcher, days=100000, max_seconds=10,
                                     clock=lambda: next(ticks)) == (0, 0)
    assert fetcher.requested == []  # budget used up before the first page
    assert pipeline.scrape_headshots(db, lambda: fetcher, days=100000, limit=1) == (0, 1)
    assert len(fetcher.requested) == 1  # only the newest page


def test_failed_headshot_pages_are_never_dropped(db):
    seeded(db)
    (match_id, sid, url, map_id), _ = db.headshots_todo()  # every stored match, however old
    for _ in range(8):
        db.mark_headshots_failed(sid, "blocked")
    assert sid not in [t[1] for t in db.headshots_todo()]  # waiting (at most a day)
    wait = db.frame("SELECT not_before - now() AS w FROM mapstats_page_status")["w"][0]
    assert wait.total_seconds() <= 86400 + 5
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_page_status SET not_before = now() - interval '1 minute'")
    assert sid in [t[1] for t in db.headshots_todo()]  # back after its wait, even after 8 failures
    cov = db.headshot_coverage()
    assert (cov["matches"], cov["matches_without_maps"], cov["maps"], cov["maps_with_headshots"],
            cov["maps_failing"]) == (1, 0, 2, 0, 1)


def test_headshots_shards_and_order(db):
    seeded(db)
    newest = [t[1] for t in db.headshots_todo()]
    assert sorted(t[1] for t in db.headshots_todo(oldest_first=True)) == sorted(newest)
    parts = [{t[1] for t in db.headshots_todo(shard=(i, 2))} for i in range(2)]
    assert parts[0] | parts[1] == set(newest) and not parts[0] & parts[1]


def test_corrected_match_is_read_again(db):
    from conftest import FakeFetcher
    from hltv_scraper import pipeline

    match = seeded(db)
    (m1, s1, u1, map1), _ = db.headshots_todo()
    rows = "".join(f'<tr><td><a href="/stats/players/{p}/x">x</a></td><td class="st-kills traditional-data">'
                   f"{k + 1} ({k // 2})</td></tr>" for p, k in db.map_kills(m1, map1).items())
    pages = {pipeline.HLTV + u1: f'<table class="stats-table totalstats">{rows}</table>'}
    db.enqueue([Result(m1, "A", 2, "B", 0, "E", f"https://www.hltv.org/matches/{m1}/x", "bo3")])
    with db.con, db.con.cursor() as cur:  # stored days ago
        cur.execute("UPDATE scrape_queue SET status = 'done', updated_at = now() - interval '2 days'")
    assert pipeline.scrape_headshots(db, lambda: FakeFetcher(pages), limit=1) == (0, 1)
    assert [r.match_id for r in db.pending()] == [m1]  # the match page is read again
    assert s1 not in [t[1] for t in db.headshots_todo()]  # map waits ...
    db.save_match(match)
    assert s1 in [t[1] for t in db.headshots_todo()]  # ... until the match is saved again
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE scrape_queue SET status = 'done', updated_at = now()")
    assert not db.requeue_for_correction(m1, "again")  # not twice within 6 hours


def test_schema_replaces_table_copies_of_its_views(db):
    """A database seeded from an export has plain tables where player_awp / player_series are views."""
    with db.con, db.con.cursor() as cur:
        cur.execute("DROP VIEW IF EXISTS player_awp; DROP VIEW IF EXISTS player_series")
        cur.execute("CREATE TABLE player_awp (playerid INT, awp_kills INT); CREATE TABLE player_series (playerid INT)")
        cur.execute("DELETE FROM scraper_state WHERE key = 'schema'")   # rows copied into a new database: not stamped
    db.init_schema()
    kinds = db.frame("SELECT table_name, table_type FROM information_schema.tables WHERE table_schema = current_schema() "
                     "AND table_name IN ('player_awp', 'player_series') ORDER BY table_name")
    assert kinds["table_type"].tolist() == ["VIEW", "VIEW"]
    db.init_schema(force=True)   # and again, without complaint


def test_schema_repairs_a_seeded_database_without_keys(db):
    """Tables imported from a plain export (no keys at all) get their primary keys and unique
    names back, after which saving works; exact duplicate rows are collapsed, conflicting ones reported."""
    seeded(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT 'ALTER TABLE ' || quote_ident(r.relname) || ' DROP CONSTRAINT ' || quote_ident(c.conname)
                       FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid JOIN pg_namespace n ON n.oid = r.relnamespace
                       WHERE n.nspname = current_schema() AND c.contype IN ('p', 'u', 'f') ORDER BY c.contype""")
        for (stmt,) in cur.fetchall():   # foreign keys first, then unique and primary keys: like an export
            cur.execute(stmt)
        cur.execute("INSERT INTO sides (sideid, name) VALUES (0, 'total')")          # an exact duplicate
        cur.execute("INSERT INTO scraper_state (key, value) VALUES ('k', 'a'), ('k', 'b')")   # conflicting rows
        cur.execute("DELETE FROM scraper_state WHERE key = 'schema'")                 # a new database: not stamped

    def keyed():
        return set(db.frame("SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid "
                            "JOIN pg_namespace n ON n.oid = r.relnamespace WHERE n.nspname = current_schema() "
                            "AND c.contype = 'p'")["relname"])
    assert keyed() == set()
    db.init_schema()
    assert {"players", "teams", "match_overview", "player_stats", "match_maps", "sides", "maps"} <= keyed()
    assert db.frame("SELECT count(*) AS n FROM sides")["n"][0] == 3                 # the duplicate collapsed
    assert "scraper_state" not in keyed()                                          # conflicting: reported, left alone
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM scraper_state WHERE value = 'b'")
    db.init_schema()
    assert "scraper_state" in keyed()
    db.save_match(seeded(db))                                                      # upserts work again
    db.set_state("x", "1")
    db.set_state("x", "2")
    assert db.get_state("x") == "2"


def test_requeue_matches_whose_pages_are_missing(db):
    """After a partial restore (stats without archived pages) the matches are read again."""
    match = seeded(db)
    db.save_match(match, html="<html>page</html>", url="https://www.hltv.org/matches/2394892/x")   # archived: not queued
    with db.con, db.con.cursor() as cur:
        cur.execute("INSERT INTO match_overview (matchid, event, date, source) "
                    "VALUES (5, 'E', '2026-06-01', 'hltv'), (6, 'E', '2026-06-02', 'hltv'), (7, 'E', '2026-06-03', 'copy')")
        cur.execute("INSERT INTO scrape_queue (matchid, url, status) VALUES (6, 'u', 'done')")
    assert db.requeue_missing_pages() == 3                      # whatever the rows' source says
    q = db.frame("SELECT matchid, status, url FROM scrape_queue ORDER BY matchid")
    assert q["matchid"].tolist() == [5, 6, 7] and set(q["status"]) == {"pending"}
    assert q["url"][0] == "https://www.hltv.org/matches/5/match"
    assert db.requeue_missing_pages() == 0                      # already pending: nothing more
    assert [r.match_id for r in db.pending()] == [7, 6, 5]


def _deadlocking_connection(failures: int, calls: list):
    """A connection whose first ``failures`` statements are cancelled as the losing side of a deadlock."""

    class Cursor:
        rowcount = 1

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=None):
            calls.append(sql)
            if len(calls) <= failures:
                raise psycopg2.errors.DeadlockDetected("deadlock detected")

    class Con:
        notices = []

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def cursor(self):
            return Cursor()

    return Con()


def test_schema_update_tried_again_after_a_deadlock(monkeypatch):
    """Postgres cancels one side of a deadlock between the schema update and a writer; the update is
    simply run again instead of failing the command."""
    monkeypatch.setattr("hltv_scraper.db.time.sleep", lambda s: None)
    monkeypatch.setattr(Database, "_repair_columns", lambda self, cur, schema: ([], False))   # these need a real database
    monkeypatch.setattr(Database, "_schema_current", lambda self, cur, digest: False)
    monkeypatch.setattr(Database, "_schema_stamp", staticmethod(lambda cur, digest: "stamp"))
    calls = []
    db = object.__new__(Database)
    db.con = _deadlocking_connection(1, calls)
    db.init_schema()
    assert len(calls) == 3                      # the schema (cancelled, then again) and the stamp

    calls.clear()
    db.con = _deadlocking_connection(99, calls)
    with pytest.raises(psycopg2.errors.DeadlockDetected):
        db.init_schema(attempts=3)
    assert len(calls) == 3


def test_seeded_tables_get_their_column_rules_back(db):
    """A table copied from an export without its definition (2026-10-11: the queue on Render) has
    no defaults, so rows queued by a listing got an empty status and no scraper saw them. The
    schema update restores the defaults, NOT NULL rules and missing columns, and fills the empty
    values, so those rows are pending again."""
    with db.con, db.con.cursor() as cur:
        cur.execute("ALTER TABLE scrape_queue ALTER COLUMN status DROP DEFAULT, ALTER COLUMN status DROP NOT NULL, "
                    "ALTER COLUMN attempts DROP DEFAULT, ALTER COLUMN attempts DROP NOT NULL, DROP COLUMN found_at")
        cur.execute("INSERT INTO scrape_queue (matchid, url) VALUES (7, 'u'), (8, 'v')")
        cur.execute("UPDATE scrape_queue SET status = 'done' WHERE matchid = 8")
    assert db.pending() == []                                      # status NULL: invisible
    assert db.init_schema() == []                                  # the schema file has not changed: nothing runs
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM scraper_state WHERE key = 'schema'")   # like rows copied into a new database
    changes = db.init_schema()
    cols = db.frame("SELECT column_name, column_default, is_nullable FROM information_schema.columns "
                    "WHERE table_schema = current_schema() AND table_name = 'scrape_queue' "
                    "AND column_name IN ('status', 'attempts', 'found_at')").set_index("column_name")
    assert set(cols["is_nullable"]) == {"NO"} and "pending" in cols.loc["status", "column_default"]
    assert cols.loc["attempts", "column_default"] == "0" and "now()" in cols.loc["found_at", "column_default"]
    q = db.frame("SELECT matchid, status, attempts, found_at FROM scrape_queue ORDER BY matchid")
    assert q["status"].tolist() == ["pending", "done"] and q["attempts"].tolist() == [0, 0] and q["found_at"].notna().all()
    assert [r.match_id for r in db.pending()] == [7]
    assert db.init_schema() == []                                  # stamped: nothing runs again
    with db.con, db.con.cursor() as cur:
        cur.execute("ALTER TABLE scrape_queue DROP COLUMN found_at")
    assert db.init_schema(force=True) == ["scrape_queue.found_at: column added",
                                          "scrape_queue.found_at: NOT NULL restored"]   # `hltv-scraper schema`
    assert db.init_schema(force=True) == []                        # nothing left to repair


def test_connecting_waits_out_a_short_database_outage(monkeypatch):
    """A hosted database restarts now and then (Render, 2026-10-11 18:50 UTC: every connection
    refused for about a minute); a command waits and tries again instead of failing at once."""
    attempts = []
    waited = []

    def connect(**config):
        attempts.append(config)
        if len(attempts) < 3:
            raise psycopg2.OperationalError("SSL connection has been closed unexpectedly")
        return "connection"

    monkeypatch.setattr("hltv_scraper.db.psycopg2.connect", connect)
    monkeypatch.setattr("hltv_scraper.db.time.sleep", waited.append)
    db = Database({"dsn": "x"}, waits=(1, 2, 4))
    assert db.con == "connection" and len(attempts) == 3 and waited == [1, 2]

    attempts.clear()
    with pytest.raises(psycopg2.OperationalError):               # still down after the last wait: the error shows
        Database({"dsn": "x"}, waits=(1,))
    assert len(attempts) == 2


def test_save_rankings_with_a_team_listed_twice(db):
    """The backup API listed a team twice on 2026-11-12; the insert must not fail on it."""
    teams = [
        RankedTeam(rank=1, team_id=9565, name="Vitality", points=900),
        RankedTeam(rank=2, team_id=4608, name="Natus Vincere", points=800),
        RankedTeam(rank=7, team_id=9565, name="Team Vitality", points=500),
        RankedTeam(rank=9, team_id=None, name="natus vincere", points=400),
    ]
    db.save_rankings(teams, on=date(2026, 11, 12))
    with db.con.cursor() as cur:
        cur.execute("SELECT teamid, rank, points FROM team_rankings WHERE date = %s ORDER BY rank", (date(2026, 11, 12),))
        assert cur.fetchall() == [(9565, 1, 900), (4608, 2, 800)]
        cur.execute("SELECT name FROM teams WHERE teamid = 9565")
        assert cur.fetchone()[0] == "Vitality"
