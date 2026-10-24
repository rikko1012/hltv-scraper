"""Thunderpick partner odds for CS2 Scout: one read per run, retried on a 429 / 5xx / network error (no network here)."""

import gzip
import json
from datetime import datetime, timezone

from hltv_scraper import cli, thunderpick as tp

ODDS = json.dumps([{"id": 1, "teams": ["A", "B"]}, {"id": 2, "teams": ["C", "D"]}]).encode()
T0 = datetime(2026, 10, 16, 1, 0, tzinfo=timezone.utc)


def seq(*answers):
    calls = []

    def fetch(key):
        calls.append(key)
        a = answers[len(calls) - 1]
        if isinstance(a, Exception):
            raise a
        return a[0], a[1], T0, 120
    return fetch, calls


def test_one_ok_read_returns_every_event():
    fetch, calls = seq((200, ODDS))
    res = tp.read("k", fetch, sleep=lambda s: None)
    assert res["outcome"] == "ok" and res["events"] == 2 and res["body"] == ODDS and len(calls) == 1
    assert res["sent_at"] == T0 and len(res["sha256"]) == 64


def test_a_429_is_tried_again_after_a_pause_and_a_config_error_is_not():
    waits = []
    fetch, calls = seq((429, b""), (503, b""), (200, ODDS))
    res = tp.read("k", fetch, wait=20, sleep=waits.append)
    assert res["outcome"] == "ok" and len(calls) == 3 and waits == [20, 40]
    fetch, calls = seq((429, b""), (429, b""), (429, b""))
    res = tp.read("k", fetch, sleep=lambda s: None)
    assert res["outcome"] == "rate_limited" and res["status"] == 429 and res["body"] is None and len(calls) == 3
    fetch, calls = seq((401, b""), (200, ODDS))
    assert tp.read("k", fetch, sleep=lambda s: None)["outcome"] == "auth" and len(calls) == 1
    fetch, calls = seq(tp.NetworkError("URLError"), (200, b"{}"), (200, b"not json"))
    assert tp.read("k", fetch, sleep=lambda s: None)["outcome"] == "bad_json" and len(calls) == 3


def test_an_empty_list_is_tried_again_and_never_saved_as_ok():
    # 2026-10-23: 51 events at 22:38, an empty list at 23:08 - CS2 Scout would have used it as the newest odds
    waits = []
    fetch, calls = seq((200, b"[]"), (200, ODDS))
    res = tp.read("k", fetch, wait=20, sleep=waits.append)
    assert res["outcome"] == "ok" and res["events"] == 2 and len(calls) == 2 and waits == [20]
    fetch, calls = seq((200, b"[]"), (200, b"[]"), (200, b"[]"))
    res = tp.read("k", fetch, sleep=lambda s: None)
    assert res["outcome"] == "empty" and res["events"] == 0 and res["body"] is None and res["sha256"] is None
    assert len(calls) == 3


class Cur:
    def __init__(self, log):
        self.log = log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, args=None):
        self.log.append((sql, args))


class Con:
    def __init__(self):
        self.log = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return Cur(self.log)


def test_save_keeps_the_answer_as_received_and_prunes():
    con = Con()
    fetch, _ = seq((200, ODDS))
    tp.save(con, tp.read("k", fetch, sleep=lambda s: None), runner="run-1")
    (ins, args), (dele, keep) = con.log
    assert ins.startswith("INSERT INTO thunderpick_snapshots") and args[0] == T0 and args[3] == "ok" and args[4] == 2
    assert gzip.decompress(args[6]) == ODDS and args[8] == "run-1" and "k" not in [a for a in args if isinstance(a, str)]
    assert dele.startswith("DELETE FROM thunderpick_snapshots") and keep == (tp.KEEP_DAYS,)
    con = Con()
    fetch, _ = seq((429, b""))
    tp.save(con, tp.read("k", fetch, attempts=1, sleep=lambda s: None))
    assert con.log[0][1][3] == "rate_limited" and con.log[0][1][6] is None


def test_command_without_a_key_reads_nothing(monkeypatch):
    monkeypatch.delenv("THUNDERPICK_API_KEY", raising=False)
    monkeypatch.setattr(tp, "read", lambda *a, **k: (_ for _ in ()).throw(AssertionError("read without a key")))
    assert cli.main(["thunderpick"]) == 0
