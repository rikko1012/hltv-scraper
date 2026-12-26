"""Public result pages are eligible only with an independent, exact HLTV match."""
import json
from datetime import date
from unittest.mock import MagicMock

import pytest

from hltv_scraper import hs_scoreboard as sb
from hltv_scraper.hs_recovery import GAPS
from hltv_scraper.models import MapPlayed, MapScore, Match, PlayerStat, Team

MID = 2400001
URL = f"https://www.hltv.org/matches/{MID}/east-vs-west"
DAY = date(2026, 12, 25)
MAPS = [(1, 7, 81, "Inferno"), (2, 4, 82, "Dust 2")]
SCORES = [(0, 11, "East", 0), (0, 22, "West", 2),
          (7, 11, "East", 9), (7, 22, "West", 13),
          (4, 11, "East", 13), (4, 22, "West", 16)]
LINEUP = [(100 + i, 11 if i <= 5 else 22, 10, i, f"nick{i}") for i in range(1, 11)]


def result():
    def board():
        return [dict(player=nick.upper(), team="East" if tid == 11 else "West", kills=k, deaths=d, hs=50)
                for _, tid, k, d, nick in reversed(LINEUP)]
    teams = dict(team1="East", team2="West")
    return dict(match_id=MID, url=URL, date=DAY.isoformat(), format="bo3", forfeit=0,
                scraped_stats=1, ended_at=1798213570296, score1=0, score2=2, **teams, maps=[
                    dict(name="Inferno", **teams, score1=9, score2=13, board=board()),
                    dict(name="Dust2", **teams, score1=13, score2=16, board=board())])


def page(data):
    def fragment(s):
        return "<script>self.__next_f.push([1," + json.dumps(s) + "])</script>"
    return (f'<link rel="canonical" href="https://www.cs2observer.com/result/{MID}/east-vs-west">'
            '<script src="/other.js"></script><script>unrelated()</script>'
            + fragment('{"m":' + data[:15]) + fragment(data[15:] + "}"))


def test_json_only_exact_identity_and_no_ambiguous_result():
    data = json.dumps(result(), separators=(",", ":"))
    assert sb.parse(page(data), MID, URL) == result()
    for bad in [page(data + data), page(data.replace(URL, URL + "-wrong")), page(data[:-1]),
                page(data.replace('"forfeit":0', '"forfeit":1,"forfeit":0')),
                page(data).replace("east-vs-west", "west-vs-east", 1),
                page(data).replace("])</script>", "]);arbitrary()</script>"),
                page(data.replace(str(MID), "2400002")), "<html>Unavailable</html>"]:
        with pytest.raises(ValueError):
            sb.parse(bad, MID, URL)


def test_public_get_only_bounded_and_no_redirect(monkeypatch):
    connect = MagicMock()
    monkeypatch.setattr(sb.http.client, "HTTPSConnection", connect)
    for bad in [URL + "?x", URL + "/../api", URL + "%2f", URL + "#fragment", URL + "\n",
                URL.replace("www.", ""), URL.replace("https://", "http://"),
                URL.replace("www.hltv.org", "localhost"), URL.replace(str(MID), "2400002")]:
        with pytest.raises(ValueError):
            sb.fetch(MID, bad)
    connect.assert_not_called()
    conn = connect.return_value
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.headers.get_content_type.return_value = "text/html"
    response.read.return_value = page(json.dumps(result(), separators=(",", ":"))).encode()
    assert sb.fetch(MID, URL) == result()
    connect.assert_called_once_with("www.cs2observer.com", timeout=10)
    assert conn.request.call_args.args == ("GET", f"/result/{MID}/east-vs-west")
    response.read.assert_called_once_with(sb.MAX_BYTES + 1)
    response.read.return_value = b"x" * (sb.MAX_BYTES + 1)
    with pytest.raises(OSError):
        sb.fetch(MID, URL)
    for code in [301, 302, 401, 403, 404, 410, 429, 500]:
        response.status = code
        conn.reset_mock()
        with pytest.raises(FileNotFoundError if code in (404, 410) else OSError):
            sb.fetch(MID, URL)
        assert conn.request.call_count == 1 and not response.read.called


def test_shortened_archived_url_follows_the_same_match_once(monkeypatch):
    """HLTV archived 2401265 as /dqzs-vs-kaleido; the board forwards that to the full address."""
    full = URL + "-winter-cup-2026"

    def forward(target):
        return (f'<meta id="__next-page-redirect" http-equiv="refresh" content="0;url={target}"/>'
                + page(json.dumps(dict(result(), url=full), separators=(",", ":"))).split(">", 1)[1])

    short = forward(f"/result/{MID}/east-vs-west-winter-cup-2026")
    whole = page(json.dumps(dict(result(), url=full), separators=(",", ":"))).replace(
        'east-vs-west">', 'east-vs-west-winter-cup-2026">', 1)
    pages, asked, waits = {URL: short, full: whole}, [], []
    monkeypatch.setattr(sb, "_get", lambda mid, url: asked.append(url) or pages[url])
    assert sb.fetch(MID, URL, waits.append) == result()
    assert asked == [URL, full] and waits == [6]
    # A second forward is never followed.
    pages[full] = forward(f"/result/{MID}/east-vs-west-winter-cup-2026-again")
    with pytest.raises(ValueError):
        sb.fetch(MID, URL, waits.append)
    assert asked[2:] == [URL, full]
    # Another match, other teams, another site or an odd address is not followed at all.
    for target in ["/result/2400002/east-vs-west-winter-cup", f"/result/{MID}/west-vs-east-cup",
                   f"/result/{MID}/east-vs-westside", f"/result/{MID}/east-vs-west-/../../api",
                   f"https://example.com/result/{MID}/east-vs-west-cup", f"/result/{MID}/east-vs-west"]:
        pages[URL] = forward(target)
        asked.clear()
        with pytest.raises(ValueError):
            sb.fetch(MID, URL, waits.append)
        assert asked == [URL]


