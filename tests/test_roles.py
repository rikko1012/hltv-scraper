import io
import json
import urllib.error
from datetime import date, timedelta

import pytest
from conftest import FakeFetcher, load

from hltv_scraper.parsers.weapons import WeaponsParseError, parse_weapons
from hltv_scraper.sources import liquipedia
from hltv_scraper.sources.liquipedia import LiquipediaClient, parse_page, parse_roles, same_team


# -- HLTV weapon pages -------------------------------------------------------------

def test_weapon_page_awp_kills():
    zywoo = parse_weapons(load("weapons_zywoo.html"))
    assert zywoo["awp"] == 291 and sum(zywoo.values()) == 811
    karrigan = parse_weapons(load("weapons_karrigan.html"))
    assert karrigan["awp"] == 3 and sum(karrigan.values()) == 329


def test_weapon_parser_rejects_other_pages():
    with pytest.raises(WeaponsParseError):
        parse_weapons("<html><title>Just a moment...</title></html>")
    with pytest.raises(WeaponsParseError):
        parse_weapons("<html><title>ZywOo weapon stats</title><body>changed layout</body></html>")


# -- Liquipedia ----------------------------------------------------------------------

AWPER = "{{Infobox player\n|id=ZywOo\n|team=Team Vitality\n|roles=awp,rifle\n}}\nText"
IGL = "{{Infobox player\n|id=karrigan\n|team=[[FaZe Clan|FaZe]]<ref>x</ref>\n|roles=igl, entry\n}}"
DISAMBIG = "{{Disambiguation}}\n* [[Zeus (Ukrainian player)]]\n* [[Zeus (Brazilian player)]]\n* [[Zeus (god)]]"


def test_parse_player_pages():
    r = parse_page("ZywOo", "ZywOo", AWPER)
    assert (r.status, r.wiki_team, r.roles) == ("ok", "Team Vitality", ["awp", "rifle"])
    r = parse_page("karrigan", "Karrigan", IGL)
    assert (r.wiki_team, r.roles) == ("FaZe", ["igl", "entry"])
    r = parse_page("zeus", "Zeus", DISAMBIG)
    assert r.status == "disambiguation"
    assert r.candidates == ("Zeus (Ukrainian player)", "Zeus (Brazilian player)")
    assert parse_page("x", None, None).status == "missing"
    assert parse_page("x", "X", "{{Infobox team\n|name=X\n}}").status == "no_infobox"
    assert parse_roles("AWPer / In-game leader, IGL") == ["awp", "igl"]


def test_team_matching():
    assert same_team("Vitality", "Team Vitality")
    assert same_team("FaZe", "FaZe Clan")
    assert same_team("Natus Vincere", "Natus Vincere")
    assert not same_team("Vitality", "G2 Esports")
    assert not same_team(None, "G2 Esports")


class FakeApi:
    """Answers MediaWiki queries from a {title: wikitext} dict; optionally fails first with a 429."""

    def __init__(self, pages, redirects=None, throttle_first=False):
        self.pages, self.redirects, self.throttle = pages, redirects or {}, throttle_first
        self.calls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        assert request.headers["User-agent"] == liquipedia.USER_AGENT
        assert "action=parse" not in url
        self.calls.append(url)
        if self.throttle:
            self.throttle = False
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {"Retry-After": "7"}, None)
        from urllib.parse import parse_qs, urlparse
        titles = parse_qs(urlparse(url).query)["titles"][0].split("|")
        redirects, pages = [], {}
        for i, t in enumerate(titles):
            name = t.replace("_", " ")
            if name in self.redirects:
                redirects.append({"from": name, "to": self.redirects[name]})
                name = self.redirects[name]
            if name in self.pages:
                pages[str(i)] = {"title": name, "revisions": [{"slots": {"main": {"*": self.pages[name]}}}]}
            else:
                pages[str(-i - 1)] = {"title": name, "missing": ""}
        body = json.dumps({"query": {"redirects": redirects, "pages": pages}}).encode()
        response = io.BytesIO(body)
        response.headers = {}
        return response


def client(api, waits=None):
    clock = iter(range(0, 10_000, 3))  # 3 s between calls: no pacing sleeps needed
    return LiquipediaClient(opener=api, sleep=(waits.append if waits is not None else lambda s: None),
                            clock=lambda: next(clock))


