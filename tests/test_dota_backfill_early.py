"""dota.backfill early-game refetch: finished series of the last year whose games were stored before
the early-game columns (and have no archived page) get their DLTV page fetched again, and only
games.radiant_gold_lead_10 / radiant_kills_10 / dire_kills_10 are filled. Throwaway schemas,
fixture pages served by a fake fetcher."""

import json
from dataclasses import replace
from datetime import timedelta

from conftest import FakeFetcher, load
from dota import backfill, dltv, health
from test_dota_backfill import NOW, S1, S1_URL, S2, S2_URL, Clock, q
from test_dota_store import dsn, make_series, store  # noqa: F401  (fixtures)

EARLY = ("radiant_gold_lead_10", "radiant_kills_10", "dire_kills_10")
# map_id -> early numbers on the fixture pages (tests/test_dota_early.py, EXPECTED)
S1_EARLY = {1082660537: (974, 11, 9), 1082660538: (None, None, None), 1082660539: (-3894, 5, 9)}
S2_EARLY = {1082660529: (424, 9, 5), 1082660530: (483, 5, 5), 1082660533: (1043, 8, 4)}


def blank(series):
    """As stored before the early-game columns existed."""
    return replace(series, games=tuple(replace(g, radiant_gold_lead_10=None, radiant_kills_10=None,
                                               dire_kills_10=None) for g in series.games))


def stored_page(store, name, html=False, null=True):
    text = load(f"dota/{name}")
    series = dltv.parse_series(text)
    store.save_series(blank(series) if null else series, html=text if html else None)
    return series


def old_series(store, sid, days_ago=10, status="finished", games=2, null=True):
    s = make_series(sid, status=status, games=games)
    when = NOW - timedelta(days=days_ago)
    s = replace(s, started_at=when, ended_at=when + timedelta(hours=2) if status == "finished" else None,
                games=tuple(replace(g, started_at=when) for g in s.games))
    store.save_series(blank(s) if null else s)
    return s


def early_of(store, series_id):
    return {r[0]: tuple(r[1:]) for r in q(store, "SELECT map_id, radiant_gold_lead_10, radiant_kills_10, "
                                                 "dire_kills_10 FROM {s}.games WHERE series_id = %s", (series_id,))}


def refetch_rows(store):
    return {r[0]: r[1:] for r in q(store, "SELECT series_id, attempts, done_at IS NOT NULL, result, "
                                          "last_error IS NOT NULL FROM {s}.early_refetch")}


def run(store, pages, **kw):
    fetchers = []

    def factory():
        f = FakeFetcher(pages)
        fetchers.append(f)
        return f

    kw.setdefault("now", NOW)
    kw.setdefault("max_players", 0)  # no history walk: the queue is empty, straight to the refetch
    summary = backfill.backfill_players(store, factory, sleep=lambda s: None, **kw)
    return summary, [u for f in fetchers for u in f.requested]


def snapshot(store):
    """Every row of every table of the schema, as JSON text, without the three early-game columns
    of games and without the refetch's own table and the run records in scraper_state."""
    tables = [r[0] for r in q(store, "SELECT table_name FROM information_schema.tables "
                                     "WHERE table_schema = %s AND table_type = 'BASE TABLE'", (store.schema,))]
    out = {}
    for t in tables:
        if t == "early_refetch":
            continue
        drop = " - 'radiant_gold_lead_10' - 'radiant_kills_10' - 'dire_kills_10'" if t == "games" else ""
        where = " WHERE x.key NOT LIKE 'backfill%%'" if t == "scraper_state" else ""
        out[t] = sorted(r[0] for r in q(store, f"SELECT (to_jsonb(x){drop})::text FROM {{s}}.{t} x{where}"))
    return out


def test_enqueue_selects_exactly_the_right_series(store):
    stored_page(store, "match_finished.html")                        # S1: candidate
    stored_page(store, "match_finished2.html", null=False)           # S2: has its numbers
    old_series(store, 7, days_ago=400)                               # older than a year
    old_series(store, 8, status="live")                              # not finished
    old_series(store, 9)                                             # candidate
    s10 = old_series(store, 10, null=False)                          # one game partly filled: no
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL, dire_kills_10 = NULL "
                             "WHERE map_id = %s"), (s10.games[0].map_id,))
    early = backfill.EarlyStats()
    backfill.enqueue_early(store, 365, NOW, (0, 1), early)
    assert set(refetch_rows(store)) == {S1, 9} and early.queued == 2 and early.refilled == 0
    backfill.enqueue_early(store, 365, NOW, (0, 1), early)  # idempotent
    assert early.queued == 2 and len(refetch_rows(store)) == 2
    # a shorter window leaves out the ten-day-old series
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("DELETE FROM {s}.early_refetch"))
    backfill.enqueue_early(store, 5, NOW, (0, 1), backfill.EarlyStats())
    assert set(refetch_rows(store)) == {S1}


