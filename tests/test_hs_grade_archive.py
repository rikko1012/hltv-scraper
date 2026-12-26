"""Retain only exact previously published historical headshot settlements."""
from contextlib import nullcontext
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from hltv_scraper import cli, hs_fixtures
from hltv_scraper.props.confirmed import REVIEWED_KICKOFFS
from hltv_scraper.props.grade import grade, load_archived_headshots
from test_hs_grade_safety import board, line, NOW, unconfirmed


DAY = date(2026, 11, 15)
NY = ZoneInfo("America/New_York")


def history(**kwargs):
    fields = dict(start_time=f"{DAY} 12:00", seen_at=f"{DAY} 15:11", odds_type="standard")
    return pd.DataFrame([line(**{**fields, **kwargs})])


def records(**kwargs):
    record = dict(book="underdog", line_id="1", player="nick1", team="Falcons", opponent="Spirit",
                  market="headshots", maps="1-2", line=Decimal("10.0"), odds_type="standard",
                  start_utc=pd.Timestamp(f"{DAY} 17:00Z"), status="graded", result="lower",
                  actual=Decimal("6"), map_values="3+3", matchid=1, hltv_date=DAY)
    return pd.DataFrame([{**record, **kwargs}])


def meetings():
    return pd.concat([board(), board(2, 7)], ignore_index=True).assign(date=DAY)


def replay(previous, **kwargs):
    return grade(history(**kwargs), meetings(), now=NOW, tz=NY, archived_headshots=previous).iloc[0]


def test_retain_the_exact_publication_only_for_unresolved_historical_offers():
    unconfirmed(replay(None))
    unconfirmed(replay(pd.DataFrame()))
    r = replay(records())
    assert (r.status, r.matchid, r.actual, r.map_values, r.result) == ("graded", 1, 6, "3+3", "lower")
    assert "previously published" in r.note
    old_void = records(status="void", actual=None, result="", map_values="", player="absent")
    void = replay(old_void, player="absent")
    assert void.status == "void" and void.matchid == 1 and pd.isna(void.actual) and not void.map_values
    unconfirmed(replay(records(player="unknown"), player="absent"))
    unconfirmed(replay(pd.concat([records(), records(matchid=2)])))
    unconfirmed(grade(history(), meetings(), now=pd.Timestamp("2026-11-01 00:00Z"),
                      tz=NY, archived_headshots=records()).iloc[0])


@pytest.mark.parametrize("alter", [
    dict(book="prizepicks"), dict(line_id="01"), dict(start_utc=pd.Timestamp("2026-11-15 17:01Z")),
    dict(player="NICK1"), dict(team="Team Falcons"), dict(opponent="Team Spirit"),
    dict(market="kills"), dict(maps="1-3"), dict(line=9.5), dict(odds_type="alt"),
    dict(status="pending"), dict(status="no_match"), dict(status="void"), dict(result="higher"),
    dict(matchid=None), dict(hltv_date=date(2026, 11, 19)), dict(actual=5),
    dict(map_values="6"), dict(map_values="2+2+2"), dict(map_values="-1+7"),
])
def test_no_reuse_across_identity_or_result_changes(alter):
    unconfirmed(replay(records(**alter)))


@pytest.mark.parametrize("day", [date(2026, 10, 1), date(2026, 12, 1), date(2026, 12, 25)])
def test_current_and_out_of_scope_rows_never_use_archive_evidence(day):
    start = pd.Timestamp(f"{day} 12:00", tz=NY).tz_convert("UTC")
    old = records(start_utc=start, hltv_date=day)
    offer = history(start_time=f"{day} 12:00", seen_at=f"{day} 10:00")
    unconfirmed(grade(offer, meetings().assign(date=day), now=NOW, tz=NY, archived_headshots=old).iloc[0])


def test_verified_new_result_wins_and_unrelated_incomplete_match_is_not_replaced():
    s = board(2, 7).assign(date=DAY)
    r = grade(history(), s, now=NOW, tz=NY, archived_headshots=records()).iloc[0]
    assert (r.status, r.matchid, r.actual) == ("graded", 2, 14)
    unconfirmed(grade(history(), s.drop(19), now=NOW, tz=NY, archived_headshots=records()).iloc[0])


def test_archived_rematch_never_beats_a_different_verified_kickoff(monkeypatch):
    monkeypatch.setitem(REVIEWED_KICKOFFS, 1, (pd.Timestamp(f"{DAY} 13:00Z"), (101, 202)))
    monkeypatch.setitem(REVIEWED_KICKOFFS, 2, (pd.Timestamp(f"{DAY} 17:00Z"), (101, 202)))
    r = replay(records())
    assert r.matchid == 2 and r.actual == 14
    incomplete = board().assign(date=DAY)
    unconfirmed(grade(history(), incomplete, now=NOW, tz=NY, archived_headshots=records()).iloc[0])
    # The book's 17:10 start matches neither meeting. Exact archive retention
    # remains possible, but there is no new grade when that archive is absent.
    changed = dict(start_time=f"{DAY} 12:10")
    unconfirmed(replay(None, **changed))
    assert replay(records(start_utc=pd.Timestamp(f"{DAY} 17:10Z")), **changed).actual == 6


def test_cli_reads_archive_before_publication(monkeypatch, tmp_path):
    calls = []
    def frame(sql, params):
        if "FROM prop_grades" in sql:
            calls.append("archive")
            assert params["end"] == pd.Timestamp("2026-12-01 00:00Z")
            return records()
        calls.append("stats")
        return meetings()

    db = SimpleNamespace(init_schema=lambda: None, frame=frame)
    monkeypatch.setattr(cli, "_db", lambda args: nullcontext(db))
    monkeypatch.setattr(hs_fixtures, "confirmed_walkovers", lambda db: {})
    path, dest = tmp_path / "history.csv", tmp_path / "graded.new.csv"
    history().to_csv(path, index=False)
    assert cli.cmd_grade(SimpleNamespace(history=str(path), output=str(dest), tz="America/New_York")) == 0
    assert calls == ["archive", "stats"]
    stored = pd.read_csv(dest).iloc[0]
    assert (stored.status, stored.actual, stored.matchid) == ("graded", 6, 1)


def test_archive_query_is_limited_to_settled_headshots_in_the_original_period(db):
    from test_hs_scoreboard import MID, seed
    seed(db)
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE match_overview SET date=%s WHERE matchid=%s", (DAY, MID))
        c.executemany("""INSERT INTO prop_grades
            (book,line_id,start_time,player,team,opponent,market,maps,line,odds_type,status,
             result,actual,map_values,matchid)
            VALUES ('underdog',%s,%s,'nick1','Falcons','Spirit',%s,'1-2',10,'standard',%s,'lower',6,'3+3',%s)""",
            [(str(i), stamp, market, status, MID) for i, (stamp, market, status) in enumerate([
                ("2026-11-15 17:00Z", "headshots", "graded"),
                ("2026-11-15 17:00Z", "headshots", "pending"),
                ("2026-11-15 17:00Z", "kills", "graded"),
                ("2026-12-01 00:00Z", "headshots", "graded"),
                ("2026-10-01 23:59Z", "headshots", "graded")], 1)])
    archive = load_archived_headshots(db)
    assert archive.line_id.tolist() == ["1"]
    assert replay(archive).actual == 6
