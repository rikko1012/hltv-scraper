"""dota.backfill: the one-year player backfill. The history-page parser against real (trimmed) DLTV
pages, then walking, queueing, draining, sharding and status against throwaway schemas, with
fixture pages served by a fake fetcher."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from conftest import FakeFetcher, load
from dota import backfill, collector, dltv, health
from dota.hltv_bridge import BlockedError
from test_dota_parsers import GATE
from test_dota_store import dsn, store  # noqa: F401  (fixtures)

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)
S1, S2 = 429156, 429135
S1_URL = "https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4"
S2_URL = "https://dltv.org/matches/429135/zero-tenacity-vs-potn9ki-esports-pro-circuit-season-4"


# ----------------------------------------------------------------- parser (real pages)


def test_player_matches_url():
    assert dltv.player_matches_url("yatoro") == "https://dltv.org/players/yatoro/matches"
    assert dltv.player_matches_url("yatoro", 1) == "https://dltv.org/players/yatoro/matches"
    assert dltv.player_matches_url("/yatoro/", 3) == "https://dltv.org/players/yatoro/matches?page=3"
    for bad in ("", "a/b", "x?page=2", "../teams"):
        with pytest.raises(ValueError):
            dltv.player_matches_url(bad)


def test_parse_player_matches_first_page():
    page = dltv.parse_player_matches(load("dota/player_matches.html"))
    assert (page.slug, page.page, page.next_page, page.last_page, page.has_next) == ("yatoro", 1, 2, 24, True)
    assert [r.series_id for r in page.rows] == [429170, 429058, 429056, 428900, 428893, 428891]
    first = page.rows[0]
    assert first.url == "https://dltv.org/matches/429170/team-spirit-vs-inner-circle-dreamleague-season-30"
    assert first.started_at == datetime(2026, 12, 2, 14, 46, 39, tzinfo=UTC)  # series START, UTC
    assert (first.team1, first.team2, first.event) == ("Team Spirit", "Inner Circle", "DreamLeague Season 30")
    assert page.rows[5].team2 == "PARIVISION" and page.rows[5].event == "1win Essence 3"
    times = [r.started_at for r in page.rows]
    assert times == sorted(times, reverse=True)  # newest first
    # the sidebars' upcoming match (429178) and birth date (2003-03-12) are not history rows
    assert 429178 not in {r.series_id for r in page.rows}
    assert min(times).year == 2026


def test_parse_player_matches_last_page():
    page = dltv.parse_player_matches(load("dota/player_matches_last.html"))
    assert (page.slug, page.page, page.next_page, page.last_page, page.has_next) == ("yatoro", 24, None, 24, False)
    assert [r.series_id for r in page.rows] == [368854, 368879, 368867]
    assert page.rows[0].started_at == datetime(2020, 3, 13, 14, 5, tzinfo=UTC)


def test_parse_player_matches_keeps_future_rows_for_the_caller():
    html = load("dota/player_matches.html").replace("2026-12-02 14:46:39", "2026-12-09 14:00:00")
    page = dltv.parse_player_matches(html)
    assert page.rows[0].started_at == datetime(2026, 12, 9, 14, tzinfo=UTC)


@pytest.mark.parametrize("name", ["results", "team", "match_finished", "event"])
def test_parse_player_matches_rejects_other_pages(name):
    with pytest.raises(dltv.ParseError):
        dltv.parse_player_matches(load(f"dota/{name}.html"))


def test_parse_player_matches_rejects_the_gate():
    with pytest.raises(dltv.ParseError):
        dltv.parse_player_matches(GATE)


def test_next_page_must_be_the_same_player_and_move_forward():
    html = load("dota/player_matches.html")
    other = html.replace('href="https://dltv.org/players/yatoro/matches?page=2" rel="next"',
                         'href="https://dltv.org/players/collapse/matches?page=2" rel="next"')
    assert dltv.parse_player_matches(other).next_page is None
    back = html.replace('href="https://dltv.org/players/yatoro/matches?page=2" rel="next"',
                        'href="https://dltv.org/players/yatoro/matches?page=1" rel="next"')
    assert dltv.parse_player_matches(back).next_page is None


# ----------------------------------------------------------------- small helpers


def test_parse_shard_and_stable_hash():
    assert backfill.parse_shard("0/2") == (0, 2) and backfill.parse_shard("1/2") == (1, 2)
    for bad in ("2/2", "-1/2", "0/0", "x", "1"):
        with pytest.raises(ValueError):
            backfill.parse_shard(bad)
    assert backfill.shard_of(429156, 2) == backfill.shard_of(429156, 2)
    assert backfill.shard_of(429156, 1) == 0
    counts = [0, 0]
    for sid in range(429000, 429400):
        counts[backfill.shard_of(sid, 2)] += 1
    assert min(counts) > 150  # roughly even
    with pytest.raises(SystemExit):
        collector.build_parser().parse_args(["backfill-players", "--shard", "2/2"])
    assert collector.build_parser().parse_args(["backfill-players", "--shard", "1/2"]).shard == (1, 2)


def test_norm_name_is_the_graders():
    assert backfill.norm_name("  Yatoro ") == "yatoro"
    assert backfill.norm_name("ＺＩＡＮ") == "zian"  # NFKC: full-width letters
    assert backfill.norm_name("Straße") == "strasse"  # casefold, not lower()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


class BlockingFactory:
    """Fetchers that raise BlockedError for the first ``blocks`` requests, then serve ``html``."""

    def __init__(self, blocks, html="<html>ok</html>"):
        self.blocks, self.html, self.opened, self.closed = blocks, html, 0, 0

    def __call__(self):
        factory = self

        class F:
            def __enter__(self):
                factory.opened += 1
                return self

            def __exit__(self, *exc):
                factory.closed += 1

            def get(self, url, wait_for=None):
                if factory.blocks > 0:
                    factory.blocks -= 1
                    raise BlockedError("gate")
                return factory.html
        return F()


def test_session_cools_down_with_a_fresh_browser_doubling_the_wait():
    clock, waits = Clock(), []

    def sleep(s):
        waits.append(s)
        clock.t += s

    factory = BlockingFactory(blocks=3)
    session = backfill.Session(factory, backfill.Budget(3600, clock), sleep)
    assert session.get("u") == "<html>ok</html>"
    assert waits == [90, 180, 360] and factory.opened == 4 and factory.closed == 3
    assert session.cooldown == backfill.COOLDOWN  # reset after a page got through
    factory.blocks = 3
    assert session.get("u") and waits[3:] == [90, 180, 360]  # the run of blocks starts over
    session.close()
    assert factory.closed == factory.opened


def test_session_gives_up_after_a_few_bot_checks_in_a_row():
    """2026-12-15..18: DLTV blocked every player history page and each shard waited out
    cool-downs on its first page for its whole 300-minute budget. Four in a row end the run."""
    clock, waits = Clock(), []

    def sleep(s):
        waits.append(s)
        clock.t += s

    factory = BlockingFactory(blocks=100)
    session = backfill.Session(factory, backfill.Budget(300 * 60, clock), sleep)
    with pytest.raises(BlockedError, match="4 bot checks in a row"):
        session.get("u")
    assert waits == [90, 180, 360] and clock.t < 15 * 60  # minutes, not the whole budget
    assert session.blocks == session.blocks_in_a_row == 4


def test_session_gives_up_when_the_budget_cannot_cover_the_cool_down():
    clock = Clock()
    factory = BlockingFactory(blocks=10)
    session = backfill.Session(factory, backfill.Budget(200, clock), lambda s: setattr(clock, "t", clock.t + s))
    with pytest.raises(BlockedError, match="no time left"):
        session.get("u")
    assert factory.closed == factory.opened == 2  # one cool-down of 90 s fitted, the next did not


# ----------------------------------------------------------------- database


def row_html(sid, when):
    url = {S1: S1_URL, S2: S2_URL}.get(sid, f"https://dltv.org/matches/{sid}/a-vs-b-some-event")
    return f"""<div class="table__body-row">
