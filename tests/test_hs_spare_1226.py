"""One optional match in a background batch. No extra provider calls."""
import json
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest

from hltv_scraper import hs_backup as api
from hltv_scraper.sources.cito import CitoClient, CitoError
from test_hs_hosted_1226 import MID, MATCH, STATS, scenario

CHECK = f"hs-api-check:{MID}"


@pytest.mark.parametrize("kind", ["empty", "null", "no-budget", "minute", "unknown", "public", "wrong-map",
                                  "absent", "string", "false", "ineligible", "malformed", "tracked"])
def test_only_two_successful_empty_reads_can_enable_the_slot(tmp_path, monkeypatch, kind):
    db, client, d, rows, hits, _, calls, state, waits = scenario(
        monkeypatch, tmp_path, waiting=3 if kind == "tracked" else 0)
    d.update(resultType="played", statsEligible=True, isForfeit=False)
    played = d["maps"][0]
    played.update(status="completed", statsEligible=True, isForfeit=False, resultType="played")
    for r in rows + played["playerStats"]:
        r["headshots"] = None
    if kind == "empty":
        rows.clear()
        played["playerStats"].clear()
    elif kind == "no-budget":
        client.monthly_remaining = client.reserve
    elif kind == "minute":
        client.minute_remaining = 0
    elif kind == "unknown":
        client.monthly_remaining = None
    elif kind == "public":
        played["playerStats"][0]["headshots"] = 4
    elif kind == "wrong-map":
        rows[-1]["mapId"] = "other"
    elif kind == "absent":
        del rows[0]["headshots"]
    elif kind == "string":
        rows[0]["headshots"] = "7"
    elif kind == "false":
        rows[0]["headshots"] = False
    elif kind == "ineligible":
        played["statsEligible"] = False
    elif kind == "malformed":
        rows.append("invalid")
    api.recover_api(db, "gaps", False, client, waits.append)
    assert calls == [MATCH, STATS] and waits == [6.3] and not hits
    assert (state[CHECK] == api._EMPTY) == (kind in ("empty", "null"))


def batch_case(monkeypatch, tmp_path, *, size=2, urgent=0, balance=208):
    db, _, d, rows, hits, _, _, state, waits = scenario(monkeypatch, tmp_path, waiting=0)
    scheduled = [MID + 10 + i for i in range(size)]
    cursor = db.con.cursor.return_value.__enter__.return_value
    cursor.execute.side_effect = None
    cursor.fetchone.return_value = (MID,)
    cursor.fetchall.return_value = [(i, None, urgent if i == scheduled[0] else 0) for i in scheduled]
    state[CHECK] = api._EMPTY
    db.get_state.side_effect = lambda k: str(balance) if balance is not None else None
    claim = MagicMock(return_value=MID)
    monkeypatch.setattr(api, "_spare", claim)
    return db, d, hits, state, waits, scheduled, claim


@pytest.mark.parametrize("mode", ["ready", "missing", "partial", "conflict", "only-last-credit"])
def test_single_existing_batch_only_no_direct_calls(tmp_path, monkeypatch, mode):
    db, d, hits, state, waits, scheduled, claim = batch_case(monkeypatch, tmp_path, size=9)
    if mode == "partial":
        d["maps"][0]["playerStats"].pop()
    if mode == "conflict":
        d["maps"][0]["playerStats"][0]["kills"] += 1
    opener = MagicMock()
    response = opener.return_value.__enter__.return_value
    response.headers = {"X-Cito-Credits-Remaining": "80" if mode == "only-last-credit" else "207"}
    response.read.return_value = json.dumps({"success": True, "data": [] if mode == "missing" else [d]}).encode()
    client = CitoClient("fixture", reserve=80, opener=opener)
    def write(conn, mid, detail, rows, dry):
        assert conn is db and mid == MID and detail == d and not dry
        roster = [(p, 1 if p <= 5 else 2, p + 5) for p in range(1, 11)]
        hits.extend(api.verified(mid, 1, "Inferno", detail, rows, roster))
        return len(hits), 0
    monkeypatch.setattr(api, "apply", write)
    api.recover_api(db, "gaps", False, client, waits.append)
    assert opener.call_count == 1 and not waits and client.requests_made == 1
    url = urlsplit(opener.call_args.args[0].full_url)
    assert url.path.endswith("/cs2/matches")
    assert parse_qs(url.query)["ids"] == [",".join(f"cs2-match-{mid}" for mid in [*scheduled, MID])]
    assert len(hits) == (10 if mode in ("ready", "only-last-credit") else 0)
    assert (tmp_path / "hs-updated").exists() == bool(hits)
    assert not any(k == CHECK for (k, _), _kw in db.set_state.call_args_list)
    claim.assert_called_once_with(db, "gaps")