def test_one_unreadable_page_does_not_stop_the_other_matches(db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    good = seed(db)
    seed(db, MID + 1)

    def read(mid, url):
        if mid == MID + 1:
            raise ValueError("Unexpected result page")
        return good

    assert sb.recover(db, GAPS, False, read, lambda _: None) == 20
    assert not db.get_state("hs-scoreboard-unavailable")


def test_exact_inverse_including_rounded_ties_and_long_overtimes():
    for kills in range(1, 221):
        for pct in range(101):
            allowed = [h for h in range(kills + 1) if 2 * abs(100 * h - pct * kills) <= kills]
            if len(allowed) == 1:
                assert sb.count_hs(kills, pct) == allowed[0]
            else:
                with pytest.raises(ValueError):
                    sb.count_hs(kills, pct)
    assert sb.count_hs(0, 0) == 0
    for pair in [(0, None), (0, 50), (True, 100), (False, 0), (4, True), (4, 50.0),
                 (-1, 0), (2, -1), (3, 101), (2, "50"), (None, 100)]:
        with pytest.raises(ValueError):
            sb.count_hs(*pair)


def test_series_requires_both_ids_date_score_and_exact_order():
    d = result()
    assert sb.verify_series(MID, URL, DAY, d, MAPS, SCORES[::-1]) == {"east": 11, "west": 22}
    for changes in [dict(match_id=MID + 1), dict(url=URL + "-other"), dict(date="2026-12-24"),
                    dict(team1="Other"), dict(team2="east"), dict(score1=False), dict(score1=1),
                    dict(forfeit=1), dict(scraped_stats=0), dict(ended_at=None), dict(format="bo5"),
                    dict(maps=d["maps"][::-1]), dict(maps=d["maps"][:1]), dict(maps=[None, None])]:
        with pytest.raises(ValueError):
            sb.verify_series(MID, URL, DAY, dict(d, **changes), MAPS, SCORES)
    for changes in [dict(name="Cache"), dict(team2="East"), dict(score2=None), dict(score1=10),
                    dict(forfeit=1), dict(status="live")]:
        d = result()
        d["maps"][0].update(changes)
        with pytest.raises(ValueError):
            sb.verify_series(MID, URL, DAY, d, MAPS, SCORES)
    for bad in [SCORES[1:], [(0, 22, "East", 0), *SCORES[1:]], [*SCORES[:-1], (4, 99, "West", 16)]]:
        with pytest.raises(ValueError):
            sb.verify_series(MID, URL, DAY, result(), MAPS, bad)
    with pytest.raises(ValueError):
        sb.verify_series(MID, URL, DAY, result(), [MAPS[0], (2, 4, 81, "Dust 2")], SCORES)
    single = dict(result(), format="bo1", score1=9, score2=13, maps=result()["maps"][:1])
    one = [(0, 11, "East", 9), (0, 22, "West", 13), *SCORES[2:4]]
    assert sb.verify_series(MID, URL, DAY, single, MAPS[:1], one) == {"east": 11, "west": 22}


def test_board_requires_ten_unique_names_numeric_ids_and_every_kill_and_death():
    rows = result()["maps"][0]["board"]
    ids = {"east": 11, "west": 22}
    assert sorted(sb.verify_board(rows, ids, LINEUP)) == [(p, t, k, 5) for p, t, k, _, _ in LINEUP]
    for change in [dict(player="nick9"), dict(player="unknown"), dict(team="East"),
                   dict(kills=11), dict(deaths=9), dict(deaths=10.0), dict(hs=22), dict(hs=None)]:
        with pytest.raises(ValueError):
            sb.verify_board([dict(rows[0], **change), *rows[1:]], ids, LINEUP)
    for bad in [rows[:-1], [None, *rows[1:]], [dict(row, hs=0) for row in rows]]:
        with pytest.raises(ValueError):
            sb.verify_board(bad, ids, LINEUP)
    for bad in [LINEUP[:-1], [LINEUP[1], *LINEUP[1:]],
                [(101, 11, 10, 1, "NICK10"), *LINEUP[1:]], [("101", 11, 10, 1, "nick1"), *LINEUP[1:]]]:
        with pytest.raises(ValueError):
            sb.verify_board(rows, ids, bad)


def seed(db, mid=MID):
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT current_date")
        today = cur.fetchone()[0]
    m = Match(mid, today, "Event", Team(11, "East"), Team(22, "West"))
    names = {mapid: name for _, mapid, _, name in MAPS}
    m.maps = [MapPlayed(name, n, sid + (mid-MID)*10) for n, _, sid, name in MAPS]
    m.players = {p: nick for p, _, _, _, nick in LINEUP}
    m.scores = [MapScore(tid, names.get(mapid, "All"), "total", s) for mapid, tid, _, s in SCORES]
    m.player_stats = [PlayerStat(p, t, name, "total", k, d)
                      for name in names.values() for p, t, k, d, _ in LINEUP]
    url = URL.replace(str(MID), str(mid))
    db.save_match(m, html="fixture", url=url)
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM scraper_state WHERE key='hs:regrade'")
    return dict(result(), match_id=mid, url=url, date=today.isoformat())


def test_read_only_comparison_then_write_only_missing_map(db, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    d = seed(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("""INSERT INTO map_headshots SELECT 81,matchid,playerid,k,5
                       FROM player_stats WHERE mapid=7""")
    db.con.set_session(readonly=True)
    try:
        assert sb.apply(db, MID, d) == (0, 20, 10)
    finally:
        db.con.set_session(readonly=False)
    assert not db.get_state("hs:regrade")
    assert sb.recover(db, GAPS, False, lambda mid, url: d) == 10
    assert (tmp_path / "hs-updated").exists()
    revision = db.get_state("hs:regrade")
    assert revision and sb.apply(db, MID, d, False) == (0, 20, 10)
    assert db.get_state("hs:regrade") == revision
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT number,source,count(*),sum(hs) FROM feed_map_hs GROUP BY number,source")
        assert cur.fetchall() == [(2, "cs2observer", 10, 50)]
        cur.execute("SELECT count(*) FROM map_headshots")
        assert cur.fetchone() == (10,)
        cur.execute(GAPS)
        assert not cur.fetchall()
        cur.execute("SELECT hs_1_2 FROM player_series")
        assert cur.fetchall() == [(10,)] * 10
        # A later official overview can still replace the backup in every grade.
        cur.execute("INSERT INTO map_headshots VALUES (82,%s,101,10,6)", (MID,))
        cur.execute("SELECT hs_1_2 FROM player_series WHERE playerid=101")
        assert cur.fetchone() == (11,)
    with pytest.raises(ValueError):
        sb.apply(db, MID, d, False)
    assert db.get_state("hs:regrade") == revision


@pytest.mark.parametrize("conflict", ["official", "feed", "archived", "board"])
def test_last_map_conflict_rolls_back_the_entire_series(db, tmp_path, monkeypatch, conflict):
    monkeypatch.chdir(tmp_path)
    d = seed(db)
    with db.con, db.con.cursor() as cur:
        if conflict == "official":
            cur.execute("INSERT INTO map_headshots VALUES (82,%s,101,10,6)", (MID,))
        elif conflict == "feed":
            cur.execute("INSERT INTO feed_map_hs VALUES (%s,2,4,101,11,10,6)", (MID,))
        elif conflict == "archived":
            cur.execute("""INSERT INTO map_player_stats(mapstatsid,matchid,playerid,teamid,sideid,k,hs,d)
                           VALUES (82,%s,101,11,0,10,6,1)""", (MID,))
        else:
            d["maps"][-1]["board"][-1]["deaths"] += 1
    assert sb.recover(db, GAPS, False, lambda mid, url: d) == 0
    assert not (tmp_path / "hs-updated").exists() and not db.get_state("hs:regrade")
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT source,hs FROM feed_map_hs")
        assert cur.fetchall() == ([("cito", 6)] if conflict == "feed" else [])


def test_recent_only_read_limit_spacing_cooldown_and_stop_on_refusal(db):
    for n in range(6):
        seed(db, MID + n)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date=current_date-8 WHERE matchid=%s", (MID + 5,))
        cur.execute("UPDATE match_overview SET source='cito' WHERE matchid=%s", (MID + 4,))
    calls, waits = [], []

    def missing(mid, url):
        calls.append(mid)
        raise FileNotFoundError()

    def refused(mid, url):
        calls.append(mid)
        raise OSError()

    assert sb.recover(db, GAPS, False, missing, waits.append) == 0
    assert calls == [MID + 3, MID + 2, MID + 1] and waits == [6, 6]
    assert sb.recover(db, GAPS, False, missing, waits.append) == 0
    assert len(calls) == 3
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE scraper_state SET updated_at=now()-interval '11 minutes' WHERE key='hs-scoreboard-scan'")
    assert sb.recover(db, GAPS, False, refused, waits.append) == 0
    assert calls[-1] == MID
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM scraper_state WHERE key LIKE 'hs-scoreboard-%' AND key!='hs-scoreboard-unavailable'")
    assert sb.recover(db, GAPS, False, missing, waits.append) == 0
    assert len(calls) == 4 and not db.get_state("hs:regrade")
