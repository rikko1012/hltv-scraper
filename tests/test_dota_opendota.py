"""dota.opendota: parsing saved OpenDota matches, player matching, the enrich run and its retries.

Fixtures under tests/fixtures/dota/opendota/ are real OpenDota responses, trimmed to the fields
used (per-minute arrays cut to 12 entries, logs to the first 800 s): match 9103792288 (parsed)
and 9114566513 (not parsed), /constants/heroes and /constants/patch."""

import io
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError

import pytest

from dota import collector, health, opendota
from dota.models import Game, GamePlayer, Player
from test_dota_store import listed, make_series, store, dsn  # noqa: F401 (fixtures)

FIX = Path(__file__).parent / "fixtures" / "dota" / "opendota"
PARSED_ID, UNPARSED_ID, MISSING_ID = 9103792288, 9114566513, 1


def load(name):
    return json.loads((FIX / name).read_text())


class FakeClient:
    """Stands in for opendota.Client: path -> (status, body); records every request."""

    def __init__(self, responses=None):
        self.responses = {
            f"/matches/{PARSED_ID}": (200, load("match_parsed.json")),
            f"/matches/{UNPARSED_ID}": (200, load("match_unparsed.json")),
            f"/matches/{MISSING_ID}": (404, {"error": "Not Found"}),
            "/constants/heroes": (200, load("heroes.json")),
            "/constants/patch": (200, load("patch.json")),
            **(responses or {}),
        }
        self.requests = 0
        self.paths = []

    def get(self, path, budget_left=None):
        self.requests += 1
        self.paths.append(path)
        r = self.responses[path]
        if isinstance(r, Exception):
            raise r
        return r


# --------------------------------------------------------------------------- parsing


def test_parse_parsed_match():
    meta, rows = opendota.parse_match(load("match_parsed.json"), {61: "7.42"})
    assert meta == {"patch": 61, "patch_name": "7.42", "radiant_win": True, "od_parsed": True,
                    "od_start_time": datetime.fromtimestamp(1795528654, timezone.utc)}
    assert len(rows) == 10
    r = rows[0]
    assert (r["account_id"], r["is_radiant"], r["hero_id_valve"]) == (86698277, True, 78)
    assert (r["lane"], r["lane_role"], r["is_roaming"]) == (3, 3, False)
    assert r["lane_efficiency_pct"] == pytest.approx(68.09)
    assert (r["gold_10"], r["xp_10"], r["lh_10"], r["dn_10"]) == (3369, 4285, 41, 7)
    # kills / deaths / assists before 10:00 (600 s) from the logs; later entries are ignored
    assert [(r["kills_10"], r["deaths_10"], r["assists_10"]) for r in rows] == [
        (3, 0, 0), (1, 1, 1), (0, 2, 1), (1, 0, 2), (1, 1, 1),
        (1, 0, 0), (1, 1, 0), (1, 2, 2), (0, 3, 2), (1, 0, 2)]
    radiant_kills = sum(r["kills_10"] for r in rows if r["is_radiant"])
    dire_deaths = sum(r["deaths_10"] for r in rows if not r["is_radiant"])
    assert radiant_kills == dire_deaths == 6
    assert rows[1]["is_roaming"] is True and rows[5]["is_radiant"] is False


def test_parse_unparsed_match_has_no_lane_fields():
    meta, rows = opendota.parse_match(load("match_unparsed.json"))
    assert meta["od_parsed"] is False and meta["patch"] == 61 and meta["patch_name"] is None
    assert meta["radiant_win"] is True and meta["od_start_time"].year == 2026
    assert [r["account_id"] for r in rows][:2] == [100594231, 402583877]
    for r in rows:
        assert r["hero_id_valve"] and r["is_radiant"] is not None
        assert all(r[k] is None for k in ("lane", "lane_role", "is_roaming", "lane_efficiency_pct",
                                          "gold_10", "xp_10", "lh_10", "dn_10", "kills_10",
                                          "deaths_10", "assists_10"))


def test_short_game_and_missing_logs_leave_nulls():
    match = load("match_parsed.json")
    p = match["players"][0]
    p["gold_t"] = p["gold_t"][:8]
    del p["assists_log"]
    _, rows = opendota.parse_match(match)
    assert rows[0]["gold_10"] is None and rows[0]["xp_10"] == 4285
    assert rows[0]["assists_10"] is None and rows[0]["kills_10"] == 3