def test_liquipedia_client_batches_redirects_and_disambiguation():
    pages = {
        "ZywOo": AWPER, "Karrigan": IGL, "Zeus": DISAMBIG,
        "Zeus (Ukrainian player)": "{{Infobox player\n|team=Monte\n|roles=igl\n}}",
        "Zeus (Brazilian player)": "{{Infobox player\n|team=Fluxo\n|roles=awp\n}}",
        "Dev1ce": "{{Infobox player\n|team=100 Thieves\n|roles=awp\n}}",
    }
    api = FakeApi(pages, redirects={"Device": "Dev1ce"})
    names = ["ZywOo", "karrigan", "zeus", "device", "nobody"] + [f"p{i}" for i in range(50)]
    out = client(api).players(names, teams={"zeus": "Monte", "ZywOo": "Vitality"})
    by = {r.nickname: r for r in out}
    assert len(out) == len(names) and len(api.calls) == 3  # 2 batches of <= 50 + the disambiguation lookup
    assert by["ZywOo"].roles == ["awp", "rifle"]
    assert by["karrigan"].roles == ["igl", "entry"]
    assert (by["zeus"].status, by["zeus"].wiki_title, by["zeus"].roles) == ("ok", "Zeus (Ukrainian player)", ["igl"])
    assert (by["device"].wiki_title, by["device"].roles) == ("Dev1ce", ["awp"])
    assert by["nobody"].status == "missing"


def test_liquipedia_client_waits_when_throttled():
    waits = []
    out = client(FakeApi({"ZywOo": AWPER}, throttle_first=True), waits).players(["ZywOo"])
    assert out[0].roles == ["awp", "rifle"]
    assert 7.0 in waits  # honoured Retry-After


# -- database + pipeline ------------------------------------------------------------

def test_roles_and_weapons_in_the_database(db):
    from test_db import seeded

    from hltv_scraper import pipeline

    seeded(db)
    players = db.recent_players(days=100000)
    assert len(players) == 10
    (pid1, nick1, team1), (pid2, nick2, _) = players[0], players[-1]

    # roles: one player's Liquipedia page matches his team, the other's names another team
    pages = {liquipedia.title_of(nick1).replace("_", " "): f"{{{{Infobox player\n|team={team1}\n|roles=igl\n}}}}",
             liquipedia.title_of(nick2).replace("_", " "): "{{Infobox player\n|team=Somebody Else\n|roles=awp\n}}"}
    assert pipeline.refresh_roles(db, client=client(FakeApi(pages)), days=100000) == 10
    assert pipeline.refresh_roles(db, client=client(FakeApi(pages)), days=100000) == 0  # not due again yet
    roles = db.frame("SELECT playerid, roles, is_igl, is_awper, team_match, status FROM player_roles").set_index("playerid")
    assert len(roles) == 10
    assert roles.loc[pid1].tolist() == ["igl", True, False, True, "ok"]
    assert roles.loc[pid2].tolist() == ["awp", False, True, False, "ok"]

    # weapons: two pages load, the other players' pages fail and are retried later
    from datetime import timedelta

    today, days = date(2026, 10, 7), 100000
    start = today - timedelta(days=days)
    assert len(db.weapons_todo(days=days)) == 10
    pages = {pipeline.weapons_url(pid1, nick1, start, today): load("weapons_karrigan.html"),
             pipeline.weapons_url(pid2, nick2, start, today): load("weapons_zywoo.html")}
    stored, failed = pipeline.scrape_weapons(db, lambda: FakeFetcher(pages), days=days, today=today,
                                             give_up_after=99)
    assert (stored, failed) == (2, 8)
    assert db.weapons_todo(days=days) == []  # stored: fresh for a week; failed: wait an hour
    awp = db.frame("SELECT playerid, kills, awp_kills, awp_share, is_igl, is_awper FROM player_awp").set_index("playerid")
    assert awp.loc[pid2, ["kills", "awp_kills"]].tolist() == [811, 291]
    assert float(awp.loc[pid2, "awp_share"]) == 0.359
    assert awp.loc[pid1, ["kills", "awp_kills"]].tolist() == [329, 3]
    assert bool(awp.loc[pid1, "is_igl"]) and bool(awp.loc[pid2, "is_awper"])

    # time budget: nothing read once it is used up
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE weapons_status SET not_before = NULL")
    ticks = iter([0, 1000])
    assert pipeline.scrape_weapons(db, lambda: FakeFetcher(pages), days=days, today=today,
                                   max_seconds=10, clock=lambda: next(ticks)) == (0, 0)


def test_awp_summary(db):
    from test_db import seeded

    seeded(db)
    (p1, *_), (p2, *_) = db.recent_players(days=100000)[:2]
    db.save_weapons(p1, {"awp": 291, "ak47": 520}, date(2026, 7, 9), date(2026, 10, 7))
    db.save_weapons(p2, {"awp": 3, "ak47": 326}, date(2026, 7, 9), date(2026, 10, 7))
    assert sorted(db.awp_summary()) == [("<10%", None, 1), (">=25%", None, 1)]