<a class="table__body-row__cell width-5" href="{url}"><div class="cell__num" data-datetime-source="{when}">x</div></a>
<a class="table__body-row__cell width-50" href="{url}"><div class="match"><div class="team"><div class="cell__name">A</div></div>
<div class="score"><span>2</span> - <span>1</span></div><div class="team"><div class="cell__name">B</div></div></div></a>
<a class="table__body-row__cell width-30" href="{url}"><div class="cell__two-lines">Some Event</div></a>
</div>"""


def history_page(slug, page, rows, last):
    """A player history page in DLTV's markup (as in tests/fixtures/dota/player_matches.html)."""
    base = f"https://dltv.org/players/{slug}/matches"
    nxt = f'<li class="page-item"><a class="page-link" href="{base}?page={page + 1}" rel="next">&gt;</a></li>' \
        if page < last else ""
    links = "".join(f'<li class="page-item"><a class="page-link" href="{base}?page={n}">{n}</a></li>'
                    for n in range(1, last + 1) if n != page)
    return f"""<html><head><title>{slug} | DLTV</title><link rel="canonical" href="{base}"></head><body>
<span data-datetime-source="2003-03-12 00:00:00">born</span>
<div class="table head__to-head"><div class="table__head"></div><div class="table__body">
{"".join(row_html(sid, when) for sid, when in rows)}
</div></div>
<ul class="pagination"><li aria-current="page" class="page-item page-item__active"><span class="page-link">{page}</span></li>
{links}{nxt}</ul></body></html>"""