def test_match_players_steam_id_then_side_and_hero():
    _, rows = opendota.parse_match(load("match_parsed.json"))
    context = {"radiant_team_id": 1, "dire_team_id": 2, "players": [
        {"player_id": 11, "team_id": 1, "hero": "Brewmaster"},
        {"player_id": 12, "team_id": 1, "hero": "Lone Druid"},
        {"player_id": 13, "team_id": 2, "hero": "Lone Druid"},     # wrong side
        {"player_id": 14, "team_id": 2, "hero": "Bounty Hunter"},
    ]}
    calls = []

    def heroes():
        calls.append(1)
        return {int(k): v["localized_name"] for k, v in load("heroes.json").items()}

    # 86698277 -> two DLTV players share the steam id: the one in this game wins
    n = opendota.match_players(rows, context, {86698277: [99, 11]}, heroes)
    got = {r["account_id"]: r["player_id"] for r in rows}
    assert got[86698277] == 11
    assert got[331855530] == 12      # Lone Druid, radiant
    assert got[103735745] == 14      # Bounty Hunter, dire
    assert got[346412363] is None    # no steam id, no DLTV line with that hero
    assert n == 3 and len(calls) == 1
    # everyone found by steam id: the hero table is never needed
    rows2 = [dict(r) for r in rows]
    opendota.match_players(rows2, context, {r["account_id"]: [r["account_id"]] for r in rows2},
                           lambda: pytest.fail("hero table fetched"))


# --------------------------------------------------------------------------- client


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_client_paces_and_backs_off_once_on_429():
    t = [0.0]
    slept = []
    answers = [HTTPError("u", 429, "Too Many", {"Retry-After": "7"}, None),
               FakeResponse(b'{"ok": 1}'), FakeResponse(b'{"ok": 2}'),
               HTTPError("u", 429, "Too Many", {}, None), HTTPError("u", 429, "Too Many", {}, None)]

    def opener(req, timeout):
        assert req.full_url.startswith("https://api.opendota.com/api/matches/")
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    def sleep(s):
        slept.append(s)
        t[0] += s

    c = opendota.Client(sleep=sleep, clock=lambda: t[0], opener=opener)
    assert c.get("/matches/1") == (200, {"ok": 1})
    assert slept == [7.0]  # Retry-After; that wait already covers the pace before the retry
    t[0] += 0.5
    assert c.get("/matches/2") == (200, {"ok": 2})
    assert slept[-1] == pytest.approx(0.6)     # 1.1 s between two requests
    with pytest.raises(opendota.RateLimited):
        c.get("/matches/3")
    assert c.requests == 5


def test_client_does_not_wait_past_the_time_budget():
    def opener(req, timeout):
        raise HTTPError("u", 429, "Too Many", {}, None)

    c = opendota.Client(sleep=lambda s: pytest.fail("slept"), opener=opener)
    with pytest.raises(opendota.RateLimited):
        c.get("/matches/1", budget_left=lambda: 10)


def test_client_gives_up_on_a_long_retry_after_without_a_budget():
    def opener(req, timeout):
        raise HTTPError("u", 429, "Too Many", {"Retry-After": "86400"}, None)

    c = opendota.Client(sleep=lambda s: pytest.fail(f"slept {s}"), opener=opener)
    with pytest.raises(opendota.RateLimited, match="too long"):
        c.get("/matches/1")
    assert c.requests == 1


