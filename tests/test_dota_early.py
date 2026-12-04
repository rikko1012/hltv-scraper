"""Early-game numbers (10-minute gold lead and kills) from DLTV's per-game charts: the parser
against the real fixture pages, edge cases, storage, the schema upgrade, early-refill and the
health warning. Expected values were worked out by hand from the fixtures' map_charts JSON."""

import os
import uuid
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from dota import collector, dltv, early, health
from test_dota_store import make_series

FIXTURES = Path(__file__).parent / "fixtures" / "dota"
UTC = timezone.utc

# map_id -> (radiant_gold_lead_10, radiant_kills_10, dire_kills_10)
EXPECTED = {
    # match_finished.html
    1082660537: (974, 11, 9),      # last point <= 10:00 is 9:33
    1082660538: (None, None, None),  # gap 8:25 -> 10:03: no point between 9:00 and 10:00
    1082660539: (-3894, 5, 9),     # 9:46; keys unsorted ("3:09" comes before "2:00")
    # match_finished2.html (two aborted maps in between are not games)
    1082660529: (424, 9, 5),       # 9:55; "0:00" holds a dire kill before the horn
    1082660530: (483, 5, 5),       # 9:52
    1082660533: (1043, 8, 4),      # 9:27
}


def page(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def early_of(series):
    return {g.map_id: (g.radiant_gold_lead_10, g.radiant_kills_10, g.dire_kills_10) for g in series.games}


def test_fixture_pages():
    got = early_of(dltv.parse_series(page("match_finished.html")))
    got.update(early_of(dltv.parse_series(page("match_finished2.html"))))
    assert got == EXPECTED


def chart(gold=None, kills=None):
    charts = []
    if gold is not None:
        charts.append({"type": "gold", "data": gold})
    if kills is not None:
        charts.append({"type": "kills", "data": kills})
    return {"id": 1, "map_charts": charts}


def k(r, d):
    return {"r": r, "d": d}


def test_unsorted_keys_take_the_last_point_by_clock():
    m = chart(gold={"9:50": 700, "0:00": 0, "10:40": 9999, "5:00": -300, "9:10": 100},
              kills={"10:40": k(5, 5), "9:50": k(1, 0), "0:00": k(0, 1), "9:10": k(2, 0), "5:00": k(1, 1)})
    assert dltv.early_game(m) == (700, 4, 2)


def test_point_at_exactly_ten_and_nine_minutes():
    assert dltv.early_game(chart({"0:00": 0, "10:00": 250}, {"0:00": k(0, 0), "10:00": k(3, 1)})) == (250, 3, 1)
    assert dltv.early_game(chart({"0:00": 0, "9:00": -40}, {"0:00": k(0, 0), "9:00": k(0, 2)})) == (-40, 0, 2)
    # 8:59 is too early, even when later points exist
    assert dltv.early_game(chart({"8:59": 1, "10:01": 2}, {"8:59": k(1, 1), "10:01": k(1, 1)})) == (None, None, None)


def test_missing_or_short_charts():
    assert dltv.early_game({"id": 1}) == (None, None, None)
    assert dltv.early_game({"id": 1, "map_charts": None}) == (None, None, None)
    assert dltv.early_game(chart({"0:00": 0}, {"0:00": k(0, 0)})) == (None, None, None)  # never started
    assert dltv.early_game(chart({"0:00": 0, "8:30": 900}, {"0:00": k(0, 0), "8:30": k(4, 2)})) == (None, None, None)
    # one chart missing: the other still counts
    assert dltv.early_game(chart(gold={"9:30": 120})) == (120, None, None)
    assert dltv.early_game(chart(kills={"9:30": k(1, 2)})) == (None, 1, 2)
    # a kills point without a number makes the kills unknown, not zero
    assert dltv.early_game(chart(kills={"9:30": {"r": 1}})) == (None, None, None)


def test_odd_label_formats():
    m = chart(gold={"0:00:00": 0, "0:09:40": 333, "1:02:00": 5}, kills={"0:00:00": k(1, 0), "0:09:40": k(2, 2)})
    assert dltv.early_game(m) == (333, 3, 2)
    # a negative (pre-horn) label is counted; a label that is no clock time makes the chart unusable
    assert dltv.early_game(chart(kills={"-0:30": k(1, 0), "9:30": k(0, 1)})) == (None, 1, 1)
    assert dltv.early_game(chart(gold={"9:30": 5, "later": 7})) == (None, None, None)
    # a list of pairs instead of an object
    assert dltv.early_game(chart(gold=[["0:00", 0], ["9:45", -1200]])) == (-1200, None, None)


def test_falls_back_to_the_map_finished_module():
    finished = {"map_id": 1, "gold_labels": ["0:00", "9:41", "3:00"], "gold_values": [0, -800, 50],
                "kills_radiant": [0, 1, 2], "kills_dire": [1, 0, 3]}
    assert dltv.early_game({"id": 1}, finished) == (-800, 3, 4)
    # the chart wins when it has data; an unusable chart falls back
    assert dltv.early_game(chart({"9:30": 10}, {"9:30": k(0, 0)}), finished) == (10, 0, 0)
    assert dltv.early_game(chart({"0:00": 0}, {"0:00": k(0, 0)}), finished) == (-800, 3, 4)
    # mismatched lengths: unusable
    assert dltv.early_game({"id": 1}, {**finished, "kills_dire": [1]}) == (-800, None, None)


def test_fixture_module_fallback_matches_the_charts():
    html = page("match_finished.html")
    soup = dltv._soup(html)
    mods = dltv._modules(soup)
    finished = {d["map_id"]: d for d in mods["map-finished"]}
    for m in mods["match-page"][0]["series_item"]["maps"]:
        if m["id"] in EXPECTED:
            assert dltv.early_game({"id": m["id"]}, finished[m["id"]]) == EXPECTED[m["id"]]


# --------------------------------------------------------------------------- database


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


def stored_early(store):
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("SELECT map_id, radiant_gold_lead_10, radiant_kills_10, dire_kills_10 FROM {s}.games"))
        return {r[0]: tuple(r[1:]) for r in cur.fetchall()}