def url(slug, page=1):
    return dltv.player_matches_url(slug, page)


def seed(store):
    """One stored finished series (429156, 2026-12-01): its ten players are active."""
    store.save_series(dltv.parse_series(load("dota/match_finished.html")))
    with store.con, store.con.cursor() as cur:
        cur.execute(f"SELECT player_id, slug FROM {store.schema}.players ORDER BY player_id")
        return cur.fetchall()


def q(store, sql, params=None):
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q(sql), params)
        return cur.fetchall()


def site(slug, extra=None):
    pages = {
        url(slug): history_page(slug, 1, [(429999, "2026-12-02 23:00:00"),   # upcoming: skipped
                                          (S1, "2026-12-01 15:07:50"),        # already stored
                                          (S2, "2026-11-30 18:42:47")], 2),
        url(slug, 2): history_page(slug, 2, [(400001, "2026-01-10 12:00:00"),  # a page that fails
                                             (380000, "2025-11-01 12:00:00")], 3),  # before the cutoff
        url(slug, 3): "never fetched",
        S2_URL: load("dota/match_finished2.html"),
    }
    pages.update(extra or {})
    return pages


def run(store, pages, **kw):
    fetchers = []

    def factory():
        f = FakeFetcher(pages)
        fetchers.append(f)
        return f

    kw.setdefault("now", NOW)
    kw.setdefault("max_players", 1)
    summary = backfill.backfill_players(store, factory, sleep=lambda s: None, **kw)
    return summary, [u for f in fetchers for u in f.requested]