def test_truncated_body_is_a_match_error_and_the_run_goes_on(store):
    import http.client

    s = od_series()
    store.save_series(s)
    bodies = {f"/matches/{MISSING_ID}": None,
              f"/matches/{UNPARSED_ID}": (FIX / "match_unparsed.json").read_bytes(),
              f"/matches/{PARSED_ID}": "truncated",
              "/constants/patch": (FIX / "patch.json").read_bytes(),
              "/constants/heroes": (FIX / "heroes.json").read_bytes()}

    class Truncated(FakeResponse):
        def read(self, *a):
            raise http.client.IncompleteRead(b"{", 100)

    def opener(req, timeout):
        body = bodies[req.full_url.removeprefix(opendota.API)]
        if body is None:
            raise HTTPError("u", 404, "Not Found", {}, io.BytesIO(b"{}"))
        return Truncated(b"") if body == "truncated" else FakeResponse(body)

    summary = opendota.enrich(store, limit=60, client=opendota.Client(sleep=lambda s: None, opener=opener))
    assert (summary["fetched"], summary["missing"], summary["errors"]) == (1, 1, 1)
    assert store.get_state(opendota.OK_STATE_KEY)
    assert json.loads(store.get_state(opendota.SUMMARY_STATE_KEY))["errors"] == 1
    err = store.frame("SELECT last_error FROM opendota_status WHERE steam_match_id = %s", (PARSED_ID,))
    assert err["last_error"][0].startswith("IncompleteRead")


def test_404_is_a_status_not_an_error():
    def opener(req, timeout):
        raise HTTPError("u", 404, "Not Found", {}, io.BytesIO(b'{"error":"Not Found"}'))

    assert opendota.Client(sleep=lambda s: None, opener=opener).get("/matches/1")[0] == 404


# --------------------------------------------------------------------------- with a database


RADIANT, DIRE = 5992, 7797
HERO_NAMES = {int(k): v["localized_name"] for k, v in load("heroes.json").items()}


def od_series(series_id=429135):
    """A series whose game 1 is the parsed fixture match, game 2 the unparsed one and game 3 a
    match OpenDota does not know. DLTV knows the steam id of all but two game-1 players."""
    match = load("match_parsed.json")
    s = make_series(series_id, games=3)
    players, lines = [], []
    for i, p in enumerate(match["players"]):
        team = RADIANT if p["isRadiant"] else DIRE
        steam = None if p["account_id"] in (331855530, 103735745) else p["account_id"]
        players.append(Player(100 + i, f"p{i}", f"p{i}", team, role=i % 5 + 1, steam_id=steam))
        lines.append(GamePlayer(100 + i, f"p{i}", f"p{i}", team, hero=HERO_NAMES[p["hero_id"]], hero_id=500 + i))
    g1, g2, g3 = s.games
    games = (replace(g1, steam_match_id=PARSED_ID, players=tuple(lines)),
             replace(g2, steam_match_id=UNPARSED_ID),
             replace(g3, steam_match_id=MISSING_ID, players=()))
    return replace(s, players=tuple(players), games=games)


def age_status(store, steam_id, hours):
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE opendota_status SET last_attempt_at = now() - %s * interval '1 hour' "
                    "WHERE steam_match_id = %s", (hours, steam_id))


def test_enrich_stores_meta_and_lanes(store):
    s = od_series()
    store.save_series(s)
    map1, map2, map3 = (g.map_id for g in s.games)
    assert [m for m, _ in store.opendota_due()] == [map3, map2, map1]  # same start: newest map first
    client = FakeClient()
    summary = opendota.enrich(store, limit=60, client=client)
    assert summary["fetched"] == 2 and summary["parsed"] == 1 and summary["unparsed"] == 1
    assert summary["missing"] == 1 and summary["errors"] == 0
    assert client.paths.count("/constants/patch") == 1  # cached for the run
    assert client.paths.count("/constants/heroes") == 1

    meta = store.frame("SELECT * FROM game_meta ORDER BY map_id").set_index("map_id")
    assert set(meta.index) == {map1, map2}
    assert meta.loc[map1, "od_parsed"] and not meta.loc[map2, "od_parsed"]
    assert meta.loc[map1, "patch"] == 61 and meta.loc[map1, "patch_name"] == "7.42"
    assert meta.loc[map1, "steam_match_id"] == PARSED_ID and meta.loc[map1, "radiant_win"]

    lanes = store.frame("SELECT * FROM game_player_lanes WHERE map_id = %s ORDER BY account_id",
                        (map1,)).set_index("account_id")
    assert len(lanes) == 10 and lanes["player_id"].notna().all()  # 8 by steam id, 2 by hero
    assert lanes.loc[331855530, "player_id"] == 104 and lanes.loc[103735745, "player_id"] == 109
    r = lanes.loc[86698277]
    assert (r.player_id, r.is_radiant, r.lane, r.lane_role, bool(r.is_roaming)) == (100, True, 3, 3, False)
    assert (r.gold_10, r.xp_10, r.lh_10, r.dn_10, r.kills_10, r.deaths_10, r.assists_10) == (
        3369, 4285, 41, 7, 3, 0, 0)
    assert r.lane_efficiency_pct == pytest.approx(68.09, abs=0.01) and r.hero_id_valve == 78
    assert r.steam_match_id == PARSED_ID

    unparsed = store.frame("SELECT * FROM game_player_lanes WHERE map_id = %s", (map2,))
    assert len(unparsed) == 10 and unparsed["lane"].isna().all() and unparsed["gold_10"].isna().all()
    assert unparsed["hero_id_valve"].notna().all()

    st = store.frame("SELECT steam_match_id, state, attempts FROM opendota_status ORDER BY 1")
    assert list(st.itertuples(index=False, name=None)) == [
        (MISSING_ID, "missing", 1), (PARSED_ID, "parsed", 1), (UNPARSED_ID, "unparsed", 1)]
    assert store.get_state(opendota.OK_STATE_KEY)
    assert json.loads(store.get_state(opendota.SUMMARY_STATE_KEY))["parsed"] == 1

    # nothing is due right after; a re-scrape of the series keeps the OpenDota rows
    assert store.opendota_due() == []
    store.save_series(s)
    assert len(store.frame("SELECT * FROM game_player_lanes")) == 20
    assert opendota.enrich(store, limit=60, client=FakeClient())["due"] == 0


