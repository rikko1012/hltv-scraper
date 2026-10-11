"""PrizePicks and Underdog CS2 prop boards, from saved API responses (no network)."""

import copy
import json

import pandas as pd
import pytest

from conftest import FIXTURES
from hltv_scraper import cli
from hltv_scraper.props import BlockedError, market_of, parse_json, prizepicks, underdog
from hltv_scraper.props.board import frame, select

UD = json.loads((FIXTURES / "props" / "underdog.json").read_text())
PP = json.loads((FIXTURES / "props" / "prizepicks.json").read_text())
REAL_PP_FETCH, REAL_FIND_LEAGUE = prizepicks.fetch, prizepicks.find_league


@pytest.fixture(autouse=True)
def boards(monkeypatch):
    """Both books answer from the fixtures unless a test says otherwise; nothing touches the network."""
    state = {"pp": copy.deepcopy(PP), "ud": copy.deepcopy(UD)}

    def pp_fetch(league_id, relay=None):
        if isinstance(state["pp"], Exception):
            raise state["pp"]
        return {**copy.deepcopy(state["pp"]), "source": "partner-api.prizepicks.com"}

    def ud_fetch(*a, **k):
        if isinstance(state["ud"], Exception):
            raise state["ud"]
        return copy.deepcopy(state["ud"])

    monkeypatch.setattr(prizepicks, "fetch", pp_fetch)
    monkeypatch.setattr(prizepicks, "find_league", lambda sport: None)
    monkeypatch.setattr(underdog, "fetch", ud_fetch)
    return state


def by(props, player, stat=None):
    return [p for p in props if p.player == player and (stat is None or p.stat == stat)]


def with_stat(player: str, stat: str) -> dict:
    """The Underdog fixture with one of `player`'s lines renamed to `stat`."""
    body = copy.deepcopy(UD)
    players = {p["id"]: p for p in body["players"]}
    apps = {a["id"]: players[a["player_id"]]["last_name"] for a in body["appearances"]}
    for line in body["over_under_lines"]:
        if apps[line["over_under"]["appearance_stat"]["appearance_id"]] == player:
            line["over_under"]["appearance_stat"]["display_stat"] = stat
            return body
    raise KeyError(player)


def pp_projection(body: dict, player: str, stat: str, odds_type: str = "standard") -> dict:
    names = {r["id"]: r["attributes"]["name"] for r in body["included"] if r["type"] == "new_player"}
    return next(p for p in body["data"] if names[p["relationships"]["new_player"]["data"]["id"]] == player
                and p["attributes"]["stat_type"] == stat and p["attributes"]["odds_type"] == odds_type)


def pp_player(body: dict, name: str) -> dict:
    return next(r["attributes"] for r in body["included"] if r["type"] == "new_player" and r["attributes"]["name"] == name)


def in_the_future(body: dict) -> dict:
    """Move a PrizePicks or Underdog board's matches to 2099-10-10 17:00 New York."""
    for p in body.get("data", []):
        p["attributes"]["start_time"] = "2099-10-10T17:00:00.000-04:00"
    for g in body.get("games", []):
        g["scheduled_at"] = "2099-10-10T21:00:00Z"
    return body


# -- Underdog -------------------------------------------------------------------

def test_underdog_lines_with_team_opponent_and_payouts():
    props = underdog.parse(UD)
    assert len(props) == len(UD["over_under_lines"])
    (zywoo,) = by(props, "ZywOo")
    assert (zywoo.sport, zywoo.stat, zywoo.line) == ("CS2", "Kills on Maps 1+2", 34.5)
    assert (zywoo.team, zywoo.opponent) == ("Team Vitality", "1w Team")
    assert (zywoo.higher, zywoo.lower, zywoo.odds_type) == (1.0, 1.0, "standard")
    assert zywoo.start_time.isoformat() == "2026-10-03T11:30:00+00:00"
    (xantares,) = by(props, "XANTARES")  # leading blank in the API name
    assert xantares.team
    (henry,) = by(props, "Derrick Henry")
    assert (henry.team, henry.opponent, henry.sport) == ("Baltimore Ravens", "Tennessee Titans", "NFL")
    (jeanty,) = by(props, "Ashton Jeanty")
    assert (jeanty.odds_type, jeanty.higher, jeanty.lower) == ("alt", 1.1, 0.85)
    (first_td,) = by(props, "Jonathan Taylor")
    assert first_td.lower is None and first_td.higher == 1.97
    zverev = by(props, "Alexander Zverev")
    assert zverev and all(p.opponent == "Juncheng Shang" and p.sport == "TENNIS" for p in zverev)
    (giannis,) = by(props, "Giannis Antetokounmpo")  # season-long prop: no game
    assert giannis.start_time is None and giannis.matchup == ""


