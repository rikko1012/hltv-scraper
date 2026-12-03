"""dota.health and the check / export commands, against a throwaway schema in real Postgres."""

import csv
import os
import uuid
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from dota import collector, health
from dota.models import DraftAction, RankedTeam
from dota.store import LISTING_STATE_KEY, UPDATE_OK_STATE_KEY
from test_dota_store import listed, make_series

UTC = timezone.utc


@pytest.fixture
def store():
    dsn = os.environ.get("HLTV_TEST_DSN")
    if not dsn:
        pytest.skip("set HLTV_TEST_DSN to run database tests")
    from dota.store import DotaStore

    schema = f"dota_test_{uuid.uuid4().hex[:8]}"
    s = DotaStore({"dsn": dsn}, schema=schema)
    s.init_schema()
    yield s
    s.con.rollback()
    with s.con, s.con.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")
    s.close()


def by_check(report):
    return {r["check"]: r for r in report}


def bad(report):
    return {r["check"]: r["count"] for r in report if not r["ok"]}


def healthy(store, now):
    """A store as a good cycle leaves it: listing, one stored series, a fresh ranking."""
    store.save_listing([listed(1, "finished", now - timedelta(hours=1), (2, 0)),
                        listed(2, "upcoming", now + timedelta(hours=2))])
    store.save_series(make_series(1))
    store.mark_success(1)
    store.save_ranking([RankedTeam(1, "Team A", "team-a", 1000, 5992, "eu")], now.date())
    store.set_state(UPDATE_OK_STATE_KEY, now.isoformat())
    store.set_state(LISTING_STATE_KEY, now.isoformat())


EXPECTED_CHECKS = {"stale_update", "stale_listing", "failed_series", "given_up_series", "due_backlog",
                   "game_player_count", "duplicate_player_lines", "games_without_stats", "zero_game_series", "draft_null_hero", "stale_ranking",
                   "stuck_upcoming", "history_stalled", "opendota_stalled", "backfill_stalled"}


def test_history_stalled_after_a_day_of_failures(store):
    from dota.history import ERROR_SINCE_KEY

    now = datetime.now(UTC)
    healthy(store, now)
    store.set_state(ERROR_SINCE_KEY, (now - timedelta(hours=3)).isoformat())
    assert bad(health.health_check(store, now=now)) == {}
    store.set_state(ERROR_SINCE_KEY, (now - timedelta(hours=25)).isoformat())
    report = health.health_check(store, now=now)
    assert bad(report) == {"history_stalled": 1}
    assert by_check(report)["history_stalled"]["severity"] == "warning"
    store.set_state(ERROR_SINCE_KEY, "")  # cleared by the next clean history step
    assert bad(health.health_check(store, now=now)) == {}


def test_empty_store_reports_no_successful_update(store):
    report = health.health_check(store)
    assert {r["check"] for r in report} == EXPECTED_CHECKS
    assert all(set(r) == {"severity", "check", "count", "ok", "description"} for r in report)
    assert all(r["severity"] in ("error", "warning") for r in report)
    assert bad(report) == {"stale_update": 1, "stale_listing": 1, "stale_ranking": 1}
    checks = by_check(report)
    assert checks["stale_update"]["severity"] == "error" and "never" in checks["stale_update"]["description"]
    assert checks["stale_ranking"]["severity"] == "warning"
    assert health.failed(report, health.ERROR)


def test_healthy_store_passes_everything(store):
    now = datetime.now(UTC)
    healthy(store, now)
    report = health.health_check(store)
    assert bad(report) == {}
    assert health.summary_line(report) == f"All {len(EXPECTED_CHECKS)} checks passed."
    assert not health.failed(report)


def test_stale_cycle_and_listing_are_errors(store):
    now = datetime.now(UTC)
    healthy(store, now)
    later = now + timedelta(hours=7)
    report = health.health_check(store, stale_hours=6, now=later)
    # the listing rows were seen "now", 7 hours before "later"; the ranking is still fresh
    assert bad(report) == {"stale_update": 1, "stale_listing": 1}
    assert not bad(health.health_check(store, stale_hours=8, now=later))
    # the listing check also trusts listed_matches.last_seen when the state key is missing
    store.set_state(LISTING_STATE_KEY, None)
    assert "stale_listing" not in bad(health.health_check(store, now=now))