def test_walk_queue_and_drain(store):
    (pid, slug), *_ = seed(store)
    summary, requested = run(store, site(slug))
    assert summary["ok"] and summary["walked"] == 1 and summary["completed"] == 1
    assert summary["pages"] == 2 and url(slug, 3) not in requested  # stopped at the cutoff row
    assert summary["queued"] == 3  # 429156, 429135, 400001 - not the upcoming or the too old one
    assert summary["skipped"] == 1 and summary["scraped"] == 1 and summary["failed"] == 1
    assert summary["oldest_seen"] == datetime(2026, 1, 10, 12, tzinfo=UTC)
    queue = {r[0]: r[1:] for r in q(store, "SELECT series_id, found_via, attempts, done_at IS NOT NULL "
                                           "FROM {s}.backfill_queue")}
    assert queue == {S1: (pid, 0, True), S2: (pid, 0, True), 400001: (pid, 1, False)}
    (state,) = q(store, "SELECT slug, cutoff, next_page, pages, complete, series_found, last_error "
                        "FROM {s}.player_backfill WHERE player_id = %s", (pid,))
    assert state == (slug, (NOW - timedelta(days=365)).date(), 2, 2, True, 3, None)
    # stored through the update path: series, games, player lines, scrape bookkeeping
    assert q(store, "SELECT status FROM {s}.series WHERE series_id = %s", (S2,)) == [("finished",)]
    assert q(store, "SELECT count(*) FROM {s}.game_players WHERE series_id = %s", (S2,))[0][0] == 30
    assert q(store, "SELECT attempts FROM {s}.scrape_status WHERE series_id = 400001") == [(1,)]
    assert q(store, "SELECT count(*) FROM {s}.raw_pages") == [(0,)]  # no page archive
    st = backfill.status(store, now=NOW)
    assert (st["active"], st["tracked"], st["active_complete"]) == (20, 1, 1)  # 429135 added ten
    assert (st["queued"], st["pending"], st["done"], st["given_up"]) == (3, 1, 2, 0)
    assert st["oldest_series"] == datetime(2026, 11, 30, 18, 42, 47, tzinfo=UTC)
    assert "1 pending, 2 done, 0 given up" in backfill.status_text(st)
    assert json.loads(store.get_state(backfill.SUMMARY_KEY))["scraped"] == 1

    # again: the player is complete and fresh (no history request, and the newly active players
    # of 429135 are not walked: --max-players 0); the failing series is retried until it is given
    # up after BACKFILL_MAX_ATTEMPTS
    summary, requested = run(store, site(slug), max_players=None, max_series=0)
    assert url(slug) not in requested and summary["walked"] == 19  # all others: page 1 is missing
    for attempt in (2, 3, 4):
        summary, requested = run(store, site(slug), max_players=0)
        assert requested == ["https://dltv.org/matches/400001/a-vs-b-some-event"] * 3  # with its retries
        assert q(store, "SELECT attempts FROM {s}.backfill_queue WHERE series_id = 400001") == [(attempt,)]
    summary, requested = run(store, site(slug), max_players=0)
    assert requested == [] and summary["ok"]
    st = backfill.status(store, now=NOW)
    assert (st["pending"], st["given_up"]) == (0, 1)


def test_resumes_from_the_page_checkpoint(store):
    (pid, slug), *_ = seed(store)
    clock = Clock()
    pages = site(slug)

    class Ticking(FakeFetcher):
        def get(self, url, wait_for=None):
            clock.t += 130  # every request takes 130 s of a 3-minute budget
            return super().get(url, wait_for)

    summary = backfill.backfill_players(store, lambda: Ticking(pages), now=NOW, max_minutes=3,
                                        max_players=1, sleep=lambda s: None, clock=clock)
    assert summary["pages"] == 1 and summary["stopped"] == "time" and summary["ok"]
    assert q(store, "SELECT next_page, complete FROM {s}.player_backfill") == [(2, False)]
    assert {r[0] for r in q(store, "SELECT series_id FROM {s}.backfill_queue")} == {S1, S2}  # queued before the cursor
    summary, requested = run(store, pages)
    assert requested[0] == url(slug, 2)  # goes on at page 2
    assert q(store, "SELECT next_page, pages, complete FROM {s}.player_backfill") == [(2, 2, True)]


def test_completed_player_is_topped_up_after_refresh_days(store):
    (pid, slug), *_ = seed(store)
    run(store, site(slug))
    later = NOW + timedelta(days=8)
    newer = history_page(slug, 1, [(429500, "2026-12-09 12:00:00"),
                                   (S1, "2026-12-01 15:07:50"),     # known and older than 2 days: stop
                                   (429400, "2026-11-30 10:00:00")], 2)
    summary, requested = run(store, site(slug, {url(slug): newer}), now=later)
    assert url(slug) in requested and url(slug, 2) not in requested
    assert summary["queued"] == 1 and summary["completed"] == 1
    ids = {r[0] for r in q(store, "SELECT series_id FROM {s}.backfill_queue")}
    assert 429500 in ids and 429400 not in ids
    (complete, next_page, updated), = q(store, "SELECT complete, next_page, updated_at FROM {s}.player_backfill")
    assert complete and next_page == 2