def test_weapons_are_read_again_after_a_new_match_and_board_players_go_first(db):
    """2026-12-05: Leen and next1me were read on Nov 29 and kept those numbers through the
    matches they played after it (weekly refresh only), while they were on the props board."""
    from test_db import seeded

    seeded(db)  # one match, ten players, played on the match's date
    players = db.recent_players(days=100000)
    ids = [pid for pid, _, _ in players]
    played = db.frame("SELECT max(date) AS d FROM match_overview")["d"][0]
    with db.con, db.con.cursor() as cur:
        # all read two days ago, i.e. after the match: nothing is due (the weekly rule still holds)
        cur.executemany("INSERT INTO weapons_status (playerid, fetched_at) VALUES (%s, now() - interval '2 days')",
                        [(pid,) for pid in ids])
        cur.execute("UPDATE match_overview SET date = (now() - interval '3 days')::date")
        # and their last-7-days page read after that match (rr-1205: otherwise the week is due, see below)
        cur.executemany("INSERT INTO player_weapon_kills_recent VALUES (%s, 'ak47', 50, current_date - 9, current_date - 2)",
                        [(pid,) for pid in ids])
    assert db.weapons_todo(days=100000) == []

    with db.con, db.con.cursor() as cur:  # they play again today
        cur.execute("UPDATE match_overview SET date = current_date")
    due = db.weapons_todo(days=100000)
    assert sorted(pid for pid, _ in due) == sorted(ids)

    with db.con, db.con.cursor() as cur:  # a read 2 hours ago is not repeated on every scan
        cur.execute("UPDATE weapons_status SET fetched_at = now() - interval '2 hours'")
    assert db.weapons_todo(days=100000) == []

    with db.con, db.con.cursor() as cur:  # players on the props board are read first
        cur.execute("UPDATE weapons_status SET fetched_at = now() - interval '2 days' + (playerid % 7) * interval '1 minute'")
        last_nick = players[-1][1]
        cur.execute("INSERT INTO prop_lines (book, line_id, start_time, player, market, maps, line) VALUES "
                    "('prizepicks', '1', now() + interval '3 hours', %s, 'kills', '1-2', 30.5), "
                    "('underdog', '2', now() - interval '1 day', %s, 'kills', '1-2', 30.5)",
                    (last_nick.upper(), players[0][1]))  # the second line's match has started: not the board
    due = db.weapons_todo(days=100000)
    assert due[0][0] == players[-1][0] and len(due) == len(ids)
    assert played is not None

    with db.con, db.con.cursor() as cur:  # a never-read player waits behind the board player (2026-12-05: the
        cur.execute("DELETE FROM weapons_status WHERE playerid = %s", (players[1][0],))  # budget went to new names)
    due = db.weapons_todo(days=100000)
    assert [pid for pid, _ in due[:2]] == [players[-1][0], players[1][0]]


# -- this week's weapon page (2026-12-05: next1me / leen swapped roles on Nov 15) ----------------------

class _RecentDB:
    def __init__(self):
        self.saved = []

    def save_weapons_recent(self, player_id, kills, start, end):
        self.saved.append((player_id, kills, start, end))


EMPTY_WEAPONS = "<html><title>next1me weapon stats</title><body><div class='stats-rows'></div></body></html>"


def test_recent_weapons_page_is_read_for_the_last_7_days():
    from datetime import timedelta

    from hltv_scraper import pipeline

    end = date(2026, 12, 5)
    url = pipeline.weapons_url(21780, "next1me", end - timedelta(days=7), end)
    assert url.endswith("/21780/next1me?startDate=2026-11-28&endDate=2026-12-05")
    db = _RecentDB()
    assert pipeline.read_recent_weapons(db, FakeFetcher({url: load("weapons_karrigan.html")}), 21780, "next1me", end, 7)
    assert db.saved[0][0] == 21780 and db.saved[0][1]["awp"] == 3 and db.saved[0][2:] == (date(2026, 11, 28), end)


def test_recent_weapons_no_kills_clears_and_a_failed_read_keeps():
    from datetime import timedelta

    from hltv_scraper import pipeline

    end = date(2026, 12, 5)
    url = pipeline.weapons_url(1, "p", end - timedelta(days=7), end)
    db = _RecentDB()
    assert pipeline.read_recent_weapons(db, FakeFetcher({url: EMPTY_WEAPONS}), 1, "p", end, 7)
    assert db.saved == [(1, {}, date(2026, 11, 28), end)]               # no kills this week: rows cleared
    db = _RecentDB()
    assert not pipeline.read_recent_weapons(db, FakeFetcher({}), 1, "p", end, 7)        # fetch failed
    assert not pipeline.read_recent_weapons(db, FakeFetcher({url: "<html><title>Just a moment...</title></html>"}), 1, "p", end, 7)
    assert db.saved == []                                                # kept as stored


