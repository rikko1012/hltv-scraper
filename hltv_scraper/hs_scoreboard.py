"""Last resort for recent, played HLTV maps with missing headshot counts.

Only read a public CS2Observer result for a match URL already archived by
HLTV collection. The board publishes whole percentages. Never persist an
estimate, a global nickname mapping, or an official map_headshots row.
"""
import http.client
import json
import os
import re
import time
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path

from .hs_coverage import flag_regrade
from .parsers.common import make_soup

HOST = "www.cs2observer.com"
MAX_BYTES = 1_000_000
PREFIX = "self.__next_f.push("


class InvalidBoard(ValueError):
    """The expected result was served but its own payload is unusable."""


class Unavailable(OSError):
    """Stop the entire source on HTTP failures, including longer server holds."""

    def __init__(self, response):
        super().__init__("Public scoreboard unavailable")
        self.status = response.status
        self.until = 0
        raw = response.headers.get("Retry-After")
        if isinstance(raw, str):
            raw = raw.strip()
            try:
                if re.fullmatch("[0-9]+", raw):
                    self.until = int(time.time()) + int(raw) + 1
                else:
                    when = parsedate_to_datetime(raw)
                    if when.tzinfo is not None:
                        self.until = int(when.timestamp())
            except (ValueError, TypeError, OverflowError, OSError):
                pass


def result_path(mid, url):
    if type(mid) is not int or mid <= 0 or not isinstance(url, str):
        raise ValueError("Invalid match identity")
    link = re.fullmatch(rf"https://www\.hltv\.org/matches/{mid}/([a-z0-9][a-z0-9-]{{0,199}})", url)
    if not link:
        raise ValueError("Invalid HLTV match URL")
    return f"/result/{mid}/{link[1]}"


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate scoreboard field")
    return obj


def parse(html, mid, url):
    """Read inert JSON fragments only, without ever running page scripts."""
    canonical = f"https://{HOST}{result_path(mid, url)}"
    if not isinstance(html, str) or len(html) > MAX_BYTES:
        raise ValueError("Invalid result page size")
    soup = make_soup(html)
    if [tag.get("href") for tag in soup.select('link[rel="canonical"]')] != [canonical]:
        raise ValueError("Unexpected result page")
    pieces = []
    for tag in soup.find_all("script", src=False):
        text = tag.get_text().strip().removesuffix(";")
        if text.startswith(PREFIX + "[1,"):
            if not text.endswith(")"):
                raise ValueError("Incomplete scoreboard script")
            chunk = json.loads(text[len(PREFIX):-1])
            if len(chunk) != 2 or not isinstance(chunk[1], str):
                raise ValueError("Invalid scoreboard fragment")
            pieces.append(chunk[1])
    data = "".join(pieces)
    marker = '{"m":{"match_id":' + str(mid) + ',"url":'
    # A genuine, exact canonical result can be malformed or ambiguous. It is
    # never evidence for another series and must not disable all other reads.
    # Unknown markup, challenges and HTTP errors still stop the whole source.
    local = marker + json.dumps(url) in data and '"scraped_stats":' in data
    if local and data.count('{"match_id":') != 1:
        raise InvalidBoard("Ambiguous scoreboard")
    if data.count('{"match_id":') != 1 or marker not in data:
        raise ValueError("Missing or ambiguous result")
    try:
        envelope, _ = json.JSONDecoder(object_pairs_hook=_unique).raw_decode(data, data.index(marker))
    except (ValueError, RecursionError) as exc:
        if local:
            raise InvalidBoard("Malformed scoreboard") from exc
        raise
    detail = envelope["m"]
    if detail.get("url") != url:
        raise ValueError("Different HLTV match URL")
    return detail


def full_url(html, mid, url):
    """The match's current HLTV URL when the page only forwards a shortened one, else None.

    HLTV can archive a match without its event name (2401265, 2026-12-26:
    /dqzs-vs-kaleido). The board forwards that address to the full one. Accept
    the same match ID and the same slug with only an event name added.
    """
    prefix = f"0;url={result_path(mid, url)}-"
    tags = make_soup(html).select("meta#__next-page-redirect")
    target = tags[0].get("content") or "" if len(tags) == 1 else ""
    if not target.startswith(prefix):
        return None
    moved = f"{url}-{target.removeprefix(prefix)}"
    result_path(mid, moved)
    return moved


