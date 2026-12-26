"""A public refusal stops all reads. A malformed exact result stays local."""
import json
from unittest.mock import MagicMock

import pytest

from hltv_scraper import hs_scoreboard as sb

MID = 2401265
URL = f"https://www.hltv.org/matches/{MID}/east-vs-west"


def exact_page(content, mid=MID):
    return (f'<link rel="canonical" href="https://www.cs2observer.com/result/{mid}/east-vs-west">'
            f'<script>self.__next_f.push([1,{json.dumps(content)}])</script>')


def fake_db():
    db = MagicMock()
    cur = db.con.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = [(MID, URL), (MID+1, URL.replace(str(MID), str(MID+1)))]
    cur.rowcount = 1
    return db


def test_malformed_exact_result_does_not_disable_other_verified_series(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    payload = json.dumps({"m":{"match_id":MID, "url":URL, "scraped_stats":1}}, separators=(",", ":"))
    db, calls, waits = fake_db(), [], []

    def read(mid, url):
        calls.append(mid)
        if mid == MID:
            return sb.parse(exact_page(payload+payload), mid, url)
        return {"checked":True}

    apply = MagicMock(return_value=(10, 10, 0))
    monkeypatch.setattr(sb, "apply", apply)
    assert sb.recover(db, "gaps", False, read, waits.append) == 10
    assert calls == [MID, MID+1] and waits == [6]
    apply.assert_called_once_with(db, MID+1, {"checked":True}, False)
    assert (tmp_path/"hs-updated").exists()
    db.set_state.assert_any_call(f"hs-scoreboard-check:{MID}", "invalid result")
    assert all(call.args[0] != "hs-scoreboard-unavailable" for call in db.set_state.call_args_list)
    with pytest.raises(sb.InvalidBoard):
        sb.parse(exact_page(payload[:-1]), MID, URL)


@pytest.mark.parametrize("text", ["Unavailable", exact_page("error"),
                                 exact_page('{"m":{"match_id":2401265,"url":"wrong","scraped_stats":1}}'),
                                 exact_page('{"m":{"match_id":2401265,"url":"' + URL + '","scraped_stats":1}}',
                                            MID+1)])
def test_unknown_html_preserves_source_pause_and_stops_immediately(text):
    db, calls = fake_db(), []

    def read(mid, url):
        calls.append(mid)
        return sb.parse(text, mid, url)

    assert sb.recover(db, "gaps", False, read, pytest.fail) == 0
    assert calls == [MID]
    db.set_state.assert_called_with("hs-scoreboard-unavailable", str(MID))
    assert "interval '12 hours'" in sb.DUE


@pytest.mark.parametrize("status,header,expected", [
    (403, None, str(MID)), (429, "86400", "until:1798416001"), (429, "bad", str(MID)),
    (503, "Sun, 27 Dec 2026 12:00:00 GMT", "until:1798372800"),
    (410, "86400", "until:1798416001"), (302, None, str(MID)), (401, None, str(MID))])
def test_http_pause_at_least_twelve_hours_and_honor_longer_retry_after(
        monkeypatch, capsys, status, header, expected):
    db, connect = fake_db(), MagicMock()
    monkeypatch.setattr(sb.time, "time", lambda: 1798329600.0)
    monkeypatch.setattr(sb.http.client, "HTTPSConnection", connect)
    result = connect.return_value.getresponse.return_value.__enter__.return_value
    result.status = status
    result.headers.get.return_value = header
    assert sb.recover(db, "gaps", False, sb.fetch, pytest.fail) == 0
    connect.assert_called_once()
    assert not result.read.called
    db.set_state.assert_called_with("hs-scoreboard-unavailable", expected)
    output = capsys.readouterr().out
    assert f"HTTP {status}" in output and "https://" not in output
    assert "extract(epoch from now())" in sb.DUE