def test_archived_pages_are_used_before_any_request(store):
    stored_page(store, "match_finished2.html", html=True)  # S2: archived page in raw_pages
    stored_page(store, "match_finished.html")              # S1: no archived page
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [S1_URL]  # S2 came from raw_pages
    assert early_of(store, S2) == S2_EARLY and early_of(store, S1) == S1_EARLY
    e = summary["early"]
    assert (e["refilled"], e["queued"], e["fetched"], e["filled"], e["done"]) == (3, 1, 1, 2, 1)
    assert refetch_rows(store) == {S1: (0, True, "filled 2", False)}
    assert summary["ok"]


def test_only_the_three_columns_change(store):
    stored_page(store, "match_finished.html")
    stored_page(store, "match_finished2.html", null=False)
    old_series(store, 9, null=False)
    with store.con, store.con.cursor() as cur:  # a game filled by hand is never overwritten
        cur.execute(store._q("UPDATE {s}.games SET radiant_kills_10 = 99 WHERE map_id = 1082660537"))
    before = snapshot(store)
    early_before = {**early_of(store, S2), **early_of(store, 9)}
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [S1_URL]
    assert snapshot(store) == before  # series, players, lineups, game players, draft, odds, ...
    assert {**early_of(store, S2), **early_of(store, 9)} == early_before
    assert early_of(store, S1) == {1082660537: (None, 99, None), 1082660538: (None, None, None),
                                   1082660539: (-3894, 5, 9)}
    assert refetch_rows(store)[S1] == (0, True, "filled 1", False)
    assert summary["early"]["filled"] == 1


def test_resumes_after_a_time_stop(store):
    stored_page(store, "match_finished.html")   # started 2026-12-01: fetched first
    stored_page(store, "match_finished2.html")  # 2026-11-30
    pages = {S1_URL: load("dota/match_finished.html"), S2_URL: load("dota/match_finished2.html")}
    clock = Clock()

    class Ticking(FakeFetcher):
        def get(self, url, wait_for=None):
            clock.t += 130  # one page takes 130 s of a 3-minute budget
            return super().get(url, wait_for)

    fetchers = []

    def factory():
        fetchers.append(Ticking(pages))
        return fetchers[-1]

    summary = backfill.backfill_players(store, factory, now=NOW, max_minutes=3, max_players=0,
                                        sleep=lambda s: None, clock=clock)
    assert [u for f in fetchers for u in f.requested] == [S1_URL]
    assert summary["stopped"] == "time" and summary["early"]["stopped"] == "time" and summary["ok"]
    assert refetch_rows(store) == {S1: (0, True, "filled 2", False), S2: (0, False, None, False)}
    summary, requested = run(store, pages)
    assert requested == [S2_URL] and summary["early"]["queued"] == 0
    assert early_of(store, S2) == S2_EARLY and refetch_rows(store)[S2] == (0, True, "filled 3", False)
    summary, requested = run(store, pages)
    assert requested == [] and summary["early"]["done"] == 0


def test_shards_are_exclusive(store):
    ids = list(range(500, 540))
    for sid in ids:
        old_series(store, sid, games=1)
    for i in (0, 1):
        backfill.enqueue_early(store, 365, NOW, (i, 2), backfill.EarlyStats())
        if i == 0:  # shard 0 queued only its own share
            assert {r for r in refetch_rows(store)} == {s for s in ids if backfill.shard_of(s, 2) == 0}
    zero = {r[0] for r in backfill.pending_early(store, (0, 2))}
    one = {r[0] for r in backfill.pending_early(store, (1, 2))}
    assert zero and one and not zero & one and zero | one == set(ids)
    # each shard requests only its own pages
    _, requested = run(store, {}, shard=(1, 2))
    assert {dltv.series_id_from_url(u) for u in requested} == one