@pytest.mark.parametrize("code", [400, 404, 405, 403, 429, 503])
def test_batch_failure_cannot_turn_into_a_call_for_the_optional_id(monkeypatch, tmp_path, code):
    db, _, hits, state, waits, scheduled, _ = batch_case(monkeypatch, tmp_path)
    client = CitoClient("fixture", reserve=80, opener=pytest.fail)
    client.scoreboards = MagicMock(side_effect=CitoError("denied", status=code))
    client.get = MagicMock(side_effect=CitoError("not listed", status=404))
    api.recover_api(db, "gaps", False, client, waits.append)
    client.scoreboards.assert_called_once_with([*scheduled, MID])
    fallback = scheduled if code in (400, 404, 405) else []
    assert [c.args[0] for c in client.get.call_args_list] == [f"/cs2/matches/cs2-match-{m}" for m in fallback]
    assert not hits and waits == [6.3] * len(fallback)


@pytest.mark.parametrize("kind", ["urgent", "full", "single", "reserve", "no-receipt", "dry"])
def test_ordinary_traffic_has_priority(monkeypatch, tmp_path, kind):
    db, _, _, _, _, scheduled, claim = batch_case(monkeypatch, tmp_path, urgent=int(kind == "urgent"),
        size={"single": 1, "full": 10}.get(kind, 2), balance={"reserve": 80, "no-receipt": None}.get(kind, 208))
    client = CitoClient("fixture", reserve=80, opener=pytest.fail)
    client.scoreboards = MagicMock(return_value={})
    client.get = MagicMock(side_effect=CitoError("not listed", status=404))
    api.recover_api(db, "gaps", kind == "dry", client, pytest.fail)
    claim.assert_not_called()
    if kind == "single":
        client.get.assert_called_once_with(f"/cs2/matches/cs2-match-{scheduled[0]}")
    elif kind == "reserve":
        assert not client.get.called and not client.scoreboards.called
    else:
        client.scoreboards.assert_called_once_with(scheduled)
        client.get.assert_not_called()


def test_postgres_claim_preserves_original_clock_and_normal_pending_priority(db):
    from hltv_scraper.hs_recovery import GAPS
    from test_mapstats import _k27
    m, _ = _k27(db)
    key = f"hs-api-check:{m.match_id}"
    db.set_state(key, api._EMPTY)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date")
    for minutes in (59, 720, 61):
        with db.con, db.con.cursor() as cur:
            cur.execute("UPDATE scraper_state SET updated_at=now()-%s*interval '1 minute' WHERE key=%s RETURNING updated_at",
                        (minutes, key))
            original, = cur.fetchone()
        assert api._spare(db, GAPS) == (m.match_id if minutes == 61 else None)
    assert api._spare(db, GAPS) is None
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT value,updated_at FROM scraper_state WHERE key=%s", (key,))
        assert cur.fetchone() == ("checked", original)
        cur.execute("""INSERT INTO prop_grades(book,line_id,market,status,matchid)
                       VALUES ('pp','earlier','headshots','pending',%s)""", (m.match_id,))
        cur.execute("UPDATE scraper_state SET value=%s WHERE key=%s", (api._EMPTY, key))
    assert api._spare(db, GAPS) is None