def test_longer_days_reopen_a_completed_player(store):
    (pid, slug), *_ = seed(store)
    run(store, site(slug))
    pages = site(slug, {url(slug, 3): history_page(slug, 3, [(370000, "2025-06-01 10:00:00")], 3)})
    summary, requested = run(store, pages, days=730)
    assert requested[0] == url(slug, 2)
    assert 380000 in {r[0] for r in q(store, "SELECT series_id FROM {s}.backfill_queue")}
    assert q(store, "SELECT complete, cutoff FROM {s}.player_backfill") == [
        (True, (NOW - timedelta(days=730)).date())]


def test_player_page_errors_are_kept_and_do_not_stop_the_run(store):
    players = seed(store)
    (pid, slug), (pid2, slug2) = players[0], players[1]
    pages = site(slug2)
    pages[url(slug)] = load("dota/team.html")  # not a history page
    summary, _ = run(store, pages, max_players=2)
    assert summary["player_errors"] == 1 and summary["completed"] == 1 and summary["ok"]
    (err,), = q(store, "SELECT last_error FROM {s}.player_backfill WHERE player_id = %s", (pid,))
    assert "ParseError" in err and "page 1" in err
    assert backfill.status(store, now=NOW)["player_errors"] == 1


def test_shards_split_players_and_queue(store):
    players = seed(store)
    with store.con, store.con.cursor() as cur:
        for sid in range(500000, 500040):
            cur.execute(store._q("INSERT INTO {s}.backfill_queue (series_id, url) VALUES (%s, %s)"),
                        (sid, f"https://dltv.org/matches/{sid}"))
    zero = backfill.pending_series(store, (0, 2))
    one = backfill.pending_series(store, (1, 2))
    assert zero and one and not {s for s, _ in zero} & {s for s, _ in one}
    assert len(zero) + len(one) == 40 == len(backfill.pending_series(store))
    active = backfill.active_players(store, now=NOW)
    split = [[p for p in active if backfill.shard_of(p.player_id, 2) == i] for i in (0, 1)]
    assert len(split[0]) + len(split[1]) == len(players) == 10


def test_board_players_come_first_and_are_never_guessed(store):
    seed(store)
    with store.con, store.con.cursor() as cur:  # a board player not seen for months, a duplicate name
        cur.execute(store._q("INSERT INTO {s}.players (player_id, nickname, slug) VALUES "
                             "(9001, 'OldStar', 'oldstar'), (9002, 'Twin', 'twin-1'), (9003, 'TWIN', 'twin-2'), "
                             "(9004, 'NoSlug', NULL)"))

    def proj(i, name):
        return ({"id": str(i), "attributes": {"line_score": 10, "stat_type": "Kills"},
                 "relationships": {"new_player": {"data": {"type": "new_player", "id": f"p{i}"}}}},
                {"type": "new_player", "id": f"p{i}", "attributes": {"display_name": name}})

    data, included = zip(*(proj(i, n) for i, n in enumerate(["ＯｌｄＳｔａｒ", "twin", "NoSlug", "Zian", "Nobody"])))
    store.set_state(backfill.BOARD_KEY, json.dumps({"observed_at": NOW.isoformat(),
                                                    "body": {"data": list(data), "included": list(included)}}))
    active = backfill.active_players(store, now=NOW)
    ids = [p.player_id for p in active]
    assert 9001 in ids and 9002 not in ids and 9003 not in ids and 9004 not in ids
    assert [p.on_board for p in active[:2]] == [True, True] and not active[2].on_board
    assert {active[0].slug, active[1].slug} == {"oldstar", "zian"}
    store.set_state(backfill.BOARD_KEY, "{not json")
    assert 9001 not in [p.player_id for p in backfill.active_players(store, now=NOW)]
    # active only within --active-days
    assert backfill.active_players(store, active_days=60, now=NOW + timedelta(days=90), board=set()) == []


def test_blocked_for_the_whole_run_is_not_ok(store):
    (pid, slug), *_ = seed(store)
    clock = Clock()
    summary = backfill.backfill_players(store, BlockingFactory(blocks=100), now=NOW, max_minutes=5,
                                        max_players=1, sleep=lambda s: setattr(clock, "t", clock.t + s),
                                        clock=clock, run_tag="r1")
    assert not summary["ok"] and summary["stopped"] == "blocked" and "no time left" in summary["blocked"]
    assert q(store, "SELECT next_page, complete FROM {s}.player_backfill") == [(1, False)]
    assert backfill.run_results(store, "r1", 2) == [False, None]
    assert backfill.run_results(store, "other", 2) == [None, None]