def columns(store):
    with store.con, store.con.cursor() as cur:
        cur.execute("""SELECT column_name, data_type FROM information_schema.columns
                       WHERE table_schema = %s AND table_name = 'games'""", (store.schema,))
        return dict(cur.fetchall())


def test_save_series_stores_the_numbers(store):
    for name in ("match_finished.html", "match_finished2.html"):
        store.save_series(dltv.parse_series(page(name)))
    assert stored_early(store) == EXPECTED


def test_schema_upgrade_adds_the_columns(store):
    store.save_series(make_series(1, games=1))
    with store.con, store.con.cursor() as cur:  # a schema from before the columns
        for c in ("radiant_gold_lead_10", "radiant_kills_10", "dire_kills_10"):
            cur.execute(store._q(f"ALTER TABLE {{s}}.games DROP COLUMN {c}"))
    assert "radiant_gold_lead_10" not in columns(store)
    assert health._early_game_missing(store, datetime.now(UTC)) == 0  # no column: no warning
    store.init_schema()
    store.init_schema()  # idempotent
    cols = columns(store)
    assert {c: cols[c] for c in ("radiant_gold_lead_10", "radiant_kills_10", "dire_kills_10")} == \
        dict.fromkeys(("radiant_gold_lead_10", "radiant_kills_10", "dire_kills_10"), "integer")
    assert list(stored_early(store).values()) == [(None, None, None)]  # the old row is kept, NULL


def test_early_refill_from_raw_pages(store, monkeypatch, capsys):
    for name in ("match_finished.html", "match_finished2.html"):
        html = page(name)
        store.save_series(dltv.parse_series(html), html=html)
    # one series without an archived page, stored before the columns had values
    old = make_series(7, games=2)
    store.save_series(replace(old, games=tuple(replace(g, radiant_gold_lead_10=None, radiant_kills_10=None,
                                                        dire_kills_10=None) for g in old.games)))
    with store.con, store.con.cursor() as cur:  # as stored before the columns existed
        cur.execute(store._q("""UPDATE {s}.games SET radiant_gold_lead_10 = NULL, radiant_kills_10 = NULL,
                                dire_kills_10 = NULL"""))
        # a game filled by hand is never overwritten
        cur.execute(store._q("UPDATE {s}.games SET radiant_kills_10 = 99 WHERE map_id = 1082660530"))

    first = early.refill(store, limit=1)
    assert first["pages"] == 1 and first["no_page"] == 2 and first["errors"] == 0
    second = early.refill(store)
    assert second["no_page"] == 2 and second["errors"] == 0
    # each page was parsed once over the two runs: a parsed page is not picked again
    assert first["games"] + second["games"] == 4
    assert second["pages"] + first["pages"] == 2
    got = stored_early(store)
    expected = dict(EXPECTED)
    expected[1082660530] = (None, 99, None)
    expected.update({g.map_id: (None, None, None) for g in old.games})
    assert got == expected

    # nothing left to fill but the gap game (its page already parsed) and the games without a page
    assert early.refill(store) == {"pages": 0, "games": 0, "no_data": 0, "no_page": 2, "errors": 0,
                                   "skipped": 1}

    monkeypatch.setattr(collector, "_store", lambda args: nullcontext(store))
    assert collector.main(["early-refill", "--limit", "5"]) == 0
    out = capsys.readouterr().out
    assert "2 could not be refilled (no archived page)" in out