def test_retry_windows(store):
    s = od_series()
    store.save_series(s)
    opendota.enrich(store, limit=60, client=FakeClient())
    due = lambda: {sid for _, sid in store.opendota_due()}  # noqa: E731
    # not parsed yet: again after 12 h, for 7 days after the first try
    age_status(store, UNPARSED_ID, 13)
    assert due() == {UNPARSED_ID}
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE opendota_status SET first_attempt_at = now() - interval '8 days' "
                    "WHERE steam_match_id = %s", (UNPARSED_ID,))
    assert due() == set()
    # unknown to OpenDota (404): again after 24 h, three tries in all
    age_status(store, MISSING_ID, 23)
    assert due() == set()
    for attempt in (2, 3):
        age_status(store, MISSING_ID, 25)
        assert due() == {MISSING_ID}
        opendota.enrich(store, limit=60, client=FakeClient())
        assert store.frame("SELECT attempts FROM opendota_status WHERE steam_match_id = 1")["attempts"][0] == attempt
    age_status(store, MISSING_ID, 25)
    assert due() == set()
    # parsed later: the unparsed rows are replaced by the parsed ones
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE opendota_status SET first_attempt_at = now(), last_attempt_at = now() - "
                    "interval '13 hours' WHERE steam_match_id = %s", (UNPARSED_ID,))
    parsed_now = load("match_unparsed.json")
    parsed_now["od_data"]["has_parsed"] = True
    for p in parsed_now["players"]:
        p.update(lane=1, lane_role=1, gold_t=list(range(0, 1200, 100)), kills_log=[], deaths_log=[])
    summary = opendota.enrich(store, limit=60, client=FakeClient({f"/matches/{UNPARSED_ID}": (200, parsed_now)}))
    assert summary["parsed"] == 1
    map2 = s.games[1].map_id
    rows = store.frame("SELECT lane, gold_10, assists_10 FROM game_player_lanes WHERE map_id = %s", (map2,))
    assert len(rows) == 10 and set(rows["gold_10"]) == {1000} and rows["assists_10"].isna().all()
    assert store.frame("SELECT od_parsed FROM game_meta WHERE map_id = %s", (map2,))["od_parsed"][0]