def test_opendota_daily_cap_shared_by_runs(store, monkeypatch):
    (pid, slug), *_ = seed(store)
    calls = []

    def fake_enrich(st, limit, seconds, client=None):
        calls.append((limit, seconds))
        return {"fetched": 3, "parsed": 3, "requests": 3}

    monkeypatch.setattr(backfill, "_enrich_step", fake_enrich)
    run(store, site(slug), enrich=5)
    run(store, site(slug), enrich=5)
    run(store, site(slug), enrich=5)
    assert [c[0] for c in calls] == [5, 2]  # the third run has nothing left today
    assert all(c[1] > 0 for c in calls)
    run(store, site(slug), enrich=5, now=NOW + timedelta(days=1))
    assert [c[0] for c in calls] == [5, 2, 5]


def test_health_warns_when_the_backfill_stalls(store):
    def check():
        report = health.health_check(store, now=datetime.now(UTC))
        (r,) = [r for r in report if r["check"] == "backfill_stalled"]
        return r

    assert check()["ok"]  # empty queue
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("INSERT INTO {s}.backfill_queue (series_id, url, added_at) "
                             "VALUES (1, 'u', now() - interval '3 days')"))
    r = check()
    assert not r["ok"] and r["count"] == 1 and r["severity"] == "warning"
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("INSERT INTO {s}.backfill_queue (series_id, url, done_at) VALUES (2, 'u', now())"))
    assert check()["ok"]


def test_cli_backfill_status_and_run_tag(store, dsn, monkeypatch, capsys):
    monkeypatch.setenv("DOTA_DB_DSN", dsn)
    seed(store)
    assert collector.main(["--schema", store.schema, "backfill-status"]) == 0
    assert "players: 10 active" in capsys.readouterr().out
    assert collector.main(["--schema", store.schema, "backfill-status", "--run-tag", "t", "--shards", "2"]) == 1
    store.set_state(backfill.RUN_KEY.format(1), json.dumps({"tag": "t", "ok": True}))
    store.set_state(backfill.RUN_KEY.format(0), json.dumps({"tag": "t", "ok": False}))
    assert collector.main(["--schema", store.schema, "backfill-status", "--run-tag", "t", "--shards", "2"]) == 0
    assert "shard 0/2 failed, shard 1/2 ok" in capsys.readouterr().out


# ----------------------------------------------------------------- review fixes


def test_parse_player_matches_empty_history_is_an_empty_last_page():
    """DLTV's real page for a history without rows (no head__to-head table at all): complete."""
    page = dltv.parse_player_matches(load("dota/player_matches_empty.html"))
    assert (page.slug, page.page, page.rows, page.next_page) == ("yatoro", 99, (), None)
    first = load("dota/player_matches_empty.html").replace("matches?page=99", "matches")
    assert dltv.parse_player_matches(first).page == 1
    # without the profile and filters it is no player page, even with the canonical link
    bare = '<html><head><link rel="canonical" href="https://dltv.org/players/x/matches"></head><body></body></html>'
    with pytest.raises(dltv.ParseError):
        dltv.parse_player_matches(bare)


def test_player_without_series_is_complete_not_an_error(store):
    (pid, slug), *_ = seed(store)
    empty = load("dota/player_matches_empty.html").replace(
        "https://dltv.org/players/yatoro/matches?page=99", url(slug))
    summary, requested = run(store, {url(slug): empty})
    assert requested == [url(slug)] and summary["player_errors"] == 0 and summary["completed"] == 1
    assert summary["ok"]
    assert q(store, "SELECT complete, last_error FROM {s}.player_backfill") == [(True, None)]
    summary, requested = run(store, {url(slug): empty})
    assert url(slug) not in requested  # complete and fresh: not fetched again