def test_early_refill_counts_page_errors(store):
    html = page("match_finished.html")
    store.save_series(dltv.parse_series(html), html=html)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL, radiant_kills_10 = NULL, dire_kills_10 = NULL"))
        cur.execute(store._q("UPDATE {s}.raw_pages SET html_gz = %s"), (b"not gzip",))
    assert early.refill(store) == {"pages": 0, "games": 0, "no_data": 0, "no_page": 0, "errors": 1,
                                   "skipped": 0}
    # a broken page is not retried every run; re-archiving it makes it eligible again
    assert early.refill(store)["errors"] == 0
    store.save_series(dltv.parse_series(html), html=html)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL, radiant_kills_10 = NULL, dire_kills_10 = NULL"))
    assert early.refill(store)["games"] == 2


def test_early_refill_limit_does_not_starve_on_pages_without_data(store):
    """The newest page has a game without 10-minute data; with --limit 1 the next run still
    reaches the older refillable page instead of re-parsing the no-data page forever."""
    for name in ("match_finished2.html", "match_finished.html"):
        html = page(name)
        store.save_series(dltv.parse_series(html), html=html)
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q("UPDATE {s}.games SET radiant_gold_lead_10 = NULL, radiant_kills_10 = NULL, dire_kills_10 = NULL"))
        cur.execute(store._q("""UPDATE {s}.raw_pages SET fetched_at = now() - interval '1 hour'
                                WHERE series_id <> (SELECT series_id FROM {s}.games WHERE map_id = 1082660538)"""))
    first = early.refill(store, limit=1)
    assert (first["pages"], first["games"], first["no_data"]) == (1, 2, 1)
    second = early.refill(store, limit=1)
    assert (second["pages"], second["games"], second["skipped"]) == (1, 3, 1)
    got = stored_early(store)
    assert {m: got[m] for m in (1082660529, 1082660530, 1082660533)} == \
        {1082660529: (424, 9, 5), 1082660530: (483, 5, 5), 1082660533: (1043, 8, 4)}
    third = early.refill(store, limit=1)
    assert (third["pages"], third["games"], third["skipped"]) == (0, 0, 1)


def test_health_warns_about_missing_early_game(store):
    now = datetime.now(UTC)

    def missing():
        rows = [r for r in health.health_check(store, now=now) if r["check"] == "early_game_missing"]
        return rows[0] if rows else None

    store.save_series(make_series(1, games=2))  # numbers present
    assert missing() is None
    s = make_series(2, games=2)
    g1, g2 = s.games
    none = dict(radiant_gold_lead_10=None, radiant_kills_10=None, dire_kills_10=None)
    store.save_series(replace(s, games=(replace(g1, **none), replace(g2, **none, steam_match_id=None))))
    row = missing()
    assert row == {"severity": "warning", "check": "early_game_missing", "count": 1, "ok": False,
                   "description": row["description"]}
    assert "early-refill" in row["description"]
    # older than a year, or not finished: not counted
    old = make_series(3, games=1)
    store.save_series(replace(old, started_at=now - timedelta(days=400), ended_at=now - timedelta(days=400),
                              games=(replace(old.games[0], started_at=now - timedelta(days=400),
                                             **none),)))
    live = make_series(4, status="live", games=1)
    store.save_series(replace(live, games=(replace(live.games[0], **none),)))
    # only part of the numbers (a gap in DLTV's gold chart): nothing to refetch, not counted
    part = make_series(5, games=1)
    store.save_series(replace(part, games=(replace(part.games[0], radiant_gold_lead_10=None),)))
    assert missing()["count"] == 1