def test_limit_errors_and_rate_limit(store):
    s = od_series()
    store.save_series(s)
    # the limit counts every request, the /constants ones too: with 4, the patch table (fetched
    # before the first match), the 404, one match and the hero table it needs
    client = FakeClient()
    summary = opendota.enrich(store, limit=4, client=client)
    assert summary["requests"] == 4 and summary["due"] == 3
    assert (summary["missing"], summary["fetched"], summary["stopped"]) == (1, 1, "limit")
    assert client.paths == ["/constants/patch", f"/matches/{MISSING_ID}", f"/matches/{UNPARSED_ID}",
                            "/constants/heroes"]
    assert store.frame("SELECT patch, patch_name FROM game_meta").iloc[0].tolist() == [61, "7.42"]
    # a limit of 1 leaves no room for the patch table: the match is stored, its patch name unknown
    with store.con, store.con.cursor() as cur:
        cur.execute("DELETE FROM opendota_status; DELETE FROM game_meta; DELETE FROM game_player_lanes")
    client = FakeClient()
    assert opendota.enrich(store, limit=1, client=client)["missing"] == 1
    assert client.paths == [f"/matches/{MISSING_ID}"]
    # a server error is recorded and retried an hour later; the run goes on
    with store.con, store.con.cursor() as cur:
        cur.execute("DELETE FROM opendota_status; DELETE FROM game_meta; DELETE FROM game_player_lanes")
    client = FakeClient({f"/matches/{PARSED_ID}": (502, None),
                         f"/matches/{UNPARSED_ID}": OSError("timed out")})
    summary = opendota.enrich(store, limit=60, client=client)
    assert summary["errors"] == 2 and summary["missing"] == 1 and summary["fetched"] == 0
    st = dict(store.frame("SELECT steam_match_id, last_error FROM opendota_status WHERE state = 'error'")
              .itertuples(index=False, name=None))
    assert st == {PARSED_ID: "HTTP 502", UNPARSED_ID: "OSError: timed out"}
    assert store.opendota_due() == []
    age_status(store, PARSED_ID, 2)
    assert [sid for _, sid in store.opendota_due()] == [PARSED_ID]
    # a 429 that will not go away ends the run without counting as a try
    summary = opendota.enrich(store, limit=60, client=FakeClient(
        {f"/matches/{PARSED_ID}": opendota.RateLimited("429 twice")}))
    assert summary["stopped"] == "rate limit" and summary["errors"] == 0
    assert [sid for _, sid in store.opendota_due()] == [PARSED_ID]


def test_cached_constants_still_serve_the_last_game_of_a_spent_limit(store):
    """The request limit stops new /constants fetches, not the use of tables already cached."""
    s = od_series()
    store.save_series(s)
    with store.con, store.con.cursor() as cur:  # nobody known by steam id: the hero table is needed
        cur.execute("UPDATE players SET steam_id = NULL")
    client = FakeClient()
    summary = opendota.enrich(store, limit=5, client=client)
    # the parsed match is the 5th and last request: both tables come from the run's cache
    assert client.paths == ["/constants/patch", f"/matches/{MISSING_ID}", f"/matches/{UNPARSED_ID}",
                            "/constants/heroes", f"/matches/{PARSED_ID}"]
    assert summary["requests"] == 5 and summary["fetched"] == 2
    assert set(store.frame("SELECT patch_name FROM game_meta")["patch_name"]) == {"7.42"}
    lanes = store.frame("SELECT player_id FROM game_player_lanes WHERE map_id = %s", (s.games[0].map_id,))
    assert len(lanes) == 10 and lanes["player_id"].notna().all()  # all ten by side + hero


def test_hero_table_out_of_reach_keeps_the_game_due(store):
    """A game that needs the hero table when the limit is spent is not stored with players left
    unmatched for good: it stays due (first in line) for the next run."""
    s = od_series()
    store.save_series(s)
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE players SET steam_id = NULL")
    client = FakeClient()
    summary = opendota.enrich(store, limit=3, client=client)
    assert client.paths == ["/constants/patch", f"/matches/{MISSING_ID}", f"/matches/{UNPARSED_ID}"]
    assert (summary["fetched"], summary["missing"], summary["stopped"]) == (0, 1, "limit")
    assert store.frame("SELECT count(*) AS n FROM game_meta")["n"][0] == 0
    assert [sid for _, sid in store.opendota_due()][0] == UNPARSED_ID
    # the run's first match is stored all the same (a tiny limit must still make progress)
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE games SET steam_match_id = NULL WHERE steam_match_id = %s", (MISSING_ID,))
    summary = opendota.enrich(store, limit=2, client=FakeClient())
    assert summary["fetched"] == 1 and store.frame("SELECT count(*) AS n FROM game_meta")["n"][0] == 1