def fetch(mid, url, sleep=time.sleep):
    """Read one result. No HTTP redirects, API calls, cookies or credentials.

    A forwarded short address costs one more GET, never a third. The full page
    passes every check under its own URL before it stands for the archived one.
    """
    html = _get(mid, url)
    moved = full_url(html, mid, url)
    if not moved:
        return parse(html, mid, url)
    sleep(6)
    return dict(parse(_get(mid, moved), mid, moved), url=url)


def _get(mid, url):
    path = result_path(mid, url)
    with closing(http.client.HTTPSConnection(HOST, timeout=10)) as conn:
        conn.request("GET", path, headers={"Accept": "text/html", "User-Agent": "PropGrader/1.0"})
        with conn.getresponse() as response:
            if response.status in (404, 410) and not isinstance(response.headers.get("Retry-After"), str):
                raise FileNotFoundError("No public scoreboard")
            if response.status != 200 or response.headers.get_content_type() != "text/html":
                raise Unavailable(response)
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise OSError("Result page too large")
    return body.decode("utf-8")


def count_hs(kills, pct):
    """Invert nearest-whole percentages, including both half-point endpoints."""
    if (type(kills) is not int or kills < 0 or type(pct) is not int or not 0 <= pct <= 100
            or (kills == 0 and pct != 0)):
        raise ValueError("Missing or invalid kill count or percentage")
    # 2 * abs(100 * hs - pct * kills) <= kills, intersected with [0, kills].
    low = max(0, ((2 * pct - 1) * kills + 199) // 200)
    high = min(kills, (2 * pct + 1) * kills // 200)
    if low != high:
        raise ValueError("No unique integer headshot count")
    return low


def _name(value):
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError("Missing or malformed name")
    return value.casefold()


def _score(result, teams):
    if not isinstance(result, dict) or [_name(result.get(f"team{i}")) for i in (1, 2)] != teams:
        raise ValueError("Wrong teams")
    if result.get("forfeit", 0) != 0 or result.get("status", "completed") != "completed":
        raise ValueError("Unplayed or nonfinal result")
    scores = [result.get(f"score{i}") for i in (1, 2)]
    if any(type(s) is not int or s < 0 for s in scores):
        raise ValueError("Missing or invalid score")
    return scores


def verify_series(mid, url, day, detail, maps, scores):
    """Return team name -> HLTV team ID only for the exact finished series."""
    result_path(mid, url)
    if (not isinstance(detail, dict) or type(detail.get("match_id")) is not int
            or detail["match_id"] != mid or detail.get("url") != url or detail.get("date") != day.isoformat()
            or type(detail.get("forfeit")) is not int or detail["forfeit"] != 0
            or type(detail.get("scraped_stats")) is not int or detail["scraped_stats"] != 1
            or type(detail.get("ended_at")) is not int or detail["ended_at"] <= 0
            or detail.get("format") not in ("bo1", "bo3", "bo5")):
        raise ValueError("Unconfirmed match, date or status")
    played = detail.get("maps")
    pages = [m[2] for m in maps if m[2] is not None]
    if (not isinstance(played, list) or not 1 <= len(played) == len(maps) <= 5
            or len({m[1] for m in maps}) != len(maps) or len(set(pages)) != len(pages)):
        raise ValueError("Different played maps")
    teams = [_name(detail.get(f"team{i}")) for i in (1, 2)]
    ids = {_name(name): tid for mapid, tid, name, score in scores if mapid == 0}
    if (len(set(ids.values())) != 2 or set(ids) != set(teams)
            or any(type(tid) is not int or tid <= 0 for tid in ids.values())):
        raise ValueError("Missing or ambiguous HLTV team IDs")
    series = _score(detail, teams)
    expected = [(0, ids[t], t, s) for t, s in zip(teams, series)]
    wins = [0, 0]
    target = int(detail["format"][-1]) // 2 + 1
    for i, ((number, mapid, _, name), result) in enumerate(zip(maps, played), 1):
        rounds = _score(result, teams)
        board_map = _name(result.get("name"))
        if (number != i or mapid <= 0 or board_map.replace("dust 2", "dust2") != _name(name).replace("dust 2", "dust2")
                or max(wins) >= target or max(rounds) < 13 or abs(rounds[0] - rounds[1]) < 2):
            raise ValueError("Different map order or unfinished map")
        wins[rounds.index(max(rounds))] += 1
        expected.extend((mapid, ids[t], t, s) for t, s in zip(teams, rounds))
    actual = [(mapid, tid, _name(name), score) for mapid, tid, name, score in scores]
    if (max(wins) != target or series != (rounds if target == 1 else wins)
            or len(actual) != len(expected) or set(actual) != set(expected)):
        raise ValueError("Different map or series scores")
    return ids


def verify_board(board, ids, lineup):
    """Bind all ten unique names to numeric HLTV IDs on this map only."""
    if (not isinstance(board, list) or len(board) != 10 or len(lineup) != 10
            or len({row[0] for row in lineup}) != 10
            or any(sum(row[1] == tid for row in lineup) != 5 for tid in ids.values())):
        raise ValueError("Incomplete lineup")
    roster = {}
    for pid, tid, k, d, nick in lineup:
        if (type(pid) is not int or pid <= 0 or tid not in ids.values() or _name(nick) in roster
                or type(k) is not int or type(d) is not int or min(k, d) < 0):
            raise ValueError("Invalid HLTV roster")
        roster[_name(nick)] = (pid, tid, k, d)
    rows = []
    for row in board:
        if not isinstance(row, dict):
            raise ValueError("Invalid player row")
        player = roster.pop(_name(row.get("player")), None)
        if (not player or ids.get(_name(row.get("team"))) != player[1]
                or type(row.get("kills")) is not int or row["kills"] != player[2]
                or type(row.get("deaths")) is not int or row["deaths"] != player[3]):
            raise ValueError("Different player, team, kills or deaths")
        rows.append((*player[:3], count_hs(player[2], row.get("hs"))))
    if not any(r[3] for r in rows):
        raise ValueError("Empty headshot scoreboard")
    return rows


def apply(db, mid, detail, dry=True):
    """Return (saved, verified, matched official). Dry validation is read-only."""
    saved = verified = official = 0
    lock = "" if dry else " FOR SHARE"
    recent = "" if dry else " AND mo.date BETWEEN current_date-7 AND current_date"
    with db.con, db.con.cursor() as cur:
        cur.execute("""SELECT r.url,mo.date FROM raw_pages r JOIN match_overview mo USING(matchid)
                       WHERE mo.matchid=%s AND mo.source='hltv' AND mo.forfeited_maps=0"""
                    + recent + lock, (mid,))
        match = cur.fetchone()
        if not match:
            raise ValueError("No eligible HLTV match")
        cur.execute("""SELECT mm.number,mm.mapid,mm.mapstatsid,m.name FROM match_maps mm
                       JOIN maps m USING(mapid) WHERE matchid=%s ORDER BY mm.number""" + lock, (mid,))
        maps = cur.fetchall()
        cur.execute("""SELECT mapid,teamid,t.name,score FROM matches JOIN teams t USING(teamid)
                       WHERE matchid=%s AND sideid=0""" + lock, (mid,))
        ids = verify_series(mid, *match, detail, maps, cur.fetchall())
        for (number, mapid, sid, _), result in zip(maps, detail["maps"]):
            cur.execute("""SELECT ps.playerid,ps.teamid,ps.k,ps.d,p.name
                           FROM player_stats ps JOIN players p USING(playerid)
                           WHERE matchid=%s AND mapid=%s AND sideid=0""" + lock, (mid, mapid))
            lineup = cur.fetchall()
            rows = verify_board(result.get("board"), ids, lineup)
            verified += len(rows)
            cur.execute("""SELECT matchid,playerid,k,hs FROM map_headshots
                           WHERE mapstatsid=%s""" + lock, (sid,))
            known = set(cur.fetchall())
            if known - {(mid, pid, k, hs) for pid, _, k, hs in rows}:
                raise ValueError("Conflict with stored headshots")
            official += len(known)
            cur.execute("""SELECT matchid,playerid,teamid,k,d,hs FROM map_player_stats
                           WHERE mapstatsid=%s AND sideid=0""" + lock, (sid,))
            deaths = {pid: d for pid, _, _, d, _ in lineup}
            if set(cur.fetchall()) - {(mid, pid, tid, k, deaths[pid], hs) for pid, tid, k, hs in rows}:
                raise ValueError("Conflict with archived HLTV overview")
            written, _ = db.store_feed_hs(cur, mid, number, mapid, rows,
                                          dry=dry or len(known) == 10, source="cs2observer")
            saved += written
        if saved:
            flag_regrade(cur)
    return saved, verified, official


# Only request played maps with a complete official lineup and a real hole.
# A conflicting official row is not a hole. Don't poll it as one.
DUE = """
  AND mo.source='hltv' AND mo.forfeited_maps=0 AND mo.date BETWEEN current_date-7 AND current_date
  AND NOT EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=mm.matchid AND f.number=mm.number)
  AND EXISTS (SELECT FROM player_stats ps
              LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.playerid=ps.playerid
              WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
              HAVING count(*)=10 AND count(DISTINCT ps.playerid)=10
                 AND count(ps.k)=10 AND count(ps.d)=10 AND count(h.playerid)<10)
  AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='hs-scoreboard-check:'||mo.matchid
                  AND s.updated_at > now() - CASE WHEN mm.pending>0 OR p.prior>0
                  THEN interval '1 hour' ELSE interval '12 hours' END)
  AND NOT EXISTS (SELECT FROM scraper_state s WHERE s.key='hs-scoreboard-unavailable'
                  AND (s.updated_at > now()-interval '12 hours'
                       OR CASE WHEN s.value ~ '^until:[0-9]+$'
                          THEN substring(s.value from 7)::numeric > extract(epoch from now())
                          ELSE false END))
"""


def recover(db, gaps, dry=True, read=fetch, sleep=time.sleep):
    with db.con, db.con.cursor() as cur:
        cur.execute("WITH due AS (" + gaps + DUE + """)
            SELECT d.matchid,r.url FROM due d JOIN raw_pages r USING(matchid)
            ORDER BY d.waiting DESC,d.date DESC,d.matchid DESC LIMIT 3""")
        due = cur.fetchall()
        if due and not dry:
            # Bound the whole source even when several scans finish at once.
            cur.execute("""INSERT INTO scraper_state(key,value) VALUES ('hs-scoreboard-scan','checked')
                           ON CONFLICT(key) DO UPDATE SET updated_at=now()
                           WHERE scraper_state.updated_at <= now()-interval '10 minutes'""")
            if not cur.rowcount:
                return 0
    saved = 0
    for i, (mid, url) in enumerate(due):
        key = f"hs-scoreboard-check:{mid}"
        if not dry:
            db.set_state(key, "checked")
        try:
            result_path(mid, url)
        except ValueError:
            print("Skipping invalid archived match URL", mid)
            continue
        if i:
            sleep(6)
        try:
            detail = read(mid, url)
        except FileNotFoundError:
            print("Public result not listed", mid)
            continue
        except InvalidBoard:
            print("::warning::Rejected malformed result for this match", mid)
            if not dry:
                db.set_state(key, "invalid result")
            continue
        except (http.client.HTTPException, OSError, ValueError, RecursionError) as exc:
            reason = f"HTTP {exc.status}" if isinstance(exc, Unavailable) else type(exc).__name__
            print("::warning::Public results unavailable or unreadable. Pausing requests.", reason)
            if not dry:
                until = exc.until if isinstance(exc, Unavailable) else 0
                db.set_state("hs-scoreboard-unavailable", f"until:{until}" if until > 0 else str(mid))
            break
        try:
            added, verified, official = apply(db, mid, detail, dry)
        except ValueError as exc:
            print("::warning::Rejected public scoreboard", mid, str(exc))
            continue
        print("CS2Observer", mid, "verified", verified, "matched official", official, "saved", added)
        if added:
            Path("hs-updated").touch()
            saved += added
    return saved


if __name__ == "__main__":
    from .hs_recovery import Database, GAPS, report

    dry = os.getenv("HS_WRITE") != "1"
    db = Database({"dsn": os.environ["HLTV_DB_DSN"]}, waits=())
    if recover(db, GAPS, dry):
        report(db, dry)