def test_recent_weapons_in_the_database(db):
    from datetime import timedelta

    from test_db import seeded

    from hltv_scraper import pipeline

    seeded(db)
    (pid1, nick1, _), (pid2, nick2, _) = db.recent_players(days=100000)[:2]
    with db.con, db.con.cursor() as cur:   # they played this week (only then is the 7-day page read)
        cur.execute("UPDATE match_overview SET date = current_date - 1")
    today, days = date.today(), 100000
    pages = {pipeline.weapons_url(pid1, nick1, today - timedelta(days=days), today): load("weapons_zywoo.html"),
             pipeline.weapons_url(pid1, nick1, today - timedelta(days=7), today): load("weapons_karrigan.html"),
             pipeline.weapons_url(pid2, nick2, today - timedelta(days=days), today): load("weapons_karrigan.html")}
    stored, _ = pipeline.scrape_weapons(db, lambda: FakeFetcher(pages), days=days, today=today, give_up_after=99)
    assert stored == 2                                                   # pid2's missing 7-day page: 90-day kept
    awp = db.frame("SELECT playerid, kills, awp_kills, awp_share, start_date, end_date FROM player_awp_recent").set_index("playerid")
    assert list(awp.index) == [pid1]
    assert awp.loc[pid1, ["kills", "awp_kills"]].tolist() == [329, 3]   # this week: rifle; 90 days: the AWP
    assert (awp.loc[pid1, "start_date"], awp.loc[pid1, "end_date"]) == (today - timedelta(days=7), today)
    assert float(db.frame("SELECT awp_share FROM player_awp WHERE playerid = %s" % pid1)["awp_share"][0]) == 0.359
    db.save_weapons_recent(pid1, {}, today - timedelta(days=7), today)
    assert db.frame("SELECT * FROM player_awp_recent").empty



def test_a_player_without_this_weeks_read_is_due(db):
    """rr-1205: next1me / leen were read at 20:41Z on Dec 5, before the 7-day page existed - they must not wait for
    their next match or a week for it; once read, the week is not read again until he plays again."""
    from test_db import seeded

    seeded(db)
    ids = [pid for pid, _, _ in db.recent_players(days=100000)]
    with db.con, db.con.cursor() as cur:
        cur.executemany("INSERT INTO weapons_status (playerid, fetched_at) VALUES (%s, now() - interval '7 hours')", [(pid,) for pid in ids])
        cur.execute("UPDATE match_overview SET date = current_date - 2")
    assert sorted(pid for pid, _ in db.weapons_todo(days=100000)) == sorted(ids)     # no week read yet
    assert db.weapons_todo(days=100000, week_wait_hours=8) == []                    # read 7 h ago: wait
    for pid in ids:
        db.save_weapons_recent(pid, {"ak47": 40}, date.today() - timedelta(days=7), date.today())
    assert db.weapons_todo(days=100000) == []                                        # this week read
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date = current_date - 20")
        cur.execute("DELETE FROM player_weapon_kills_recent")
    assert db.weapons_todo(days=100000) == []                                        # not played this week


class _WeekDB:
    """scrape_weapons against a stub: who played this week decides who gets a 7-day page"""
    def __init__(self, todo, week):
        self.todo, self.week, self.saved, self.recent = todo, week, [], []

    def weapons_todo(self, **k):
        return self.todo

    def played_within(self, days):
        return self.week

    def save_weapons(self, pid, kills, start, end):
        self.saved.append(pid)

    def save_weapons_recent(self, pid, kills, start, end):
        self.recent.append(pid)

    def mark_weapons_failed(self, *a, **k):
        pass

    def awp_summary(self):
        return []


def test_the_week_page_is_read_only_for_players_who_played_this_week():
    from hltv_scraper import pipeline

    end = date(2026, 12, 5)
    pages = {pipeline.weapons_url(pid, n, end - timedelta(days=d), end): load("weapons_karrigan.html")
             for pid, n in ((1, "a"), (2, "b")) for d in (90, 7)}
    f = FakeFetcher(pages)
    db = _WeekDB([(1, "a"), (2, "b")], week={2})
    assert pipeline.scrape_weapons(db, lambda: f, today=end) == (2, 0)
    assert db.saved == [1, 2] and db.recent == [2]
    assert not any("startDate=2026-11-28" in u and "/1/a?" in u for u in f.requested)