def test_unfinished_games_and_games_without_steam_id_are_not_due(store):
    s = od_series()
    g1, g2, g3 = s.games
    live = replace(s, status="live", games=(replace(g1, winner_team_id=None), replace(g2, steam_match_id=None)))
    store.save_series(live)
    assert store.opendota_due() == []
    store.save_series(replace(live, games=(g1,)))  # map 1 over: due although the series is live
    assert [sid for _, sid in store.opendota_due()] == [PARSED_ID]


def test_update_cycle_runs_enrichment_and_never_fails_on_it(store, monkeypatch):
    from test_dota_collector import factory_for, site

    factory = factory_for(site())
    monkeypatch.setattr(type(store), "automatic_history", False)
    store.save_series(od_series())
    summary = collector.update(store, factory, pages=1, limit=0, ranking_every_hours=0,
                               enrich_limit=40, opendota_client=FakeClient())
    assert summary["opendota"]["parsed"] == 1 and collector.cycle_ok(summary)
    assert "OpenDota 2 games (1 parsed)" in collector._summary_line(summary)

    class Broken(FakeClient):
        def get(self, path, budget_left=None):
            raise RuntimeError("boom")

    def broken_due(limit=None):
        raise RuntimeError("database hiccup")

    monkeypatch.setattr(store, "opendota_due", broken_due)
    summary = collector.update(store, factory, pages=1, limit=0, ranking_every_hours=0,
                               enrich_limit=40, opendota_client=Broken())
    assert summary["opendota"] == {"error": "database hiccup"} and collector.cycle_ok(summary)
    assert json.loads(store.get_state(opendota.SUMMARY_STATE_KEY))["error"] == "database hiccup"
    # off by default when update() is called directly
    assert "opendota" not in collector.update(store, factory, pages=1, limit=0, ranking_every_hours=0)


def test_time_budget_stops_the_run(store):
    store.save_series(od_series())
    t = [0.0]

    class Slow(FakeClient):
        def get(self, path, budget_left=None):
            t[0] += 50
            return super().get(path, budget_left)

    summary = opendota.enrich(store, limit=60, client=Slow(), time_budget=100, clock=lambda: t[0])
    assert summary["stopped"] == "time" and summary["fetched"] + summary["missing"] < 3


def test_health_warns_when_opendota_stalls(store):
    now = datetime.now(timezone.utc)
    store.save_series(od_series())
    check = lambda: {r["check"]: r for r in health.health_check(store, now=now)}["opendota_stalled"]  # noqa: E731
    assert check()["ok"]  # games stored just now: nothing has had a day to be fetched
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE games SET first_seen_at = now() - interval '25 hours'")
    r = check()
    assert not r["ok"] and r["count"] == 3 and r["severity"] == "warning" and "never" in r["description"]
    store.set_state(opendota.OK_STATE_KEY, (now - timedelta(hours=2)).isoformat())
    assert check()["ok"]
    store.set_state(opendota.OK_STATE_KEY, (now - timedelta(hours=30)).isoformat())
    assert check()["count"] == 3
    opendota.enrich(store, limit=60, client=FakeClient())  # nothing waiting any more
    store.set_state(opendota.OK_STATE_KEY, (now - timedelta(hours=30)).isoformat())
    assert check()["ok"]


def test_cli_enrich(store, monkeypatch, capsys):
    store.save_series(od_series())
    monkeypatch.setattr(opendota, "Client", FakeClient)
    monkeypatch.setenv("DOTA_DB_DSN", os.environ["HLTV_TEST_DSN"])
    assert collector.main(["enrich", "--limit", "60", "--schema", store.schema]) == 0
    assert "2 of 3 due games fetched (1 parsed" in capsys.readouterr().out


def test_a_spent_time_budget_is_not_unlimited(store):
    """time_budget=0 means no time left (nothing fetched), not "no limit"; None is no limit."""
    store.save_series(od_series())
    client = FakeClient()
    summary = opendota.enrich(store, limit=60, client=client, time_budget=0)
    assert summary["stopped"] == "time" and summary["requests"] == 0 and summary["fetched"] == 0
    assert opendota.enrich(store, limit=60, client=FakeClient(), time_budget=None)["fetched"] > 0


# --------------------------------------------------------------------------- API key