def test_attempts_cap_and_given_up(store):
    stored_page(store, "match_finished.html")
    for attempt in (1, 2, 3, 4):
        summary, requested = run(store, {})  # the page always fails
        assert requested == [S1_URL] * 3  # with its retries, once per run
        assert refetch_rows(store)[S1] == (attempt, False, None, True)
        assert summary["early"]["failed"] == 1
        assert summary["early"]["given_up"] == (1 if attempt == 4 else 0)
    summary, requested = run(store, {})
    assert requested == [] and summary["ok"]
    assert backfill.status(store, now=NOW)["early"]["given_up"] == 1
    # never touched by a failure: the games stay as they were
    assert early_of(store, S1) == dict.fromkeys(S1_EARLY, (None, None, None))


def test_series_filled_meanwhile_is_not_fetched(store):
    stored_page(store, "match_finished.html")
    old_series(store, 9)
    backfill.enqueue_early(store, 365, NOW, (0, 1), backfill.EarlyStats())
    with store.con, store.con.cursor() as cur:  # the scan (or early-refill) filled 9 meanwhile
        cur.execute(store._q("UPDATE {s}.games SET radiant_kills_10 = 1 WHERE series_id = 9"))
    session = backfill.Session(lambda: FakeFetcher({S1_URL: load("dota/match_finished.html")}),
                               backfill.Budget(3600))
    early = backfill.EarlyStats()
    assert backfill.refetch_early(store, session, backfill.Budget(3600), early) is None
    session.close()
    assert refetch_rows(store)[9] == (0, True, "already filled", False)
    assert (early.already, early.fetched, early.done) == (1, 1, 2)


def test_no_data_and_no_matching_games(store):
    stored_page(store, "match_finished.html", null=False)  # only 1082660538 is NULL: no chart data
    s = old_series(store, 9)  # its map ids are not on the page it is served
    pages = {S1_URL: load("dota/match_finished.html"), s.url: load("dota/match_finished2.html")}
    summary, requested = run(store, pages)
    assert set(requested) == {S1_URL, s.url}
    rows = refetch_rows(store)
    assert rows[S1] == (0, True, "no data", False) and rows[9] == (0, True, "no matching games", False)
    e = summary["early"]
    assert (e["no_data"], e["no_matching"], e["filled"], e["done"]) == (1, 1, 0, 2)
    assert early_of(store, 9) == {g.map_id: (None, None, None) for g in s.games}


def test_unfinished_page_is_a_failed_attempt(store):
    stored_page(store, "match_finished.html")
    summary, requested = run(store, {S1_URL: load("dota/match_upcoming.html")})
    assert requested == [S1_URL]
    (attempts, done, result, err), = [refetch_rows(store)[S1]]
    assert (attempts, done, result, err) == (1, False, None, True)
    (msg,), = q(store, "SELECT last_error FROM {s}.early_refetch")
    assert "not finished" in msg


def test_waits_for_the_main_queue(store):
    """Only once this shard's queue drain went through all of it; and --max-early 0 turns it off."""
    stored_page(store, "match_finished.html")
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("INSERT INTO {s}.backfill_queue (series_id, url) VALUES (400001, 'https://dltv.org/matches/400001/x')"))
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")}, max_series=0)
    assert requested == [] and summary["stopped"] == "series cap" and refetch_rows(store) == {}
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")}, max_early=0)
    assert S1_URL not in requested and refetch_rows(store) == {}
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested[-1] == S1_URL and refetch_rows(store)[S1][2]  # done after the queue's page
    assert requested.index(S1_URL) > requested.index("https://dltv.org/matches/400001/x")


def test_health_skips_series_the_refetch_is_done_with(store):
    stored_page(store, "match_finished.html", null=False)  # 1082660538: DLTV has no 10-minute data
    old_series(store, 9)
    assert health._early_game_missing(store, NOW) == 3
    run(store, {S1_URL: load("dota/match_finished.html")})  # 9 fails, S1 done "no data"
    assert health._early_game_missing(store, NOW) == 2       # 9 is not done yet: still counted
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.early_refetch SET attempts = 4 WHERE series_id = 9"))
    assert health._early_game_missing(store, NOW) == 2       # given up is not done