def test_backfilled_older_series_never_overwrite_the_current_identity(store):
    from dataclasses import replace

    current = dltv.parse_series(load("dota/match_finished.html"))
    store.save_series(current)
    p = next(p for p in current.players if p.role is not None and p.team_id is not None)
    ident = "SELECT nickname, team_id, role FROM {s}.players WHERE player_id = %s"
    before = q(store, ident, (p.player_id,))
    assert before == [(p.nickname, p.team_id, p.role)]

    def other(series_id, days, **changes):
        return replace(current, series_id=series_id, url=f"https://dltv.org/matches/{series_id}/x",
                       started_at=current.started_at + timedelta(days=days),
                       ended_at=current.ended_at + timedelta(days=days), games=(), odds=(),
                       players=(replace(p, **changes),))

    # a year-old series (as the backfill stores them): old nickname, old team, other role
    store.save_series(other(900001, -300, nickname=p.nickname + "~", team_id=999, role=5))
    assert q(store, ident, (p.player_id,)) == before
    # its own lineup row keeps the historical values
    assert q(store, "SELECT nickname, team_id FROM {s}.series_players WHERE series_id = 900001") == [
        (p.nickname + "~", 999)]
    # an older series still fills what is missing
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.players SET role = NULL WHERE player_id = %s"), (p.player_id,))
    store.save_series(other(900002, -200, role=4))
    assert q(store, ident, (p.player_id,)) == [(p.nickname, p.team_id, 4)]
    # a newer series does change it
    store.save_series(other(900003, 1, nickname="renamed", team_id=777, role=2))
    assert q(store, ident, (p.player_id,)) == [("renamed", 777, 2)]
    (at,), = q(store, "SELECT identity_at FROM {s}.players WHERE player_id = %s", (p.player_id,))
    assert at == current.started_at + timedelta(days=1)


def test_identity_at_is_filled_for_players_stored_before_the_column(store):
    seed(store)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("ALTER TABLE {s}.players DROP COLUMN identity_at"))
        cur.execute(store._q("INSERT INTO {s}.players (player_id, nickname) VALUES (9100, 'rosteronly')"))
    store.init_schema()
    rows = dict(q(store, "SELECT player_id, identity_at FROM {s}.players"))
    (started,), = q(store, "SELECT started_at FROM {s}.series WHERE series_id = %s", (S1,))
    assert all(v is not None for v in rows.values())
    assert sorted(set(v for k, v in rows.items() if k != 9100)) == [started]
    store.init_schema()  # idempotent


def test_a_run_where_every_history_page_fails_is_not_ok(store):
    players = seed(store)
    pages = {url(slug): "<html><body>something else</body></html>" for _, slug in players}
    summary, _ = run(store, pages, max_players=None, run_tag="t")
    assert summary["walked"] == 10 and summary["player_errors"] == 10 and summary["pages"] == 0
    assert not summary["ok"] and "10 of 10" in summary["failure"]
    assert backfill.run_results(store, "t", 1) == [False]
    # most of them failing is a failure too; one bad player among many is not
    good = {u: history_page(s, 1, [], 1) for u, s in ((url(s), s) for _, s in players)}
    half = dict(good)
    for _, slug in players[:6]:
        half[url(slug)] = "<html></html>"
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("DELETE FROM {s}.player_backfill"))
    assert not run(store, half, max_players=None)[0]["ok"]
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("DELETE FROM {s}.player_backfill"))
    one = dict(good)
    one[url(players[0][1])] = "<html></html>"
    assert run(store, one, max_players=None)[0]["ok"]


def test_enrichment_is_skipped_when_the_budget_is_spent(store, monkeypatch):
    (pid, slug), *_ = seed(store)
    clock = Clock()
    calls = []
    monkeypatch.setattr(backfill, "_enrich_step", lambda *a, **k: calls.append(a) or {"requests": 0})
    pages = site(slug)

    class Slow(FakeFetcher):
        def get(self, u, wait_for=None):
            clock.t += 590
            return super().get(u, wait_for)

    summary = backfill.backfill_players(store, lambda: Slow(pages), now=NOW, max_minutes=10, enrich=100,
                                        max_players=1, sleep=lambda s: None, clock=clock)
    assert calls == [] and summary["opendota"] == {"skipped": "no time left"}


