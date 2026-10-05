"""Underdog CS2 prop board, from a saved API response (no network)."""

import copy
import json

import pytest

from conftest import FIXTURES
from hltv_scraper import cli
from hltv_scraper.props import BlockedError, market_of, parse_json, underdog
from hltv_scraper.props.board import frame, select

UD = json.loads((FIXTURES / "props" / "underdog.json").read_text())


def by(props, player, stat=None):
    return [p for p in props if p.player == player and (stat is None or p.stat == stat)]


def with_stat(player: str, stat: str) -> dict:
    """The fixture with one of `player`'s lines renamed to `stat`."""
    body = copy.deepcopy(UD)
    players = {p["id"]: p for p in body["players"]}
    apps = {a["id"]: players[a["player_id"]]["last_name"] for a in body["appearances"]}
    for line in body["over_under_lines"]:
        if apps[line["over_under"]["appearance_stat"]["appearance_id"]] == player:
            line["over_under"]["appearance_stat"]["display_stat"] = stat
            return body
    raise KeyError(player)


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


def test_props_command_is_cs2_maps_1_2_kills_and_headshots(monkeypatch, tmp_path):
    asked = []
    body = with_stat("donk", "Headshots on Maps 1+2")
    monkeypatch.setattr(underdog, "fetch", lambda *a, sport=None, **k: asked.append(sport) or body)
    out = tmp_path / "cs2.csv"
    assert cli.main(["props", "-o", str(out), "--tz", "America/New_York"]) == 0
    assert asked == ["CS2"]  # Underdog is asked for CS only
    text = out.read_text()
    assert "ZywOo,Team Vitality,1w Team" in text and "2026-10-03 07:30" in text
    assert "donk" in text and "Headshots on Maps 1+2,headshots,1-2" in text
    assert "Derrick Henry" not in text and "Clear" not in text  # NFL, LoL dropped

    assert cli.main(["props", "--market", "headshots", "-o", str(out)]) == 0
    assert "donk" in out.read_text() and "ZywOo" not in out.read_text()


def test_props_command_keeps_only_maps_1_2(monkeypatch, capsys):
    body = with_stat("NiKo", "Kills on Map 3")
    monkeypatch.setattr(underdog, "fetch", lambda *a, **k: body)
    assert cli.main(["props"]) == 0
    out = capsys.readouterr().out
    assert "ZywOo" in out and "NiKo" not in out
    assert cli.main(["props", "--maps", "all"]) == 0
    assert "Kills on Map 3" in capsys.readouterr().out


def test_props_command_fails_when_underdog_is_unreachable(monkeypatch):
    def blocked(*a, **k):
        raise BlockedError("HTTP 403")

    monkeypatch.setattr(underdog, "fetch", blocked)
    assert cli.main(["props"]) == 1


def test_props_history_records_new_and_moved_lines_only(monkeypatch, tmp_path):
    body = copy.deepcopy(UD)
    monkeypatch.setattr(underdog, "fetch", lambda *a, **k: body)
    assert cli.main(["props", "--history", str(tmp_path)]) == 0
    first = (tmp_path / "history.csv").read_text().splitlines()
    assert first[0].endswith(",seen_at") and len(first) == 1 + 4  # header + 4 CS2 kills lines
    assert (tmp_path / "latest.csv").read_text().count("\n") == 5

    assert cli.main(["props", "--history", str(tmp_path)]) == 0  # nothing changed
    assert (tmp_path / "history.csv").read_text().splitlines() == first

    zywoo = next(line for line in body["over_under_lines"] if "ZywOo" in line["over_under"]["title"])
    zywoo["stat_value"] = "35.5"
    assert cli.main(["props", "--history", str(tmp_path)]) == 0
    rows = (tmp_path / "history.csv").read_text().splitlines()
    assert len(rows) == len(first) + 1 and ",35.5," in rows[-1] and "ZywOo" in rows[-1]


def test_get_json_waits_out_a_brief_403(monkeypatch):
    # seen live 2026-10-05: Underdog answered 403 to one GitHub runner, then 200 minutes later
    import io
    import urllib.error

    from hltv_scraper import props

    answers = [urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"")), b'{"ok": true}']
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

    answers[:] = [urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b""))] * 3
    with pytest.raises(props.BlockedError, match="HTTP 403"):
        props.get_json("https://example.test/x")
