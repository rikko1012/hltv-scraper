"""dota.store: own schema, idempotent saves, listing transitions, due-series bookkeeping."""

from dataclasses import replace
import gzip
import os
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

from dota.models import (
    DraftAction,
    EventPage,
    EventRef,
    Game,
    GamePlayer,
    ListedMatch,
    Odds,
    Player,
    RankedTeam,
    Series,
    Team,
    TeamPage,
)

UTC = timezone.utc
NOW = datetime.now(UTC).replace(microsecond=0)


@pytest.fixture
def dsn():
    value = os.environ.get("HLTV_TEST_DSN")
    if not value:
        pytest.skip("set HLTV_TEST_DSN to run database tests")
    return value


def _public_tables(dsn):
    import psycopg2

    con = psycopg2.connect(dsn)
    try:
        with con.cursor() as cur:
            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
            return {r[0] for r in cur.fetchall()}
    finally:
        con.close()


@pytest.fixture
def store(dsn):
    from dota.store import DotaStore

    schema = f"dota_test_{uuid.uuid4().hex[:8]}"
    s = DotaStore({"dsn": dsn}, schema=schema)
    s.init_schema()
    yield s
    s.con.rollback()
    with s.con, s.con.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")
    s.close()


def listed(series_id, status, time=None, score=(None, None), **kw):
    return ListedMatch(series_id=series_id, url=f"https://dltv.org/matches/{series_id}/a-vs-b",
                       slug="a-vs-b", team1="Team A", team2="Team B", event="DreamLeague S30",
                       event_slug="dreamleague-season-30", status=status, format="bo3",
                       time=time, score1=score[0], score2=score[1], **kw)


def make_series(series_id=429135, status="finished", games=2):
    t1 = Team(5992, "Team A", "team-a", "A", "eu")
    t2 = Team(7797, "Team B", "team-b", "B", "ru")
    players = tuple(Player(100 + i, f"p{i}", f"p{i}", 5992 if i < 5 else 7797, role=i % 5 + 1)
                    for i in range(10))
    game_list = []
    for n in range(1, games + 1):
        gp = tuple(GamePlayer(p.player_id, p.nickname, p.slug, p.team_id, hero=f"Hero{i}", hero_id=i,
                              kills=i, deaths=1, assists=2, gpm=500, items=("Blink Dagger", "BKB"),
                              kill_participation=55.5, scepter=i == 0)
                   for i, p in enumerate(players))
        draft = tuple(DraftAction(o, 5992 if o % 2 else 7797, "radiant" if o % 2 else "dire",
                                  "ban" if o < 8 else "pick", f"Hero{o}", o) for o in range(1, 25))
        game_list.append(Game(number=n, map_id=900000 + series_id * 10 + n, steam_match_id=8000000000 + n,
                              radiant_team_id=5992, dire_team_id=7797, winner_team_id=5992,
                              radiant_kills=30, dire_kills=12, duration_seconds=2400,
                              started_at=NOW - timedelta(hours=3), players=gp, draft=draft,
                              radiant_gold_lead_10=1500, radiant_kills_10=6, dire_kills_10=3))
    return Series(series_id=series_id, url=f"https://dltv.org/matches/{series_id}/a-vs-b", slug="a-vs-b",
                  status=status, best_of=3, team1=t1, team2=t2,
                  score1=games if status == "finished" else 1, score2=0,
                  event=EventRef(6000, "DreamLeague S30", "dreamleague-season-30", tier=1,
                                 stage="Group Stage", group="Group B", league_id=20212),
                  started_at=NOW - timedelta(hours=3),
                  ended_at=NOW - timedelta(hours=1) if status == "finished" else None,
                  players=players, games=tuple(game_list),
                  odds=(Odds(9, 0, "Match Winner", 1.54, 2.222), Odds(19, 7, "Maps Total 2.5", 2.34, 1.53)))


COUNTED = ("teams", "players", "events", "series", "series_players", "games", "game_players",
           "draft", "odds", "raw_pages")


def counts(store):
    return {t: int(store.frame(f"SELECT count(*) AS n FROM {t}")["n"][0]) for t in COUNTED}