def test_status_and_run_summary(store, dsn, monkeypatch, capsys):
    from contextlib import nullcontext

    from dota import collector

    stored_page(store, "match_finished.html")
    stored_page(store, "match_finished2.html", null=False)
    s9 = old_series(store, 9)
    old_series(store, 10)
    pages = {S1_URL: load("dota/match_finished.html"), s9.url: load("dota/match_finished2.html")}
    summary, _ = run(store, pages, run_tag="t")
    e = summary["early"]
    assert (e["queued"], e["fetched"], e["done"], e["filled"], e["no_matching"], e["failed"]) == (3, 2, 2, 2, 1, 1)
    saved = json.loads(store.get_state(backfill.RUN_KEY.format(0)))
    assert saved["early"] == e and saved["tag"] == "t"
    line = backfill.summary_line(summary)
    assert "early game: 3 series queued" in line and "2 games filled" in line and "1 failed" in line
    st = backfill.status(store, now=NOW)
    assert st["early"] == {"queued": 3, "pending": 1, "done": 2, "filled_games": 2, "no_data": 0,
                           "no_matching": 1, "already": 0, "given_up": 0}
    monkeypatch.setattr(collector, "_store", lambda args: nullcontext(store))
    assert collector.main(["backfill-status"]) == 0
    out = capsys.readouterr().out
    assert "early-game refetch: 3 series (1 pending, 2 done, 0 given up after 4 attempts); 2 games filled" in out


def test_series_the_drain_just_stored_is_not_fetched_again(store):
    """The drain parses the page with the charts: a game still without numbers (1082660538) has
    none on DLTV, so the early refetch does not ask for the same page a second time."""
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("INSERT INTO {s}.backfill_queue (series_id, url, started_at) VALUES (%s, %s, %s)"),
                    (S1, S1_URL, NOW))
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [S1_URL]
    assert refetch_rows(store) == {S1: (0, True, "no data", False)}
    assert early_of(store, S1) == S1_EARLY
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [] and refetch_rows(store)[S1] == (0, True, "no data", False)


def test_archived_page_without_data_is_never_fetched_after_pruning(store):
    stored_page(store, "match_finished.html", html=True, null=False)  # the scan's page, parsed with charts
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [] and refetch_rows(store) == {S1: (0, True, "no data", False)}
    assert summary["early"]["no_data"] == 1
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("DELETE FROM {s}.raw_pages"))
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [] and refetch_rows(store)[S1] == (0, True, "no data", False)


def test_archived_page_older_than_the_series_row_is_not_trusted(store):
    """An archived page from before the stored row (a live page, the row since stored by the drain
    without a page) says nothing: the series is not marked done; once pruned it is refetched."""
    stored_page(store, "match_finished.html", html=True, null=False)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.raw_pages SET fetched_at = fetched_at - interval '1 day'"))
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [] and refetch_rows(store) == {}
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("DELETE FROM {s}.raw_pages"))
    summary, requested = run(store, {S1_URL: load("dota/match_finished.html")})
    assert requested == [S1_URL] and refetch_rows(store)[S1][1:3] == (True, "no data")


def test_early_cap_counts_each_request_once(store):
    """A page that is not finished is one request, not two: --max-early 2 still reaches S2."""
    stored_page(store, "match_finished.html")
    stored_page(store, "match_finished2.html")
    pages = {S1_URL: load("dota/match_upcoming.html"), S2_URL: load("dota/match_finished2.html")}
    summary, requested = run(store, pages, max_early=2)
    assert sorted(requested) == sorted([S1_URL, S2_URL])
    assert summary["early"]["fetched"] == 2 and summary["early"]["failed"] == 1
    # S1 still pending (upcoming page) and S2 pending again with blank games: the cap stops after one
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.early_refetch SET done_at = NULL, result = NULL WHERE series_id = %s"), (S2,))
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL, radiant_kills_10 = NULL, "
                             "dire_kills_10 = NULL WHERE series_id = %s"), (S2,))
    summary, requested = run(store, pages, max_early=1)
    assert len(requested) == 1 and summary["early"]["stopped"] == "early cap"


def test_health_ignores_games_with_part_of_the_numbers(store):
    """A gap in DLTV's gold chart (kills set, gold NULL) is never queued, so it is not counted."""
    old_series(store, 9, games=1, null=False)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL WHERE series_id = 9"))
    run(store, {})
    assert refetch_rows(store) == {} and health._early_game_missing(store, NOW) == 0