def test_every_problem_is_counted(store):
    now = datetime.now(UTC)
    healthy(store, now)
    # given up: listed finished, failed 5 times, never stored
    store.save_listing([listed(10, "finished", now - timedelta(hours=5), (2, 1)),
                        listed(11, "finished", now - timedelta(hours=5), (2, 1)),
                        listed(12, "upcoming", now - timedelta(hours=13)),
                        listed(13, "upcoming", now - timedelta(hours=11))])
    for _ in range(5):
        store.mark_failure(10, "KeyError: page")
    store.mark_failure(11, "KeyError: page")  # one failure: still retried, not an error
    # a game with 9 player lines and a draft action without a hero
    s = make_series(20, games=1)
    g = s.games[0]
    draft = g.draft[:-1] + (DraftAction(24, 7797, "dire", "pick", None, None),)
    store.save_series(replace(s, games=(replace(g, players=g.players[:9], draft=draft),)))
    # finished without games: fine for 2 days, then a warning
    old = make_series(30, games=0)
    store.save_series(replace(old, ended_at=now - timedelta(days=3), started_at=now - timedelta(days=3, hours=2)))
    store.save_series(replace(make_series(31, games=0), ended_at=now - timedelta(hours=5)))
    # an old ranking only
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.rankings SET ranked_on = %s"), (now.date() - timedelta(days=9),))
    report = health.health_check(store, now=now, backlog_limit=0)
    # Due: 11 plus the upcoming roster in healthy(); 10 is past max attempts.
    assert bad(report) == {"failed_series": 1, "given_up_series": 1, "game_player_count": 1,
                           "draft_null_hero": 1, "zero_game_series": 1, "stale_ranking": 1,
                           "stuck_upcoming": 1, "due_backlog": 2}
    assert by_check(report)["due_backlog"]["severity"] == "warning"
    assert by_check(report)["failed_series"]["severity"] == "error"
    assert by_check(health.health_check(store, now=now))["due_backlog"]["ok"]  # default limit 50
    assert by_check(report)["given_up_series"]["severity"] == "warning"
    assert health.summary_line(report) == f"2 errors, 6 warnings out of {len(EXPECTED_CHECKS)} checks."
    assert health.recent_failures(store) == [(10, 5, "KeyError: page")]
    assert "failed_series" not in bad(health.health_check(store, max_attempts=6, now=now))
    md = health.markdown(report, health.recent_failures(store))
    assert md.startswith("# Dota collector health\n")
    assert "| ❌ | `failed_series` | 1 |" in md and "| ✅ | `stale_update` | 0 |" in md
    assert "[10](https://dltv.org/matches/10) | 5 | KeyError: page" in md
    assert "2 errors, 6 warnings" in md
    table = health.text_table(report)
    assert table.splitlines()[0].split()[:3] == ["status", "check", "count"]
    assert "error" in table and "warning" in table


