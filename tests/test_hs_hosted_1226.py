"""Hosted recovery on exact scoreboards. No provider or database needed."""
from unittest.mock import MagicMock

import pytest

from hltv_scraper import hs_backup as api, hs_scoreboard as sb
from hltv_scraper.sources.cito import CitoError

MID = 2401409
KEY = f"cs2-match-{MID}"
MATCH = f"/cs2/matches/{KEY}"
STATS = MATCH + "/player-stats"


def player_rows():
    return [dict(playerId=f"cs2-player-{pid}", teamId=f"cs2-team-{1 if pid <= 5 else 2}",
                 mapId=f"{KEY}-map-1", matchId=KEY, kills=pid+5, deaths=5, headshots=pid)
            for pid in range(1, 11)]


def scenario(monkeypatch, tmp_path, *, waiting=5, budget=215, already=False):
    monkeypatch.chdir(tmp_path)
    db, client = MagicMock(), MagicMock()
    rows = player_rows()
    detail = dict(id=KEY, status="completed",
                  maps=[dict(mapNumber=1, id=f"{KEY}-map-1", matchId=KEY, mapName="Inferno",
                             playerStats=[dict(row) for row in rows])])
    verified, seen, calls, state, waits = [], [], [], {}, []
    if already:
        state[f"hs-api-secondary:{MID}"] = "checked"

    def write(_db, mid, d, data, dry):
        assert _db is db and mid == MID and detail is d
        seen.append(data)
        roster = [(pid, 1 if pid <= 5 else 2, pid+5) for pid in range(1, 11)]
        hits = api.verified(mid, 1, "Inferno", d, data, roster)
        if not dry and hits:
            verified.extend(hits)
            return len(hits), 0
        return 0, 0

    def fetch(path):
        calls.append(path)
        if path == MATCH:
            return detail
        assert path == STATS
        return rows

    def query(sql, params=None):
        if "AND mo.matchid=%s" in sql:
            assert params == (MID,)
            held = "hs-api-secondary:" in sql and f"hs-api-secondary:{MID}" in state
            cur.fetchone.return_value = None if verified or held else (MID,)
        elif "ORDER BY waiting" in sql:
            cur.fetchall.return_value = [(MID, None, waiting)]
        else:
            cur.fetchone.return_value = (MID,)

    cur = db.con.cursor.return_value.__enter__.return_value
    cur.execute.side_effect = query
    db.get_state.side_effect = state.get
    db.set_state.side_effect = state.__setitem__
    client.reserve = 80
    client.monthly_remaining = budget
    client.has_budget = budget > 80
    client.get.side_effect = fetch
    monkeypatch.setattr(api, "apply", write)
    return db, client, detail, rows, verified, seen, calls, state, waits


@pytest.mark.parametrize("case", ["kills", "empty", "unbound"])
def test_pending_collects_independent_stats_when_complete_looking_board_rejected(monkeypatch, tmp_path, case):
    db, client, d, rows, verified, seen, calls, state, waits = scenario(monkeypatch, tmp_path)
    embedded = d["maps"][0]["playerStats"]
    if case == "kills":
        embedded[0]["kills"] += 1
    elif case == "empty":
        for player in embedded:
            player["headshots"] = 0
    else:
        embedded[0]["playerId"] = "cs2-player-99999"
    api.recover_api(db, "gaps", False, client, waits.append)
    assert calls == [MATCH, STATS] and waits == [6.3]
    assert seen == [embedded, rows] and len(verified) == 10
    assert (tmp_path / "hs-updated").exists()
    assert state[f"hs-api-secondary:{MID}"] == "checked"


@pytest.mark.parametrize("case", ["background", "held", "reserved", "good", "forfeit", "ineligible", "live"])
def test_no_extra_call_when_not_eligible(monkeypatch, tmp_path, case):
    db, client, d, rows, verified, seen, calls, state, waits = scenario(
        monkeypatch, tmp_path, waiting=0 if case == "background" else 5,
        budget=80 if case == "reserved" else 215, already=case == "held")
    if case in {"background", "held", "reserved"}:
        d["maps"][0]["playerStats"][0]["kills"] += 1
    if case == "forfeit":
        d["isForfeit"] = True
    if case == "ineligible":
        d["statsEligible"] = False
    if case == "live":
        d["status"] = "live"
    api.recover_api(db, "gaps", False, client, waits.append)
    assert calls == ([] if case == "reserved" else [MATCH]) and not waits
    assert bool(verified) == (case == "good")


def test_invalid_followup_never_combines_two_partial_boards(monkeypatch, tmp_path):
    db, client, d, rows, verified, seen, calls, state, waits = scenario(monkeypatch, tmp_path)
    d["maps"][0]["playerStats"][0]["kills"] += 1
    rows[-1]["teamId"] = "cs2-team-1"
    api.recover_api(db, "gaps", False, client, waits.append)
    assert calls == [MATCH, STATS] and len(seen) == 2 and not verified
    assert not (tmp_path / "hs-updated").exists()


@pytest.mark.parametrize("code", [403, 429, 503])
def test_unavailable_stats_stops_without_writes_or_claiming_success(monkeypatch, tmp_path, code):
    db, client, d, rows, verified, seen, calls, state, waits = scenario(monkeypatch, tmp_path)
    d["maps"][0]["playerStats"][0]["kills"] += 1
    client.get.side_effect = [d, CitoError("not available", status=code)]
    api.recover_api(db, "gaps", False, client, waits.append)
    assert client.get.call_count == 2 and not verified
    assert f"hs-api-check:{MID}" not in state and f"hs-api-secondary:{MID}" in state