@pytest.fixture(autouse=True)
def no_real_key(monkeypatch):
    """Tests never send (or depend on) a real OpenDota key from the environment."""
    monkeypatch.delenv(opendota.KEY_ENV, raising=False)


def test_key_from_the_environment_goes_only_to_the_opendota_api_over_https(monkeypatch):
    urls = []

    def opener(req, timeout):
        urls.append(req.full_url)
        return FakeResponse(b"{}")

    monkeypatch.setenv(opendota.KEY_ENV, " k3y-abc \n")
    c = opendota.Client(sleep=lambda s: None, opener=opener)
    assert c.authenticated
    c.get("/matches/1")
    c.get("/constants/heroes?x=1")
    assert urls == [opendota.API + "/matches/1?api_key=k3y-abc",
                    opendota.API + "/constants/heroes?x=1&api_key=k3y-abc"]
    # never to another host, nor over plain HTTP
    for base in ("http://api.opendota.com/api", "https://example.org/api", "https://api.opendota.com.evil.test/api"):
        other = opendota.Client(base=base, sleep=lambda s: None, opener=opener)
        assert not other.authenticated
        other.get("/matches/2")
        assert "api_key" not in urls[-1]


def test_no_key_means_no_key_parameter(monkeypatch):
    urls = []
    c = opendota.Client(sleep=lambda s: None, opener=lambda req, timeout: urls.append(req.full_url) or FakeResponse(b"{}"))
    assert not c.authenticated
    c.get("/matches/1")
    assert urls == [opendota.API + "/matches/1"]


def test_errors_never_show_the_key_in_logs_or_stored_errors(store, caplog, monkeypatch):
    import logging

    secret = "s3cr3t-key-value"
    s = od_series()
    store.save_series(s)

    def opener(req, timeout):
        raise OSError(f"proxy refused {req.full_url}")  # an error message that echoes the URL

    monkeypatch.setenv(opendota.KEY_ENV, secret)
    caplog.set_level(logging.INFO, logger="dota")
    summary = opendota.enrich(store, limit=60, client=opendota.Client(sleep=lambda s: None, opener=opener))
    assert summary["authenticated"] and summary["errors"] >= 1
    assert secret not in caplog.text and "api_key=***" in caplog.text
    stored = " ".join(store.frame("SELECT coalesce(last_error, '') AS e FROM opendota_status")["e"])
    assert secret not in stored and "***" in stored
    assert secret not in (store.get_state(opendota.SUMMARY_STATE_KEY) or "")
    assert "requests with the API key" in caplog.text


def test_key_speeds_up_pacing_only_with_the_key(monkeypatch):
    assert opendota.Client().min_interval == opendota.MIN_INTERVAL == 1.1
    monkeypatch.setenv(opendota.KEY_ENV, "k")
    assert opendota.Client().min_interval == opendota.KEYED_MIN_INTERVAL == 0.1
    assert opendota.Client(min_interval=2.0).min_interval == 2.0
    # a key that would not be sent (another host) does not speed anything up either
    assert opendota.Client(base="https://example.org/api").min_interval == 1.1
    assert opendota.key_configured()


def test_monthly_ceiling_bounds_paid_requests(store):
    """With the key every request is paid: a hard ceiling per UTC month for all runs together."""
    class PaidClient(FakeClient):
        authenticated = True

    store.save_series(od_series())
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    store.set_state(opendota.MONTH_STATE_KEY, json.dumps({"month": month, "requests": opendota.MONTHLY_CAP_KEYED - 2}))
    client = PaidClient()
    summary = opendota.enrich(store, limit=60, client=client)
    assert client.requests <= 2 and summary["requests"] == client.requests
    assert opendota.month_requests(store, month) == opendota.MONTHLY_CAP_KEYED - 2 + client.requests
    store.set_state(opendota.MONTH_STATE_KEY, json.dumps({"month": month, "requests": opendota.MONTHLY_CAP_KEYED}))
    client = PaidClient()
    summary = opendota.enrich(store, limit=60, client=client)
    assert summary["stopped"] == "monthly cap" and client.requests == 0
    # a new month starts from zero; the free tier is never held to the paid ceiling
    assert opendota.month_requests(store, "2099-01") == 0
    summary = opendota.enrich(store, limit=60, client=FakeClient())
    assert summary["stopped"] != "monthly cap"