def test_market_and_maps_from_stat():
    (zywoo,) = by(underdog.parse(UD), "ZywOo")
    assert (zywoo.market, zywoo.maps) == ("kills", "1-2")
    assert market_of("Headshots on Maps 1+2") == ("headshots", "1-2")
    assert market_of("MAP 3 Headshots") == ("headshots", "3")
    assert market_of("Kills on Map 1") == ("kills", "1")
    assert market_of("MAPS 1-2 Kills") == ("kills", "1-2")  # PrizePicks
    assert market_of("MAP 2 Headshots") == ("headshots", "2")


def test_challenge_page_is_reported_as_blocked():
    with pytest.raises(BlockedError, match="not JSON"):
        parse_json(b"<html><p>Please enable JS</p></html>", "ud")


def test_filters():
    props = underdog.parse(UD)
    assert {p.sport for p in select(props, ["cs"])} == {"CS2"}
    assert {p.sport for p in select(props, esports=True)} == {"CS2", "LOL"}
    assert all(p.odds_type == "standard" for p in select(props, standard_only=True))
    assert {p.player for p in select(props, ["CS2"], maps=["1"])} == set()
    assert list(frame(props).columns)[:4] == ["book", "sport", "league", "player"]


# -- PrizePicks -----------------------------------------------------------------

def test_prizepicks_board():
    props = prizepicks.parse(PP)
    assert len(props) == len(PP["data"]) == 27
    assert {p.sport for p in props} == {"CS2"} and {p.book for p in props} == {"prizepicks"}

    (alisson,) = by(props, "Alisson", "MAPS 1-2 Kills")
    assert (alisson.team, alisson.opponent, alisson.matchup) == ("LP", "Bounty Hunters", "Bounty Hunters vs LP")
    assert (alisson.market, alisson.maps, alisson.line) == ("kills", "1-2", 30.5)
    assert alisson.start_time.isoformat() == "2026-10-10T21:00:00+00:00"  # 17:00 New York, stored in UTC
    assert (alisson.higher, alisson.lower, alisson.line_id) == (1.0, 1.0, "15605056")

    gbb = {p.odds_type: p for p in by(props, "gbb", "MAP 1 Kills")}
    assert {k: p.line for k, p in gbb.items()} == {"demon": 16.5, "standard": 15.5, "goblin": 14.5}
    assert (gbb["standard"].opponent, gbb["standard"].maps) == ("MEIA NOITE", "1")
    assert gbb["demon"].lower is None and gbb["goblin"].lower is None  # "more" only
    (hs,) = by(props, "tomate", "MAP 2 Headshots")
    assert (hs.market, hs.maps, hs.line) == ("headshots", "2", 8.5)
    (more_only,) = by(props, "gbb", "MAPS 1-2 Kills")  # standard, allowed_wager_types "over"
    assert (more_only.odds_type, more_only.higher, more_only.lower) == ("standard", 1.0, None)


def test_prizepicks_skips_live_and_combo_lines_and_marks_promos():
    body = copy.deepcopy(PP)
    pp_projection(body, "KAISER", "MAPS 1-2 Kills")["attributes"]["status"] = "in_game"
    pp_projection(body, "Alisson", "MAPS 1-2 Kills")["attributes"]["is_promo"] = True
    pp_player(body, "intra")["combo"] = True
    pp_player(body, "gbb").pop("team")  # team then comes from the linked team (Galorys: abbreviation only)
    props = prizepicks.parse(body)
    assert not by(props, "KAISER", "MAPS 1-2 Kills") and not by(props, "intra")
    (promo,) = by(props, "Alisson", "MAPS 1-2 Kills")
    assert promo.odds_type == "promo"
    assert {p.team for p in by(props, "gbb")} == {"Galorys"}
    assert len(prizepicks.parse(body, include_live=True)) == len(props) + 1


def test_prizepicks_format_change_is_an_error_not_an_empty_board():
    body = copy.deepcopy(PP)
    for p in body["data"]:
        p["attributes"]["projection"] = p["attributes"].pop("line_score")
    with pytest.raises(BlockedError, match="none could be read"):
        prizepicks.check(body, prizepicks.parse(body))
    prizepicks.check({"data": [], "included": []}, [])  # an empty board is fine