def test_invalid_schema_name_rejected(dsn):
    from dota.store import DotaStore

    for bad in ("public; drop table x", "Dota", "1dota", ""):
        with pytest.raises(ValueError):
            DotaStore({"dsn": dsn}, schema=bad)


@pytest.mark.parametrize("bad", ["public", "information_schema", "pg_catalog", "pg_temp", "dota\n"])
def test_reserved_schema_rejected_before_connecting(bad):
    from dota.store import DotaStore

    # rejected before psycopg2.connect, so no database is needed: nothing reaches public
    with pytest.raises(ValueError):
        DotaStore({"dsn": "host=nonexistent.invalid"}, schema=bad)


def test_tables_live_only_in_own_schema(dsn):
    from dota.store import DotaStore

    before = _public_tables(dsn)
    schema = f"dota_test_{uuid.uuid4().hex[:8]}"
    with DotaStore({"dsn": dsn}, schema=schema) as s:
        s.init_schema()
        s.init_schema()  # idempotent
        s.save_series(make_series(), html="<html>x</html>")
        s.save_listing([listed(1, "upcoming", NOW)])
        tables = set(s.frame("SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                             (schema,))["table_name"])
        with s.con, s.con.cursor() as cur:
            cur.execute(f"DROP SCHEMA {schema} CASCADE")
    assert tables == {"teams", "players", "events", "listed_matches", "series", "series_players",
                      "games", "game_players", "draft", "odds", "rankings", "scrape_status",
                      "raw_pages", "scraper_state", "prematch_snapshots", "game_meta", "game_player_lanes",
                      "opendota_status", "series_lineup_snapshots", "prop_line_snapshots",
                      "odds_snapshots", "player_backfill", "backfill_queue", "early_refetch"}
    assert _public_tables(dsn) == before


def test_save_series_is_idempotent(store):
    s = make_series()
    store.save_series(s, html="<html>page</html>")
    first = counts(store)
    assert first == {"teams": 2, "players": 10, "events": 1, "series": 1, "series_players": 10,
                     "games": 2, "game_players": 20, "draft": 48, "odds": 2, "raw_pages": 1}
    store.save_series(s, html="<html>page</html>")
    assert counts(store) == first

    row = store.frame("SELECT * FROM series").iloc[0]
    assert row.status == "finished" and row.team1_id == 5992 and row.group_name == "Group B"
    gp = store.frame("SELECT items, scepter, kill_participation FROM game_players ORDER BY map_id, slot").iloc[0]
    assert gp["items"] == ["Blink Dagger", "BKB"] and gp.scepter and gp.kill_participation == pytest.approx(55.5)
    html = store.frame("SELECT html_gz FROM raw_pages")["html_gz"][0]
    assert gzip.decompress(bytes(html)).decode() == "<html>page</html>"
    assert store.stored_finished_ids() == {429135}


def test_resave_replaces_children(store):
    store.save_series(make_series(status="live", games=2))
    assert store.stored_finished_ids() == set()
    store.save_series(make_series(status="finished", games=1))  # e.g. a map later dropped as aborted
    c = counts(store)
    assert c["games"] == 1 and c["game_players"] == 10 and c["draft"] == 24
    assert store.stored_finished_ids() == {429135}


def test_listing_status_transitions(store):
    start = NOW + timedelta(hours=2)
    assert store.save_listing([listed(1, "upcoming", start), listed(1, "upcoming", start)]) == 1
    store.save_listing([listed(1, "live", None, (1, 0), live_map=2)])
    row = store.frame("SELECT * FROM listed_matches").iloc[0]
    assert row.status == "live" and row.score1 == 1 and row.live_map == 2
    assert row.scheduled_at == start  # a live row has no time: the schedule is kept

    end = NOW + timedelta(hours=5)
    store.save_listing([listed(1, "finished", end, (2, 1))])
    row = store.frame("SELECT * FROM listed_matches").iloc[0]
    assert row.status == "finished" and (row.score1, row.score2) == (2, 1)
    assert row.ended_at == end and row.scheduled_at == start and row.live_map is None

    store.save_listing([listed(1, "live", None, (1, 1))])  # stale /matches page: never backwards
    assert store.frame("SELECT status FROM listed_matches")["status"][0] == "finished"
    assert store.save_listing([]) == 0


def test_due_series(store):
    store.save_series(make_series())  # 429135 stored finished with games
    store.save_listing([
        listed(1, "finished", NOW - timedelta(hours=1), (2, 0)),
        listed(2, "finished", NOW - timedelta(hours=5), (2, 1)),
        listed(3, "live", None, (1, 0)),
        listed(4, "upcoming", NOW + timedelta(hours=3)),
        listed(429135, "finished", NOW - timedelta(hours=2), (2, 0)),
    ])
    due = store.due_series()
    assert [d[0] for d in due] == [4, 1, 2, 3]  # upcoming roster first, recent results, live
    assert due[0][1] == "https://dltv.org/matches/4/a-vs-b"
    assert store.due_series(limit=1) == [due[0]]

    store.save_series(make_series(series_id=2, status="live"))  # stored live but listed finished
    assert 2 in [d[0] for d in store.due_series()]
    store.save_series(make_series(series_id=2, status="finished"))
    assert 2 not in [d[0] for d in store.due_series()]

    store.save_series(make_series(series_id=7, status="live"))  # stored live, not listed: refresh
    assert 7 in [d[0] for d in store.due_series()]

    # finished without games: rechecked while recent, done once it ended long ago
    store.save_series(make_series(series_id=1, status="finished", games=0))
    assert 1 in [d[0] for d in store.due_series()]
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE series SET ended_at = now() - interval '3 days' WHERE series_id = 1")
    assert 1 not in [d[0] for d in store.due_series()]

    # a game DLTV has no player lines for: fetched again every 6 hours for 3 days
    s5 = make_series(series_id=5)
    store.save_listing([listed(5, "finished", NOW - timedelta(hours=1), (2, 0))])
    store.save_series(replace(s5, games=(s5.games[0], replace(s5.games[1], players=()))))
    assert 5 not in [d[0] for d in store.due_series()]  # just fetched
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE series SET scraped_at = now() - interval '7 hours' WHERE series_id = 5")
    assert 5 in [d[0] for d in store.due_series()]
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE series SET ended_at = now() - interval '4 days' WHERE series_id = 5")
    assert 5 not in [d[0] for d in store.due_series()]


def test_failures_and_max_attempts(store):
    store.save_listing([listed(1, "finished", NOW, (2, 0)), listed(2, "finished", NOW, (2, 0))])
    for _ in range(3):
        store.mark_failure(1, "timeout")
    assert 1 in [d[0] for d in store.due_series(max_attempts=5)]
    assert [d[0] for d in store.due_series(max_attempts=3)] == [2]
    row = store.frame("SELECT attempts, last_error FROM scrape_status WHERE series_id = 1").iloc[0]
    assert row.attempts == 3 and row.last_error == "timeout"
    store.mark_success(1)
    assert 1 in [d[0] for d in store.due_series(max_attempts=3)]
    row = store.frame("SELECT attempts, last_error, succeeded_at FROM scrape_status WHERE series_id = 1").iloc[0]
    assert row.attempts == 0 and row.last_error is None and row.succeeded_at is not None


def test_save_ranking(store):
    day = date(2026, 12, 1)
    teams = [RankedTeam(1, "Team Falcons", "team-falcons", 5000, 9247, "sa"),
             RankedTeam(2, "Team A", "team-a", 4800, 5992),
             RankedTeam(3, "No Id", "no-id", 100)]
    assert store.save_ranking(teams, day) == 3
    assert store.save_ranking(teams[:2], day) == 2  # same day replaced, not appended
    store.save_ranking(teams, date(2026, 12, 2))
    r = store.frame("SELECT ranked_on, count(*) AS n FROM rankings GROUP BY 1 ORDER BY 1")
    assert list(r.n) == [2, 3]
    assert set(store.frame("SELECT team_id FROM teams")["team_id"]) == {9247, 5992}


def test_event_league_ids_and_column_added_to_an_older_schema(store):
    s = make_series()
    store.save_series(replace(s, event=replace(s.event, league_id=18866, league_ids=(18866, 20276))))
    row = store.frame("SELECT league_id, league_ids FROM events").iloc[0]
    assert row.league_id == 18866 and row.league_ids == [18866, 20276]
    store.save_series(s)  # a ref without the list keeps the stored one
    assert store.frame("SELECT league_ids FROM events")["league_ids"][0] == [18866, 20276]
    # a database made before the column existed gets it from init_schema (kept data intact)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("ALTER TABLE {s}.events DROP COLUMN league_ids"))
    store.init_schema()
    row = store.frame("SELECT league_id, league_ids FROM events").iloc[0]
    assert row.league_id == 20212 and row.league_ids is None


def test_save_event_team_and_state(store):
    ev = EventPage(6000, "DreamLeague Season 30", "dreamleague-season-30", tier=1,
                   start_date=date(2026, 12, 2), end_date=date(2026, 12, 13), prize_pool_usd=1000000,
                   teams=(Team(5992, "Team A", "team-a"), Team(None, "TBD")), series_ids=(429164, 429165))
    store.save_event(ev)
    store.save_event(ev)
    row = store.frame("SELECT * FROM events").iloc[0]
    assert row.event_id == 6000 and row.series_ids == [429164, 429165] and row.team_ids == [5992]

    store.save_series(make_series())  # event ref merges into the same row
    assert len(store.frame("SELECT * FROM events")) == 1

    page = TeamPage(Team(None, "Team A", "team-a", country="eu"),
                    roster=(Player(555, "newguy", "newguy", role=3),), recent_series_ids=(429135,))
    store.save_team(page)
    p = store.frame("SELECT team_id, role FROM players WHERE player_id = 555").iloc[0]
    assert p.team_id == 5992 and p.role == 3
    assert store.frame("SELECT recent_series_ids FROM teams WHERE team_id = 5992")["recent_series_ids"][0] == [429135]

    assert store.get_state("ranking_at") is None
    store.set_state("ranking_at", "2026-12-01T00:00:00+00:00")
    store.set_state("ranking_at", "2026-12-02T00:00:00+00:00")
    assert store.get_state("ranking_at") == "2026-12-02T00:00:00+00:00"


def test_history_backlog_does_not_starve_live_series(store):
    store.save_listing([
        listed(1, "finished", NOW - timedelta(days=60), (2, 0)),
        listed(2, "live", NOW),
        listed(3, "finished", NOW - timedelta(hours=1), (2, 0)),
    ])
    assert [sid for sid, url in store.due_series(limit=3)] == [3, 2, 1]


def test_connect_config(monkeypatch, tmp_path):
    from dota.store import ConfigError, connect_config

    for var in ("DOTA_DB_DSN", "HLTV_DB_DSN", "DB_HOST", "DB_NAME"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DOTA_DB_DSN", "host=x dbname=y")
    assert connect_config() == {"dsn": "host=x dbname=y"}
    ini = tmp_path / "dota.ini"
    ini.write_text("[postgresql]\nhost = h\ndbname = dota\n")
    assert connect_config(str(ini)) == {"dsn": "host=x dbname=y"}  # DOTA_DB_DSN wins
    monkeypatch.delenv("DOTA_DB_DSN")
    assert connect_config(str(ini)) == {"host": "h", "dbname": "dota"}
    with pytest.raises(FileNotFoundError):
        connect_config(str(tmp_path / "missing.ini"))
    (tmp_path / "other.ini").write_text("[mysql]\nhost = h\n")
    with pytest.raises(ValueError, match=r"\[postgresql\]"):
        connect_config(str(tmp_path / "other.ini"))
    # the HLTV scraper's settings are never a fallback: Dota keeps its own database
    monkeypatch.setenv("HLTV_DB_DSN", "host=z")
    monkeypatch.setenv("DB_HOST", "hltv-host")
    monkeypatch.setenv("DB_NAME", "hltv")
    with pytest.raises(ConfigError, match="DOTA_DB_DSN") as e:
        connect_config()
    assert isinstance(e.value, RuntimeError)
    assert "never uses the HLTV database settings" in str(e.value)


def test_given_up_series_are_retried_once_a_day_while_recent(store):
    store.save_listing([listed(1, "finished", NOW, (2, 0))])
    for _ in range(5):
        store.mark_failure(1, "KeyError: page")
    assert 1 not in [d[0] for d in store.due_series(max_attempts=5)]
    with store.con, store.con.cursor() as cur:  # the last try was more than a day ago
        cur.execute("UPDATE scrape_status SET last_attempt_at = now() - interval '25 hours'")
    assert 1 in [d[0] for d in store.due_series(max_attempts=5)]
    store.mark_failure(1, "KeyError: page")  # the daily try failed again: wait another day
    assert 1 not in [d[0] for d in store.due_series(max_attempts=5)]
    with store.con, store.con.cursor() as cur:  # too old: no longer retried at all
        cur.execute("UPDATE scrape_status SET last_attempt_at = now() - interval '25 hours'")
        cur.execute("UPDATE listed_matches SET ended_at = now() - interval '15 days',"
                    " last_seen = now() - interval '15 days'")
    assert 1 not in [d[0] for d in store.due_series(max_attempts=5)]


def test_prune_raw_pages_keeps_recent_pages_only(store):
    store.save_series(make_series(1), html="<html>one</html>")
    store.save_series(make_series(2), html="<html>two</html>")
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE raw_pages SET fetched_at = now() - interval '31 days' WHERE series_id = 1")
    assert store.prune_raw_pages() == 1
    assert store.frame("SELECT series_id FROM raw_pages")["series_id"].tolist() == [2]
    assert store.frame("SELECT count(*) AS n FROM series")["n"][0] == 2  # parsed data stays


def test_upcoming_rosters_are_due_and_snapshots_are_append_only(store):
    store.save_listing([listed(800, 'upcoming', NOW + timedelta(hours=4)),
                        listed(801, 'upcoming', NOW + timedelta(days=3))])
    assert [sid for sid, _ in store.due_series()] == [800]
    original = make_series(series_id=800, status='upcoming', games=0)
    store.save_series(original)
    store.save_series(original)
    assert store.frame('SELECT count(*) AS n FROM prematch_snapshots').iloc[0]['n'] == 1
    assert 800 not in [sid for sid, _ in store.due_series()]
    changed = replace(original, players=tuple([replace(original.players[0], nickname='new-name'), *original.players[1:]]))
    store.save_series(changed)
    assert store.frame('SELECT count(*) AS n FROM prematch_snapshots').iloc[0]['n'] == 2
    store.save_series(make_series(series_id=800, status='finished'))
    assert store.frame('SELECT count(*) AS n FROM prematch_snapshots').iloc[0]['n'] == 2
# --- model data: first-seen times and snapshots ---------------------------------------------


def _seen(store, table, key):
    return dict(store.frame(f"SELECT {key}, first_seen_at FROM {table}").itertuples(index=False, name=None))


def test_first_seen_at_survives_resaves(store):
    s = make_series(games=2)
    store.save_series(replace(s, status="live", games=s.games[:1]))
    with store.con, store.con.cursor() as cur:  # pretend that was a while ago
        for t in ("series", "games", "game_players"):
            cur.execute(f"UPDATE {t} SET first_seen_at = first_seen_at - interval '2 hours'")
    series_seen = _seen(store, "series", "series_id")
    game_seen = _seen(store, "games", "map_id")
    player_seen = _seen(store, "game_players", "map_id * 1000 + slot")
    assert all(t is not None for t in [*series_seen.values(), *game_seen.values(), *player_seen.values()])

    store.save_series(s)  # finished now, with map 2: children replaced
    assert _seen(store, "series", "series_id") == series_seen
    games = _seen(store, "games", "map_id")
    g1, g2 = (g.map_id for g in s.games)
    assert games[g1] == game_seen[g1] and games[g2] > game_seen[g1] + timedelta(hours=1)
    players = _seen(store, "game_players", "map_id * 1000 + slot")
    assert all(players[k] == v for k, v in player_seen.items())
    assert all(players[g2 * 1000 + slot] > game_seen[g1] + timedelta(hours=1) for slot in range(1, 11))

    # a player line is the same line when DLTV moved it to another slot (keyed by player id)
    g = s.games[0]
    swapped = replace(g, players=(g.players[1], g.players[0], *g.players[2:]))
    store.save_series(replace(s, games=(swapped, s.games[1])))
    by_player = dict(store.frame("SELECT player_id, first_seen_at FROM game_players WHERE map_id = %s",
                                 (g1,)).itertuples(index=False, name=None))
    assert by_player[100] == player_seen[g1 * 1000 + 1] and by_player[101] == player_seen[g1 * 1000 + 2]

    # rows stored before the column existed stay unknown (NULL), also across re-saves
    with store.con, store.con.cursor() as cur:
        for t in ("series", "games", "game_players"):
            cur.execute(f"UPDATE {t} SET first_seen_at = NULL")
    store.save_series(s)
    for t in ("series", "games", "game_players"):
        assert store.frame(f"SELECT count(first_seen_at) AS n FROM {t}")["n"][0] == 0, t


def test_lineup_snapshots_only_for_new_lineups(store):
    s = make_series()
    store.save_series(s)
    store.save_series(s)
    snaps = store.frame("SELECT lineup, lineup_hash FROM series_lineup_snapshots")
    assert len(snaps) == 1
    assert snaps["lineup"][0][0] == {"player_id": 100, "nickname": "p0", "team_id": 5992, "role": 1,
                                     "stand_in": False}
    stand_in = replace(s.players[4], player_id=999, nickname="sub", stand_in=True)
    store.save_series(replace(s, players=(*s.players[:4], stand_in, *s.players[5:])))
    store.save_series(s)  # back to the first lineup: already known
    lineups = store.frame("SELECT lineup FROM series_lineup_snapshots ORDER BY observed_at")["lineup"]
    assert len(lineups) == 2 and {"player_id": 999, "nickname": "sub", "team_id": 5992, "role": 5,
                                  "stand_in": True} in lineups[1]
    # the same lineup listed in another order is not a new lineup
    store.save_series(replace(s, players=tuple(reversed(s.players))))
    assert len(store.frame("SELECT 1 FROM series_lineup_snapshots WHERE series_id = %s", (s.series_id,))) == 2
    store.save_series(replace(make_series(2), players=()))  # no lineup on the page: nothing stored
    assert store.frame("SELECT count(*) AS n FROM series_lineup_snapshots WHERE series_id = 2")["n"][0] == 0


def test_odds_snapshots_append_on_change_only(store):
    s = make_series()
    store.save_series(s)
    store.save_series(s)
    snaps = lambda: store.frame("SELECT platform_id, market_code, odds1, odds2, draw "  # noqa: E731
                                "FROM odds_snapshots ORDER BY observed_at, platform_id")
    assert len(snaps()) == 2
    assert [float(x) for x in snaps().iloc[0][["odds1", "odds2"]]] == [1.54, 2.222]
    moved = (Odds(9, 0, "Match Winner", 1.6, 2.1), s.odds[1], Odds(3, 0, "Match Winner", None, None))
    store.save_series(replace(s, odds=moved))
    store.save_series(replace(s, odds=moved))
    rows = snaps()
    assert len(rows) == 4  # the moved price and the new market (no prices yet), once each
    assert [float(x) for x in rows[rows.platform_id == 9].odds1] == [1.54, 1.6]
    assert rows[rows.platform_id == 3].odds1.isna().all()
    store.save_series(s)  # back to the first price: a change again
    assert len(snaps()) == 5
    assert len(store.frame("SELECT * FROM odds")) == 2  # the current table is still replaced


def test_model_tables_added_to_an_older_schema(store):
    store.save_series(make_series())
    # a database from before these columns and tables
    with store.con, store.con.cursor() as cur:
        for t in ("series", "games", "game_players"):
            cur.execute(store._q(f"ALTER TABLE {{s}}.{t} DROP COLUMN first_seen_at"))
        for t in ("game_meta", "game_player_lanes", "opendota_status", "series_lineup_snapshots",
                  "prop_line_snapshots", "odds_snapshots"):
            cur.execute(store._q(f"DROP TABLE {{s}}.{t}"))
    store.init_schema()
    store.init_schema()
    for t in ("series", "games", "game_players"):  # old rows: unknown, never back-filled
        assert store.frame(f"SELECT count(*) AS n, count(first_seen_at) AS seen FROM {t}").iloc[0].tolist()[1] == 0
    store.save_series(make_series(2))
    assert store.frame("SELECT count(first_seen_at) AS n FROM series")["n"][0] == 1  # new rows get it
    assert store.frame("SELECT count(first_seen_at) AS n FROM game_players")["n"][0] == 20
    assert len(store.frame("SELECT * FROM series_lineup_snapshots")) == 1
    assert store.opendota_due() and len(store.frame("SELECT * FROM game_meta")) == 0


def test_one_player_on_two_lines_of_a_game_keeps_no_player_link(store):
    """DLTV credited iLTW in two slots of every game of series 428702 (2026-11-10): which line is
    his cannot be told, so neither line keeps the link (stats stay), and older rows are repaired."""
    s = make_series(428702, games=1)
    g = s.games[0]
    players = list(g.players)
    players[4] = replace(players[4], player_id=players[1].player_id, hero="Alchemist")
    store.save_series(replace(s, games=(replace(g, players=tuple(players)),)))
    rows = store.frame("SELECT slot, player_id, hero FROM game_players ORDER BY slot")
    assert rows["player_id"].isna().tolist() == [False, True, False, False, True] + [False] * 5
    assert rows["hero"][4] == "Alchemist" and len(rows) == 10  # the stats stay
    # a row stored before the rule (written directly) is repaired by init_schema
    with store.con, store.con.cursor() as cur:
        cur.execute("UPDATE game_players SET player_id = 101 WHERE slot IN (2, 5)")
    store.init_schema()
    assert store.frame("SELECT count(*) AS n FROM game_players WHERE player_id = 101")["n"][0] == 0


def test_connect_waits_out_a_full_connection_limit(monkeypatch):
    """2026-12-03 04:22 UTC: one refused connection ("too many connections for role") failed
    the whole Dota scan; the store now waits and tries again, like the HLTV scraper."""
    import psycopg2

    from dota import store as store_mod

    calls, sleeps = [], []

    def fake_connect(**config):
        calls.append(config)
        if len(calls) < 3:
            raise psycopg2.OperationalError('FATAL:  too many connections for role "dota_writer"')
        return "connection"

    monkeypatch.setattr(store_mod.psycopg2, "connect", fake_connect)
    monkeypatch.setattr(store_mod.time, "sleep", sleeps.append)
    assert store_mod.DotaStore._connect({"dsn": "host=x"}, (1, 2, 3)) == "connection"
    assert len(calls) == 3 and sleeps == [1, 2]

    calls.clear()
    monkeypatch.setattr(store_mod.psycopg2, "connect",
                        lambda **c: (_ for _ in ()).throw(psycopg2.OperationalError("down")))
    with pytest.raises(psycopg2.OperationalError):
        store_mod.DotaStore._connect({"dsn": "host=x"}, (1,))


def test_a_connection_the_server_closed_is_replaced_before_the_next_write(store):
    """2026-12-04: the scan's connection was closed during a browser cool-down and the next
    mark_failure ended the whole cycle with "connection already closed"."""
    assert store.ensure_open() is False  # a healthy connection is kept
    old = store.con
    store.con.close()  # what the collector sees after the server dropped it
    assert store.ensure_open() is True and store.con is not old
    store.mark_failure(424242, "PageGone: HTTP 404")  # writes work again, in the store's own schema
    assert store.frame("SELECT attempts FROM scrape_status WHERE series_id = 424242")["attempts"][0] == 1
    assert store.frame("SHOW TIME ZONE").iloc[0, 0] == "UTC"
    assert store.frame("SELECT current_schema() AS s")["s"][0] == store.schema



def test_a_removed_page_is_given_up_at_once_and_counts_on_from_there(store):
    store.mark_failure(7, "timeout")
    store.mark_failure(7, "PageGone: HTTP 404", 5)   # removed by DLTV: straight to --max-attempts
    store.mark_failure(8, "PageGone: HTTP 404", 5)   # also on a first try
    store.mark_failure(8, "PageGone: HTTP 404", 5)   # the daily look: counts on, never back down
    rows = store.frame("SELECT series_id, attempts FROM scrape_status WHERE series_id IN (7, 8) ORDER BY 1")
    assert list(rows.itertuples(index=False, name=None)) == [(7, 5), (8, 6)]
