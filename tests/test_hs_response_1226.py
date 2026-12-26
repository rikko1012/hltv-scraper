"""Offline recovery observability. No additional requests, writes or eligibility."""
import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hltv_scraper import hs_backup as api
from hltv_scraper.sources.cito import CitoClient, CitoError, QuotaExhausted
from test_hs_hosted_1226 import MATCH, MID, STATS, scenario
from test_hs_reasons_1226 import capture


def test_partial_embedded_stats_and_complete_stats_are_distinct():
    detail, rows, roster, other = capture()
    assert api.embedded_stats(detail) is None
    counts = api._raw_counts(detail, [], "match")
    assert counts["maps"] == 2
    assert counts["rows"] == 20 and counts["integer_hs"] == 14 and counts["null_hs"] == 6
    assert api._raw_counts(detail, rows, "player-stats") == {"rows": 10, "integer_hs": 10}
    assert len(api.verified(2398326, 1, "Dust 2", detail, rows, roster)) == 10
    assert not api.verified(2398326, 1, "Dust 2", detail, rows, other)


def test_untracked_match_receives_two_empty_responses(monkeypatch, tmp_path, capsys):
    db, client, d, rows, hits, seen, calls, state, waits = scenario(monkeypatch, tmp_path, waiting=0)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    first = d["maps"][0]["playerStats"]
    first[0].update(headshots=None, playerName="private", headshotPercent=72)
    first[1].pop("headshots")
    rows[:] = [{"headshots": True, "private": "do-not-log"}, {"headshots": "6"}, {"headshots": None}]
    api.recover_api(db, "gaps", False, client, waits.append)
    assert not hits and not seen and not (tmp_path / "hs-updated").exists()
    assert calls == [MATCH, STATS] and waits == [6.3]
    assert state[f"hs-api-check:{MID}"] == "checked" and f"hs-api-secondary:{MID}" not in state
    log = capsys.readouterr().out
    summary = (tmp_path / "summary").read_text(encoding="utf8")
    for text in (log, summary):
        assert "match returned no usable" in text and "player-stats returned no usable" in text
        assert '"integer_hs": 8' in text and '"percent_without_count": 1' in text and '"absent_hs": 1' in text
        assert '"integer_hs": 0' in text and '"noninteger_hs": 2' in text
        assert not any(word in text for word in ("private", "do-not-log", "cs2-player", "refused", "quota"))


@pytest.mark.parametrize("code,label", [(401, "access refused"), (403, "access refused"),
    (429, "quota or rate limited"), (503, "unavailable or invalid"), (None, "monthly reserve")])
def test_refusal_and_quota_are_distinct_from_empty_scores(monkeypatch, tmp_path, code, label):
    db, client, d, _, hits, _, _, state, waits = scenario(monkeypatch, tmp_path, waiting=0)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    d["maps"][0]["playerStats"] = []
    err = CitoError("private response", status=code) if code else QuotaExhausted("private")
    client.get.side_effect = [d, err]
    api.recover_api(db, "gaps", False, client, waits.append)
    summary = (tmp_path / "summary").read_text(encoding="utf8")
    assert "player-stats " + label in summary and "private" not in summary
    assert client.get.call_count == 2 and waits == [6.3] and f"hs-api-check:{MID}" not in state
    assert not hits and not (tmp_path / "hs-updated").exists()


def test_held_and_unavailable_sources_trigger_no_retries(monkeypatch, tmp_path, capsys):
    db, client, d, rows, hits, _, calls, state, waits = scenario(monkeypatch, tmp_path, waiting=0, budget=80)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path))  # summary unavailable
    api.recover_api(db, "gaps", False, client, waits.append)
    assert "monthly reserve" in capsys.readouterr().out
    assert not hits and not calls and not waits and not state
    assert api._raw_counts({}, {}, "player-stats") == {"rows": 0, "integer_hs": 0, "unexpected_shape": 1}
    assert api._raw_counts(d, rows * 13, "player-stats") == {"diagnostic_limit": 1}


def test_saved_cito_wire_format_is_accepted_without_shape_coercion():
    folder = Path(__file__).parent / "fixtures" / "cito"
    opener = MagicMock()
    response = opener.return_value.__enter__.return_value
    response.headers = {}
    response.read.side_effect = [(folder / f"{part}.json").read_bytes() for part in ("match", "stats")]
    client = CitoClient("fixture", reserve=80, opener=opener)
    match = client.match(2398326)
    assert opener.call_count == 2 and [len(m.feed_headshots) for m in match.maps] == [10, 10]


def test_cooldown_and_history_filters_leave_receipts_and_budget_untouched(monkeypatch, tmp_path, capsys):
    db, client, _, _, _, _, calls, state, waits = scenario(monkeypatch, tmp_path, waiting=0)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cursor = db.con.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = None
    cursor.fetchone.return_value = (MID,)
    cursor.fetchall.return_value = []
    api.recover_api(db, "gaps", False, client, waits.append)
    assert not state and not waits and not calls and not client.scoreboards.called
    assert "outside this pass" in capsys.readouterr().out


def test_batch_refusal_is_distinct_and_stops_the_pass(monkeypatch, tmp_path, capsys):
    db, client, _, _, _, _, calls, state, waits = scenario(monkeypatch, tmp_path)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    cursor = db.con.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = None
    cursor.fetchone.return_value = (MID,)
    cursor.fetchall.return_value = [(MID, None, 5), (MID + 1, None, 0)]
    client.scoreboards.side_effect = CitoError("private", status=403)
    api.recover_api(db, "gaps", False, client, waits.append)
    client.scoreboards.assert_called_once_with([MID, MID + 1])
    assert not calls and not waits and not any(k.startswith("hs-api-check:") for k in state)
    log = capsys.readouterr().out
    assert "batch access refused" in log and "private" not in log