def test_prizepicks_fails_over_to_the_next_source(monkeypatch):
    asked = []

    def get(url, headers):
        asked.append((url.split("?")[0], headers.get("X-Relay-Secret")))
        if url.startswith(blocked):
            raise BlockedError("HTTP 403")
        return copy.deepcopy(PP)

    monkeypatch.setattr(prizepicks, "_get", get)
    monkeypatch.setenv("PRIZEPICKS_RELAY_URL", "https://relay.example/")
    monkeypatch.setenv("PRIZEPICKS_RELAY_SECRET", "s3cret")

    blocked = ("https://partner-api.prizepicks.com",)
    body = REAL_PP_FETCH(265)
    assert body["source"] == "api.prizepicks.com" and len(body["data"]) == 27
    assert [u for u, _ in asked] == ["https://partner-api.prizepicks.com/projections",
                                     "https://api.prizepicks.com/projections"]

    asked.clear()
    blocked = ("https://partner-api.prizepicks.com", "https://api.prizepicks.com")
    assert REAL_PP_FETCH(265)["source"] == "relay"
    assert asked[-1] == ("https://relay.example/prizepicks/projections", "s3cret")

    blocked = ("https://",)
    with pytest.raises(BlockedError, match="every source failed"):
        REAL_PP_FETCH(265)

    # an answer that is not a board (JSON null, a list) moves on to the next source too
    monkeypatch.setattr(prizepicks, "_get", lambda url, headers: None if "partner" in url else copy.deepcopy(PP))
    assert REAL_PP_FETCH(265)["source"] == "api.prizepicks.com"


def test_prizepicks_finds_a_renumbered_league(monkeypatch, boards):
    asked = []
    monkeypatch.setattr(prizepicks, "fetch", lambda league_id, relay=None: asked.append(league_id) or (
        {**copy.deepcopy(PP), "source": "partner-api.prizepicks.com"} if league_id == 999 else {"data": [], "included": []}))
    monkeypatch.setattr(prizepicks, "find_league", lambda sport: 999)
    monkeypatch.setattr(prizepicks, "_looked_up", {})
    monkeypatch.setitem(prizepicks.LEAGUE_IDS, "CS2", 265)
    info = {}
    assert len(prizepicks.scrape(["CS2"], info=info)) == 27
    assert asked == [265, 999] and prizepicks.LEAGUE_IDS["CS2"] == 999
    assert info["source"] == "partner-api.prizepicks.com"


def test_find_league_reads_the_league_list(monkeypatch):
    leagues = {"data": [
        {"type": "league", "id": "301", "attributes": {"name": "CS2 MAP 1", "parent_id": 300}},
        {"type": "league", "id": "300", "attributes": {"name": "CS2", "parent_id": None}},
        {"type": "league", "id": "121", "attributes": {"name": "LoL", "parent_id": None}},
    ]}
    monkeypatch.setattr(prizepicks, "_get", lambda url, headers: leagues)
    assert REAL_FIND_LEAGUE("CS2") == 300 and REAL_FIND_LEAGUE("LOL") == 121
    assert REAL_FIND_LEAGUE("VAL") is None


def test_prizepicks_saved_file(tmp_path):
    path = tmp_path / "board.json"
    path.write_text(json.dumps(PP))
    info = {}
    assert len(prizepicks.scrape(file=str(path), info=info)) == 27 and info["source"] == str(path)
    path.write_text(json.dumps({"error": "nope"}))
    with pytest.raises(BlockedError, match="not a PrizePicks"):
        prizepicks.scrape(file=str(path))


# -- props command --------------------------------------------------------------

def test_props_command_reads_both_books(boards, monkeypatch, tmp_path):
    asked = []
    boards["ud"] = with_stat("donk", "Headshots on Maps 1+2")
    fixture = underdog.fetch
    monkeypatch.setattr(underdog, "fetch", lambda *a, sport=None, **k: asked.append(sport) or fixture())
    out = tmp_path / "cs2.csv"
    assert cli.main(["props", "-o", str(out), "--tz", "America/New_York"]) == 0
    assert asked == ["CS2"]  # Underdog is asked for CS only
    df = pd.read_csv(out, dtype={"line_id": str})
    assert set(df["book"]) == {"prizepicks", "underdog"}
    text = out.read_text()
    assert "ZywOo,Team Vitality,1w Team" in text and "2026-10-03 07:30" in text
    assert "donk" in text and "Headshots on Maps 1+2,headshots,1-2" in text
    assert "Derrick Henry" not in text and "Clear" not in text  # NFL, LoL dropped
    pp = df[df["book"] == "prizepicks"]
    assert len(pp) == 12 and set(pp["maps"]) == {"1-2"}  # Maps 1-2 kills and headshots by default
    assert "2026-10-10 17:00" in set(pp["start_time"])

    assert cli.main(["props", "--market", "headshots", "--book", "prizepicks", "-o", str(out)]) == 0
    df = pd.read_csv(out)
    assert set(df["book"]) == {"prizepicks"} and set(df["market"]) == {"headshots"} and len(df) == 6