def test_init_schema_runs_side_by_side(store, dsn):
    import threading

    from dota.store import DotaStore

    for _ in range(3):
        with store.con, store.con.cursor() as cur:
            cur.execute(store._q("DROP TABLE {s}.player_backfill, {s}.backfill_queue"))
        others = [DotaStore({"dsn": dsn}, schema=store.schema) for _ in range(3)]
        errors = []
        barrier = threading.Barrier(len(others))

        def init(s):
            try:
                barrier.wait()
                s.init_schema()
            except Exception as e:  # pragma: no cover - the failure being tested
                errors.append(e)

        threads = [threading.Thread(target=init, args=(s,)) for s in others]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for s in others:
            s.close()
        assert errors == []
    assert q(store, "SELECT count(*) FROM {s}.backfill_queue") == [(0,)]


def test_backfill_stops_while_a_restore_holds_its_lock(store, dsn):
    import psycopg2

    (pid, slug), *_ = seed(store)
    assert not backfill.restore_running(store)
    restore = psycopg2.connect(dsn)
    try:
        with restore.cursor() as cur:  # what dota-restore.yml runs first in its transaction
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{store.schema}.restore",))
        assert backfill.restore_running(store)
        summary, requested = run(store, site(slug), enrich=5)
        assert requested == [] and summary["stopped"] == "restore" and summary["ok"]
        assert summary["opendota"] == {"skipped": "restore running"}
    finally:
        restore.rollback()
        restore.close()
    assert not backfill.restore_running(store)
    summary, requested = run(store, site(slug))
    assert requested and summary["completed"] == 1


def test_restore_workflow_takes_the_backfill_lock():
    from pathlib import Path

    text = (Path(__file__).resolve().parents[1] / ".github/workflows/dota-restore.yml").read_text()
    lock = text.index("pg_advisory_xact_lock(hashtext('dota.restore'))")
    assert lock < text.index("DROP TABLE IF EXISTS") and "--single-transaction" in text


def test_series_stored_by_the_scan_during_a_run_is_not_fetched_again(store):
    """A run lasts hours: the regular scan (or its six-month history walk) can store a queued
    series meanwhile. It is checked again right before its fetch and skipped, never re-scraped."""
    from test_dota_store import make_series
    (pid, slug), *_ = seed(store)
    pages = site(slug)

    class ScanAlongside(FakeFetcher):
        def get(self, url, wait_for=None):
            if f"/matches/{S2}/" in url:  # while the backfill reads S2, the scan stores 400001
                store.save_series(make_series(400001))
            return super().get(url, wait_for)

    summary = backfill.backfill_players(store, lambda: ScanAlongside(pages), now=NOW, max_minutes=30,
                                        max_players=1, sleep=lambda s: None)
    assert summary["ok"] and summary["scraped"] == 1 and summary["failed"] == 0
    assert summary["skipped"] == 2  # S1 stored before the run, 400001 stored during it
    assert q(store, "SELECT done_at IS NOT NULL, attempts FROM {s}.backfill_queue WHERE series_id = 400001") \
        == [(True, 0)]


def test_with_the_api_key_the_daily_share_is_raised(store, monkeypatch):
    """Paid OpenDota requests (the OPENDOTA_API_KEY secret): the backfill's daily share rises to
    DAILY_KEYED; opendota.enrich's monthly ceiling still bounds the cost. Without it: unchanged."""
    from dota import opendota
    (pid, slug), *_ = seed(store)
    calls = []
    monkeypatch.setattr(backfill, "_enrich_step",
                        lambda st, limit, seconds, client=None: calls.append(limit) or {"requests": 0})
    monkeypatch.delenv(opendota.KEY_ENV, raising=False)
    run(store, site(slug), enrich=1400)
    monkeypatch.setenv(opendota.KEY_ENV, "k")
    run(store, site(slug), enrich=1400, now=NOW + timedelta(days=1))
    assert calls == [1400, backfill.DAILY_KEYED]


@pytest.fixture(autouse=True)
def no_real_opendota_key(monkeypatch):
    """A key in the developer's environment never changes these tests."""
    monkeypatch.delenv("OPENDOTA_API_KEY", raising=False)