def test_cli_check_and_export(store, monkeypatch, tmp_path, capsys):
    from contextlib import nullcontext

    monkeypatch.setattr(collector, "_store", lambda args: nullcontext(store))
    md = tmp_path / "out" / "health.md"
    assert collector.main(["check", "--markdown", str(md)]) == 1  # nothing ever ran
    out = capsys.readouterr().out
    assert "stale_update" in out and "errors" in out
    text = md.read_text()
    assert text.startswith("# Dota collector health") and "| ❌ | `stale_update` |" in text

    now = datetime.now(UTC)
    healthy(store, now)
    store.save_listing([listed(3, "live", now - timedelta(minutes=30), (1, 0))])
    assert collector.main(["check", "--markdown", str(md)]) == 0
    assert f"All {len(EXPECTED_CHECKS)} checks passed." in md.read_text()
    # warnings alone do not fail the check
    store.save_listing([listed(12, "upcoming", now - timedelta(hours=13))])
    assert collector.main(["check"]) == 0
    capsys.readouterr()

    csv_dir = tmp_path / "csv"
    assert collector.main(["export", "--out", str(csv_dir)]) == 0
    assert sorted(p.name for p in csv_dir.iterdir()) == sorted(collector.EXPORTS)

    def rows(name):
        with open(csv_dir / name, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    upcoming = rows("upcoming.csv")
    assert [r["series_id"] for r in upcoming] == ["3", "12", "2"]  # live first, then by time
    assert [r["status"] for r in upcoming] == ["live", "upcoming", "upcoming"]
    assert [r["series_id"] for r in rows("results.csv")] == ["1"]
    assert rows("series.csv")[0]["team1_name"] == "Team A"
    assert len(rows("games.csv")) == 2
    players = rows("game_players.csv")
    assert len(players) == 20 and players[0]["items"] == "Blink Dagger|BKB"
    assert len(rows("draft.csv")) == 48
    ranking = rows("ranking.csv")
    assert [(r["rank"], r["name"], r["ranked_on"]) for r in ranking] == [("1", "Team A", str(now.date()))]


def test_export_of_an_empty_store_writes_headers(store, tmp_path):
    counts = collector.export(store, tmp_path)
    assert counts == {name: 0 for name in collector.EXPORTS}
    assert (tmp_path / "ranking.csv").read_text().strip() == "ranked_on,rank,name,slug,points,team_id,country"


def test_update_cycle_makes_the_check_pass(store):
    """The real cycle (fixture pages) records the state the check reads."""
    from test_dota_collector import factory_for, site

    collector.update(store, factory_for(site()), pages=3, retries=0, retry_wait=0, max_attempts=1,
                     now=datetime(2026, 12, 1, 20, 0, tzinfo=UTC))
    report = by_check(health.health_check(store, max_attempts=1, now=datetime.now(UTC)))
    assert report["stale_update"]["ok"] and report["stale_listing"]["ok"]
    assert report["game_player_count"]["ok"]
    assert date.fromisoformat(store.get_state(UPDATE_OK_STATE_KEY)[:10]) == datetime.now(UTC).date()


def test_a_series_given_up_long_ago_is_no_longer_an_error(store):
    """One dead page must not keep `check` (and the dotahealth alert) failing forever."""
    now = datetime.now(UTC)
    healthy(store, now)
    store.save_listing([listed(10, "finished", now - timedelta(days=3), (2, 1))])
    for _ in range(5):
        store.mark_failure(10, "KeyError: page")
    assert bad(health.health_check(store, now=now)) == {"failed_series": 1, "given_up_series": 1}
    # a day later: still listed as given up, but only a warning - `check` exits 0 again
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.scrape_status SET last_attempt_at = %s"), (now - timedelta(hours=25),))
    report = health.health_check(store, now=now)
    assert bad(report) == {"given_up_series": 1}
    assert not health.failed(report, health.ERROR)
    # the daily retry failed again (attempts past the limit): still only a warning
    store.mark_failure(10, "KeyError: page")
    assert bad(health.health_check(store, now=datetime.now(UTC))) == {"given_up_series": 1}


def test_game_without_player_lines_is_a_late_warning_not_an_error(store):
    """DLTV sometimes never parses a game's scoreboard (series 429159 game 2, 2026-12-01): its
    map_results are empty, so the game is stored without player lines. That is the source, not
    a fault: no error, and a warning only once the recheck window has passed."""
    now = datetime.now(UTC)
    healthy(store, now)
    s = make_series(40, games=2)
    g1, g2 = s.games
    store.save_series(replace(s, games=(g1, replace(g2, players=()))))
    report = by_check(health.health_check(store, now=now))
    assert report["game_player_count"]["ok"] and report["games_without_stats"]["ok"]
    assert report["games_without_stats"]["severity"] == "warning"
    later = by_check(health.health_check(store, now=now + timedelta(days=4)))
    assert later["game_player_count"]["ok"]
    assert not later["games_without_stats"]["ok"] and later["games_without_stats"]["count"] == 1