def test_props_command_keeps_only_maps_1_2(boards, capsys):
    boards["ud"] = with_stat("NiKo", "Kills on Map 3")
    assert cli.main(["props"]) == 0
    out = capsys.readouterr().out
    assert "ZywOo" in out and "NiKo" not in out and "MAP 1 Kills" not in out
    assert cli.main(["props", "--maps", "all"]) == 0
    out = capsys.readouterr().out
    assert "Kills on Map 3" in out and "MAP 1 Kills" in out
    assert cli.main(["props", "--maps", "1", "2", "--standard-only", "--book", "prizepicks"]) == 0
    out = capsys.readouterr().out
    assert "goblin" not in out and "demon" not in out and "MAP 2 Headshots" in out


def test_one_book_down_never_stops_the_other(boards, capsys):
    boards["ud"] = BlockedError("HTTP 403")
    assert cli.main(["props"]) == 3  # some books read
    out = capsys.readouterr().out
    assert "Alisson" in out and "ZywOo" not in out

    boards["ud"] = copy.deepcopy(UD)
    boards["pp"] = KeyError("projection")  # a parser bug is contained the same way
    assert cli.main(["props"]) == 3
    assert "ZywOo" in capsys.readouterr().out

    boards["ud"] = BlockedError("HTTP 403")
    assert cli.main(["props"]) == 4  # nothing read (1 is left to crashes)


def test_props_history_records_new_and_moved_lines_only(boards, tmp_path):
    body = boards["ud"]
    assert cli.main(["props", "--book", "underdog", "--history", str(tmp_path)]) == 0
    first = (tmp_path / "history.csv").read_text().splitlines()
    assert first[0].endswith(",seen_at") and len(first) == 1 + 4  # header + 4 CS2 kills lines
    assert (tmp_path / "latest.csv").read_text().count("\n") == 5

    assert cli.main(["props", "--book", "underdog", "--history", str(tmp_path)]) == 0  # nothing changed
    assert (tmp_path / "history.csv").read_text().splitlines() == first

    zywoo = next(line for line in body["over_under_lines"] if "ZywOo" in line["over_under"]["title"])
    zywoo["stat_value"] = "35.5"
    assert cli.main(["props", "--book", "underdog", "--history", str(tmp_path)]) == 0
    rows = (tmp_path / "history.csv").read_text().splitlines()
    assert len(rows) == len(first) + 1 and ",35.5," in rows[-1] and "ZywOo" in rows[-1]


def test_scout_follows_bumps_and_shows_the_other_books_line(boards, tmp_path):
    pp = in_the_future(boards["pp"])
    in_the_future(boards["ud"])  # the same match on both books
    pp_player(pp, "intra").update(name="ZywOo", display_name="ZywOo")  # on both books
    args = ["props", "--history", str(tmp_path), "--tz", "America/New_York"]
    assert cli.main(args) == 0
    scout = pd.read_csv(tmp_path / "scout.csv", dtype={"line_id": str})
    assert len(scout) == len(pd.read_csv(tmp_path / "latest.csv"))
    zywoo = scout[(scout["player"] == "ZywOo") & (scout["market"] == "kills")].set_index("book")
    assert zywoo.loc["prizepicks", ["line", "other_line", "moves"]].tolist() == [33.5, 34.5, 0]
    assert zywoo.loc["underdog", ["line", "other_line"]].tolist() == [34.5, 33.5]
    assert zywoo["prev_line"].isna().all() and zywoo["first_seen"].notna().all()

    history = pd.read_csv(tmp_path / "history.csv", dtype=str)
    history.assign(seen_at="2026-01-01 00:00").to_csv(tmp_path / "history.csv", index=False)  # an earlier read

    # PrizePicks moves a line in place; Underdog re-posts its moved line under a new line_id
    pp_projection(pp, "gbb", "MAPS 1-2 Kills")["attributes"]["line_score"] = 32.5
    line = next(x for x in boards["ud"]["over_under_lines"] if "ZywOo" in x["over_under"]["title"])
    line.update(id="new-zywoo-line", stat_value="35.5")
    assert cli.main(args) == 0
    scout = pd.read_csv(tmp_path / "scout.csv", dtype={"line_id": str})
    gbb = scout[(scout["player"] == "gbb") & (scout["stat"] == "MAPS 1-2 Kills")].iloc[0]
    assert (gbb["line"], gbb["open_line"], gbb["prev_line"], gbb["move"], gbb["moves"]) == (32.5, 31.5, 31.5, 1.0, 1)
    assert gbb["moved_at"] >= gbb["first_seen"]
    ud = scout[(scout["player"] == "ZywOo") & (scout["book"] == "underdog")].iloc[0]
    assert (ud["line_id"], ud["line"], ud["open_line"], ud["prev_line"], ud["moves"]) == (
        "new-zywoo-line", 35.5, 34.5, 34.5, 1)
    pp_zywoo = scout[(scout["player"] == "ZywOo") & (scout["book"] == "prizepicks") & (scout["market"] == "kills")]
    assert pp_zywoo["other_line"].tolist() == [35.5]
    assert (scout["player"] == "ZywOo").sum() == 3  # the replaced Underdog line is off the board


def test_a_book_that_fails_keeps_its_last_board(boards, tmp_path):
    in_the_future(boards["pp"])
    args = ["props", "--history", str(tmp_path)]
    assert cli.main(args) == 0
    before = pd.read_csv(tmp_path / "latest.csv", dtype={"line_id": str})
    history = (tmp_path / "history.csv").read_text()
    status = json.loads((tmp_path / "status.json").read_text())["books"]
    assert status["prizepicks"]["ok"] and status["prizepicks"]["source"] == "partner-api.prizepicks.com"

    boards["pp"] = BlockedError("every source failed")
    assert cli.main(args) == 3
    after = pd.read_csv(tmp_path / "latest.csv", dtype={"line_id": str})
    assert sorted(after["line_id"]) == sorted(before["line_id"])  # PrizePicks' last board is still up
    assert (tmp_path / "history.csv").read_text() == history
    status2 = json.loads((tmp_path / "status.json").read_text())["books"]
    assert status2["prizepicks"]["ok"] is False and "every source failed" in status2["prizepicks"]["error"]
    assert status2["prizepicks"]["last_ok"] == status["prizepicks"]["last_ok"] and status2["underdog"]["ok"]

    boards["ud"] = BlockedError("HTTP 403")
    assert cli.main(args) == 4
    left = pd.read_csv(tmp_path / "latest.csv", dtype={"line_id": str})
    assert set(left["book"]) == {"prizepicks"}  # Underdog's 2026-10-03 matches have started: off the board
    assert sorted(left["line_id"]) == sorted(after.loc[after["book"] == "prizepicks", "line_id"])
    assert len(pd.read_csv(tmp_path / "scout.csv")) == len(left)
    assert (tmp_path / "history.csv").read_text() == history
    status3 = json.loads((tmp_path / "status.json").read_text())["books"]
    assert not status3["prizepicks"]["ok"] and not status3["underdog"]["ok"]


def test_watch_keeps_going_through_errors(monkeypatch):
    import time

    results = iter([RuntimeError("boom"), 4, 0] + [4] * 1100 + [KeyboardInterrupt()])

    def once(args, tz):
        r = next(results)
        if isinstance(r, BaseException):
            raise r
        return r

    sleeps = []
    monkeypatch.setattr(cli, "_props_once", once)
    monkeypatch.setattr(time, "sleep", sleeps.append)
    assert cli.main(["props", "--watch", "1"]) == 0
    assert sleeps[:3] == [120, 240, 60]  # backs off while nothing can be read, back to every minute after
    assert len(sleeps) == 1103 and max(sleeps) == 300  # at most 5 minutes, however long the outage


def test_history_does_not_grow_while_the_board_stands_still(boards, tmp_path):
    # goblins and demons have no Less payout: a missing payout must equal a missing payout
    in_the_future(boards["pp"])
    args = ["props", "--history", str(tmp_path), "--maps", "all"]
    assert cli.main(args) == 0
    first = (tmp_path / "history.csv").read_text()
    assert cli.main(args) == 0 and cli.main(args) == 0
    assert (tmp_path / "history.csv").read_text() == first

    pp_projection(boards["pp"], "tomate", "MAP 1 Kills", "goblin")["attributes"]["line_score"] = 13.5
    assert cli.main(args) == 0
    added = (tmp_path / "history.csv").read_text()[len(first):].splitlines()
    assert len(added) == 1 and ",13.5," in added[0]


def test_other_line_is_the_same_match():
    from hltv_scraper.props.board import scout

    def row(book, start, line, line_id, odds_type="standard"):
        return {"book": book, "sport": "CS2", "player": "adamS-", "team": "x", "opponent": "y", "market": "kills",
                "maps": "1", "stat": "MAP 1 Kills", "line": line, "odds_type": odds_type, "higher": 1.0,
                "lower": 1.0, "start_time": start, "line_id": line_id}

    latest = pd.DataFrame([row("prizepicks", "2026-10-07 13:30", 15.0, "p"),
                           row("underdog", "2026-10-07 13:40", 15.5, "u1"),   # pushed back 10 minutes
                           row("underdog", "2026-10-07 18:00", 13.5, "u3")])  # a later match
    other = scout(latest, None).set_index("line_id")["other_line"]
    assert other["p"] == 15.5 and other["u1"] == 15.0 and pd.isna(other["u3"])


def test_get_json_retries_a_dropped_connection_and_rejects_non_objects(monkeypatch):
    import http.client
    import io

    from hltv_scraper import props

    class Response(io.BytesIO):
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *exc): pass

    answers = [http.client.RemoteDisconnected("closed"), b'{"ok": true}']

    def urlopen(request, timeout=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr(props.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(props.time, "sleep", lambda s: None)
    assert props.get_json("https://example.test/x") == {"ok": True}

    answers[:] = [ConnectionResetError("reset")] * 3
    with pytest.raises(props.BlockedError, match="ConnectionResetError"):
        props.get_json("https://example.test/x")
    answers[:] = [b"null"]
    with pytest.raises(props.BlockedError, match="unexpected JSON"):
        props.get_json("https://example.test/x")


def test_get_json_waits_out_a_brief_403(monkeypatch):
    # seen live 2026-10-05: Underdog answered 403 to one GitHub runner, then 200 minutes later
    import io
    import urllib.error

    from hltv_scraper import props

    def http_error(code, headers=None):
        return urllib.error.HTTPError("u", code, "x", headers or {}, io.BytesIO(b""))

    answers = [http_error(403), b'{"ok": true}']
    sleeps = []

    class Response(io.BytesIO):
        headers = {}
        def __enter__(self): return self
        def __exit__(self, *exc): pass

    def urlopen(request, timeout=None):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    monkeypatch.setattr(props.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(props.time, "sleep", sleeps.append)
    assert props.get_json("https://example.test/x") == {"ok": True}
    assert sleeps == [15]

    answers[:] = [http_error(403)] * 3
    with pytest.raises(props.BlockedError, match="HTTP 403"):
        props.get_json("https://example.test/x")

    sleeps.clear()
    answers[:] = [http_error(403)]  # a bot wall: the caller moves on to its next source
    with pytest.raises(props.BlockedError, match="HTTP 403"):
        props.get_json("https://example.test/x", retry_403=False)
    assert sleeps == []

    answers[:] = [http_error(429, {"Retry-After": "7"}), b'{"ok": 1}']
    assert props.get_json("https://example.test/x") == {"ok": 1} and sleeps == [7.0]


def test_props_db_gives_both_books_to_the_database(db, monkeypatch, tmp_path):
    """props-db: the board (both books, with moves), the grades and the per-book status replace the
    stored ones; start times in the files are New York time, stored as UTC."""
    import json
    from contextlib import nullcontext

    from hltv_scraper import cli

    pd.DataFrame([
        {"book": "prizepicks", "line_id": "p1", "start_time": "2026-10-10 21:00", "player": "intra", "team": "Overtake Sector",
         "opponent": "Chicken Coop", "market": "kills", "maps": "1-2", "line": 33.5, "odds_type": "standard",
         "open_line": 32.5, "prev_line": 32.5, "move": 1.0, "moves": 1, "moved_at": "2026-10-10 20:00",
         "first_seen": "2026-10-10 18:00", "other_line": 31.5, "higher": None, "lower": None, "stat": "MAPS 1-2 Kills"},
        {"book": "underdog", "line_id": "u1", "start_time": "2026-10-10 21:00", "player": "intra", "team": "Overtake Sector",
         "opponent": "Chicken Coop", "market": "kills", "maps": "1-2", "line": 31.5, "odds_type": "standard",
         "open_line": 31.5, "prev_line": None, "move": None, "moves": 0, "moved_at": None,
         "first_seen": "2026-10-10 17:00", "other_line": 33.5, "higher": 1.0, "lower": 1.0, "stat": "Kills on Maps 1+2"},
    ]).to_csv(tmp_path / "scout.csv", index=False)
    pd.DataFrame([{"line_id": "u0", "book": "underdog", "start_time": "2026-10-09 13:00", "player": "ZywOo", "team": "Vitality",
                   "opponent": "FaZe", "market": "kills", "maps": "1-2", "line": 37.5, "odds_type": "standard",
                   "status": "graded", "result": "higher", "actual": 40, "map_values": "21+19", "matchid": 1, "note": ""}]
                 ).to_csv(tmp_path / "graded.csv", index=False)
    (tmp_path / "status.json").write_text(json.dumps({"books": {
        "prizepicks": {"ok": True, "lines": 1, "source": "partner-api.prizepicks.com", "error": "",
                       "checked_at": "2026-10-10 20:30:00", "last_ok": "2026-10-10 20:30:00"},
        "underdog": {"ok": False, "lines": 1, "source": "", "error": "HTTP 503",
                     "checked_at": "2026-10-10 20:30:00", "last_ok": "2026-10-10 19:30:00"}}}))
    monkeypatch.setattr(cli, "_db", lambda args: nullcontext(db))
    for _ in range(2):  # a second run replaces, never duplicates
        assert cli.main(["props-db", str(tmp_path)]) == 0
    lines = db.frame("SELECT book, line, other_line, moves, start_time FROM prop_lines ORDER BY book")
    assert lines[["book", "line", "other_line", "moves"]].values.tolist() == [["prizepicks", 33.5, 31.5, 1], ["underdog", 31.5, 33.5, 0]]
    assert str(lines["start_time"][0].tz_convert("UTC")) == "2026-10-11 01:00:00+00:00"  # 21:00 New York
    assert db.frame("SELECT status, result, actual FROM prop_grades").values.tolist() == [["graded", "higher", 40]]
    assert db.frame("SELECT book, ok, coalesce(error, '-') AS e FROM prop_status ORDER BY book").values.tolist() == [
        ["prizepicks", True, "-"], ["underdog", False, "HTTP 503"]]


def test_map_history_of_line_players(db):
    """map-history: per series, maps in veto order with kills / headshots, Maps 1-2 and 1-3 totals as played;
    found by name + the line's team (namesakes elsewhere left out)."""
    from types import SimpleNamespace

    from test_db import seeded

    from datetime import date

    from hltv_scraper.props.history import players_of, series_history

    match = seeded(db)  # TYLOO vs 9z, 2026-06-08: two maps
    tyloo = db.frame("SELECT DISTINCT p.name FROM players p JOIN player_stats ps USING (playerid) JOIN teams t USING (teamid) "
                     "WHERE t.name = 'TYLOO'")["name"].tolist()
    mapids = dict(db.frame("SELECT number, mapid FROM match_maps WHERE matchid = %(m)s", {"m": match.match_id}).values)
    kills1 = db.map_kills(match.match_id, int(mapids[1]))
    db.save_headshots(match.match_id, 231120, [SimpleNamespace(player_id=p, k=k, hs=k // 2) for p, k in kills1.items()])
    lines = pd.DataFrame([{"player": tyloo[0].upper(), "team": "TYLOO", "maps": "1-3"},
                          {"player": tyloo[0], "team": "Somebody Else", "maps": "1-3"},   # namesake: not found
                          {"player": "x", "team": "TYLOO", "maps": "1-2"}])
    players = players_of(lines)
    assert len(players) == 2
    h = series_history(db, players, months=12, today=date(2026, 6, 20))
    assert len(h) == 1 and h.loc[0, "team"] == "TYLOO" and h.loc[0, "maps_played"] == 2
    r = h.loc[0]
    assert r["kills_1_3"] == r["k1"] + r["k2"] == r["kills_1_2"]     # a 2-map series: Maps 1-3 = the two maps played
    assert r["hs1"] == r["k1"] // 2 and pd.isna(r["hs_1_3"])         # map 2 headshots not scraped: no headshot total
    assert pd.isna(r["map3"]) and r["series"] in ("2-0", "0-2")


def test_player_series_view_matches_the_export(db):
    """The player_series view (for CS2 Scout) gives the same per-series rows as map-history."""
    from datetime import date
    from types import SimpleNamespace

    from test_db import seeded

    from hltv_scraper.props.history import series_history

    match = seeded(db)
    mapids = dict(db.frame("SELECT number, mapid FROM match_maps WHERE matchid = %(m)s", {"m": match.match_id}).values)
    for n, sid in ((1, 231120), (2, 231123)):
        kills = db.map_kills(match.match_id, int(mapids[n]))
        db.save_headshots(match.match_id, sid, [SimpleNamespace(player_id=p, k=k, hs=k // 3) for p, k in kills.items()])
    view = db.frame("SELECT * FROM player_series")
    assert len(view) == 10 and set(view["maps_in_series"]) == {2}
    players = pd.DataFrame({"player": view["player"], "team": view["team"]})
    export = series_history(db, players, months=12, today=date(2026, 6, 20))
    both = view.merge(export, left_on="player", right_on="hltv_player", suffixes=("", "_export"))   # by name, not order
    assert len(both) == 10
    for col in ("k1", "k2", "hs1", "hs2", "kills_1_2", "hs_1_2", "kills_1_3", "hs_1_3"):
        assert both[col].astype(float).tolist() == both[col + "_export"].astype(float).tolist(), col
    assert (view["kills_1_3"] == view["k1"] + view["k2"]).all() and view["map3"].isna().all()
    assert set(view["won"].astype(str) + "-" + view["lost"].astype(str)) == set(export["series"])


def test_props_db_steps_aside_while_the_worker_is_saving(db, monkeypatch, tmp_path):
    """The hourly GitHub copy never overwrites the always-on worker's 2-minute copy."""
    import json
    from contextlib import nullcontext

    from hltv_scraper import cli

    def files(line):
        pd.DataFrame([{"book": "prizepicks", "line_id": "p1", "start_time": "2026-10-10 21:00", "player": "intra",
                       "team": "Overtake Sector", "opponent": "Chicken Coop", "market": "kills", "maps": "1-2",
                       "line": line, "odds_type": "standard", "open_line": line, "moves": 0, "first_seen": "2026-10-10 18:00"}]
                     ).to_csv(tmp_path / "scout.csv", index=False)
        (tmp_path / "status.json").write_text(json.dumps({"books": {"prizepicks": {
            "ok": True, "lines": 1, "source": "partner-api.prizepicks.com", "error": "",
            "checked_at": "2026-10-10 20:30:00", "last_ok": "2026-10-10 20:30:00"}}}))
    monkeypatch.setattr(cli, "_db", lambda args: nullcontext(db))
    files(33.5)
    assert cli.main(["props-db", str(tmp_path), "--writer", "worker"]) == 0
    with db.con, db.con.cursor() as cur:   # the worker saved just now
        cur.execute("UPDATE prop_status SET checked_at = now()")
    files(31.5)
    assert cli.main(["props-db", str(tmp_path), "--unless-worker-active", "20"]) == 0
    assert db.frame("SELECT line, (SELECT writer FROM prop_status) AS writer FROM prop_lines").values.tolist() == [[33.5, "worker"]]
    with db.con, db.con.cursor() as cur:   # the worker stopped half an hour ago: GitHub's copy counts again
        cur.execute("UPDATE prop_status SET checked_at = now() - interval '30 minutes'")
    assert cli.main(["props-db", str(tmp_path), "--unless-worker-active", "20"]) == 0
    assert db.frame("SELECT line, (SELECT writer FROM prop_status) AS writer FROM prop_lines").values.tolist() == [[31.5, "github"]]


def test_backfill_steps_back_one_month_at_a_time(db, monkeypatch):
    """serve --backfill-from: each catch-up slot lists the next month back, then reads queued pages."""
    from contextlib import nullcontext
    from datetime import date
    from types import SimpleNamespace

    from hltv_scraper import cli

    monkeypatch.setattr(cli, "_db", lambda args: nullcontext(db))
    calls = []

    def run(argv):
        calls.append(argv)
        return 0
    args = SimpleNamespace(backfill_from="2024-01-01", top=200, workers=2, backfill_batch=30, config=None)
    db.set_state("backfill:listed_until", "2024-02-15")
    cli._backfill_step(args, run, ["--browser", "x"], [])
    assert calls[0][:1] == ["update"] and "--start-date" in calls[0]
    assert calls[0][calls[0].index("--start-date") + 1] == "2024-01-15" and calls[0][calls[0].index("--end-date") + 1] == "2024-02-15"
    assert db.get_state("backfill:listed_until") == "2024-01-15"
    cli._backfill_step(args, run, ["--browser", "x"], [])
    assert db.get_state("backfill:listed_until") == "2024-01-01"       # never before the target
    n = len(calls)
    cli._backfill_step(args, run, ["--browser", "x"], [])
    assert len(calls) == n                                             # done: nothing listed, nothing queued
    assert not any(c[0] == "scrape" for c in calls)                    # the queue was empty throughout
    from hltv_scraper.models import Result
    db.enqueue([Result(1, "A", 2, "B", 0, "E", "https://www.hltv.org/matches/1/x", "bo3")])
    cli._backfill_step(args, run, ["--browser", "x"], [])
    assert calls[-1][:1] == ["scrape"] and "--limit" in calls[-1]
    assert date.fromisoformat(db.get_state("backfill:listed_until")) == date(2024, 1, 1)
