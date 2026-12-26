"""Temporary read-only public match audit. No downloads, writes, line IDs or player labels.

Run in a reviewed checkout, optionally passing props-data's history.csv for
pregame roster counts. Output is limited to affected December fixtures.
"""
import gzip
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path.cwd()))
from hltv_scraper.db import Database
from hltv_scraper.parsers.common import make_soup
from hltv_scraper.props.grade import name_key, team_key, opponent_fit, name_fit

PRIMARY = {2401325, 2401328, 2400717, 2400707, 2401369, 2401038, 2401331, 2401311, 2400698, 2401275}
OTHERS = {2401099, 2400960, 2401100, 2400842, 2400940, 2400967, 2401256, 2401107, 2401122, 2401329,
          2401386, 2401388, 2400829, 2400859, 2400944, 2400716, 2401250, 2401022, 2400968, 2400949, 2401185}
STAGE = "initialization"


def utc(stamp):
    return stamp.astimezone(timezone.utc).strftime("%m-%dT%H:%M:%SZ") if stamp else None


def public(s):
    return re.sub("[^a-zA-Z0-9 ./_+-]", "", str(s))[:36]


def from_archive(mid, url, raw):
    if not raw or not re.fullmatch(rf"https://www\.hltv\.org/matches/{mid}/[a-z0-9-]+", url or ""):
        return None, []
    with gzip.GzipFile(fileobj=io.BytesIO(bytes(raw))) as source:
        page = make_soup(source.read(3_000_000).decode("utf-8", "replace"))
    clocks = {t["data-unix"] for t in page.select(".timeAndEvent .time[data-unix], .timeAndEvent .date[data-unix]")}
    recorded = sorted(utc(datetime.fromtimestamp(int(x) / 1000, timezone.utc)) for x in clocks
                      if re.fullmatch("[0-9]{13}", x))
    defaults = [i for i, m in enumerate(page.select(".mapholder .mapname"), 1)
                if m.get_text(strip=True).lower() == "default"]
    return recorded, defaults


def records(dsn):
    global STAGE
    STAGE = "read-only connection"
    with Database({"dsn": dsn, "connect_timeout": 8}, waits=()) as db:
        db.con.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with db.con.cursor() as c:
            c.execute("SHOW transaction_read_only")
            if c.fetchone() != ("on",):
                raise RuntimeError()
            c.execute("SET LOCAL statement_timeout='15s'")
            c.execute("SET LOCAL lock_timeout='3s'")
            STAGE = "nearby official meetings"
            c.execute("""WITH pairs AS (
                SELECT mo.matchid,mo.date,array_agg(m.teamid ORDER BY m.teamid) AS pair
                FROM match_overview mo JOIN matches m USING(matchid)
                WHERE mo.date BETWEEN date '2026-11-28' AND date '2027-01-03'
                  AND m.mapid=0 AND m.sideid=0 GROUP BY mo.matchid,mo.date HAVING count(*)=2)
                SELECT DISTINCT p.matchid FROM pairs p JOIN pairs focus ON p.pair=focus.pair
                  AND abs(p.date-focus.date)<=2 WHERE focus.matchid=ANY(%s)
                ORDER BY p.matchid LIMIT 61""", (sorted(PRIMARY),))
            related = PRIMARY | {r[0] for r in c.fetchall()}
            if len(related) > 60:
                raise RuntimeError()
            mids = sorted(related | OTHERS)
            STAGE = "archived pages"
            c.execute("""SELECT mo.matchid,mo.date,mo.forfeited_maps,r.url,
                         CASE WHEN octet_length(r.html_gz)<1500000 THEN r.html_gz END,f.starts
                         FROM match_overview mo LEFT JOIN raw_pages r USING(matchid)
                         LEFT JOIN hs_fixtures f USING(matchid)
                         WHERE mo.matchid=ANY(%s) ORDER BY mo.matchid""", (mids,))
            pages = c.fetchall()
            STAGE = "official map identities"
            c.execute("""SELECT mm.matchid,mm.number,mm.mapstatsid,m.name,ps.teamid,t.name,ps.playerid,p.name,
                         ps.k,h.hs,(a.teamid=ps.teamid AND a.k=ps.k AND a.hs=h.hs) IS TRUE
                         FROM match_maps mm JOIN maps m USING(mapid)
                         JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
                         JOIN players p ON p.playerid=ps.playerid JOIN teams t ON t.teamid=ps.teamid
                         LEFT JOIN map_headshots h ON h.matchid=mm.matchid AND h.mapstatsid=mm.mapstatsid
                           AND h.playerid=ps.playerid AND h.k=ps.k
                         LEFT JOIN map_player_stats a ON a.matchid=mm.matchid AND a.mapstatsid=mm.mapstatsid
                           AND a.playerid=ps.playerid AND a.sideid=0
                         WHERE mm.matchid=ANY(%s) ORDER BY mm.matchid,mm.number,ps.teamid,ps.playerid""", (mids,))
            maps = c.fetchall()
            STAGE = "book timestamps"
            c.execute("""SELECT matchid,start_time,team,opponent,player,status,market,maps,line,actual,
                         coalesce(note ILIKE 'did not play (HLTV lineup:%%',false)
                         FROM prop_grades WHERE matchid=ANY(%s)
                           AND start_time >= timestamptz '2026-12-01 00:00Z'
                           AND start_time < timestamptz '2027-01-01 00:00Z'
                         ORDER BY matchid,start_time,team""", (mids,))
            offers = c.fetchall()
            STAGE = "public roster references"
            names = {name_key(r[4]) for r in offers if r[10] and r[6] == "headshots"}
            if not names or len(names) > 75:
                raise RuntimeError()
            c.execute("""WITH target AS (
                    SELECT playerid,name FROM players
                    WHERE regexp_replace(lower(name), '[^a-z0-9]', '', 'g') = ANY(%s)
                    LIMIT 151)
                SELECT t.playerid,t.name,ps.teamid,mo.matchid,mo.date
                FROM target t JOIN player_stats ps ON ps.playerid=t.playerid
                JOIN match_overview mo ON mo.matchid=ps.matchid
                WHERE ps.sideid=0 AND ps.mapid=0
                  AND mo.date BETWEEN date '2026-09-01' AND date '2026-12-26'
                ORDER BY mo.date DESC,mo.matchid LIMIT 10001""", (sorted(names),))
            history = c.fetchall()
            if len(history) > 10000:
                raise RuntimeError()
            STAGE = "four fixture conflicts"
            unusual = [2400716, 2401185, 2401107, 2401388]
            c.execute("""SELECT matchid,start_time,book,team,opponent,player,maps,line,status,actual
                         FROM prop_grades WHERE matchid=ANY(%s) AND market='headshots'
                         AND start_time BETWEEN timestamptz '2026-12-01 00:00Z' AND timestamptz '2026-12-21 00:00Z'
                         ORDER BY matchid,start_time,book,team,player LIMIT 101""", (unusual,))
            conflict = c.fetchall()
            if len(conflict) > 100:
                raise RuntimeError()
            db.con.rollback()
    for mid, number, sid, map_name, tid, team, pid, player, k, hs, official in maps:
        if mid in unusual:
            print("OFFICIAL", mid, number, tid, team_key(team), pid, name_key(player), k, hs, official, sep="|")
    for mid, start, book, team, opp, nick, selection, line, status, actual in conflict:
        print("LISTED", mid, utc(start), public(book), team_key(team), team_key(opp), name_key(nick),
              public(selection), float(line), public(status), int(actual) if actual is not None else None, sep="|")
    return related, pages, maps, offers, history


def roster_keys(offers, path):
    data = defaultdict(set)
    if not path:
        for _, start, team, rival, player, *_ in offers:
            data[start, team_key(team), team_key(rival)].add(name_key(player))
        return data
    history = pd.read_csv(path, dtype={"line_id": str})
    starts = pd.to_datetime(history.start_time).dt.tz_localize(
        ZoneInfo("America/New_York"), ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    seen = pd.to_datetime(history.seen_at).dt.tz_localize("UTC")
    relevant = (seen < starts) & starts.isin({r[1] for r in offers})
    for p in history.assign(when=starts)[relevant].itertuples(index=False):
        if all(isinstance(s, str) and s.strip() for s in (p.player, p.team, p.opponent)):
            data[p.when, team_key(p.team), team_key(p.opponent)].add(name_key(p.player))
    return data


def emit(related, pages, maps, offers, history, path):
    global STAGE
    STAGE = "public evidence"
    evidence = defaultdict(dict)
    rosters = defaultdict(lambda: defaultdict(set))
    sides = defaultdict(dict)
    roster_ids = defaultdict(set)
    for mid, number, sid, map_name, tid, team, pid, player, k, hs, official in maps:
        sides[mid][team] = tid
        roster_ids[mid].add(pid)
        rosters[mid][team].add(name_key(player))
        m = evidence[mid].setdefault(number, dict(map=public(map_name), sid=sid, teams={}, verified=0))
        m["teams"].setdefault(tid, []).append(pid)
        m["verified"] += int(official)
        if pid == 20700 and mid in (2401325, 2401328):
            m["id20700"] = [k, hs]
    starts = defaultdict(Counter)
    anomalies = Counter()
    absences = Counter()
    listing = roster_keys(offers, path)
    for mid, kickoff, label, other, player, status, market, selection, line, actual, absent in offers:
        if market != "headshots":
            continue
        starts[mid][utc(kickoff)] += 1
        if mid in (2401325, 2401328) and name_key(player) in ("latt1kk", "lattykk"):
            print("MAGIC", mid, utc(kickoff), public(selection), float(line), int(actual) if actual is not None else None)
        if not absent and mid != 2401311:
            continue
        teams = rosters[mid]
        owner = max(teams, key=lambda t: opponent_fit(label, t)) if teams else ""
        rival = max(teams, key=lambda t: opponent_fit(other, t)) if teams else ""
        if rival == owner or not opponent_fit(label, owner):
            owner = next((t for t in teams if t != rival), "")
        ours = listing[kickoff, team_key(label), team_key(other)]
        theirs = listing[kickoff, team_key(other), team_key(label)]
        score = f"{len(ours & teams[owner])}/{len(ours)} vs {len(theirs & teams[rival])}/{len(theirs)}"
        anomalies[mid, utc(kickoff), public(label), public(other), status, score,
                  sum(name_fit(player, p) for p in teams[owner])] += 1
        if absent and status == "void":
            name = name_key(player)
            if not re.fullmatch("[a-z0-9]{1,25}", name):
                raise RuntimeError()
            tid = sides[mid].get(owner)
            near = sorted((abs((day - kickoff.date()).days), teamid, pid, gid)
                          for pid, nick, teamid, gid, day in history if name_key(nick) == name)
            own = [v for v in near if v[1] == tid]
            actual = sorted({v[2] for v in near if v[2] in roster_ids[mid]})
            absences[mid, utc(kickoff), team_key(label), team_key(other), tid, sides[mid].get(rival), name,
                     str(sorted({v[2] for v in near})[:4]), str((own or near)[:1]), str(actual)] += 1
    for mid, day, forfeits, url, raw, scheduled in pages:
        if mid not in related and mid not in starts:
            continue
        clock, defaults = from_archive(mid, url, raw)
        for m in evidence[mid].values():
            if all(len(ids) == 5 for ids in m["teams"].values()):
                m["teams"] = list(m["teams"])
        print("FIXTURE", json.dumps(dict(mid=mid, teams={public(t):v for t,v in sides[mid].items()}, date=str(day),
              hltv=clock, fixture=utc(scheduled), book=starts[mid], forfeits=forfeits,
              default_slots=defaults, maps=evidence[mid]), separators=(",", ":")))
    print("ROSTER EVIDENCE", "pregame snapshots" if path else "closing lines only")
    for key, count in anomalies.most_common(75):
        print("ROSTER", count, *key, sep="|")
    print("ABSENCE|count|match|utc|team|opponent|tid|oppid|public nick key|observed IDs|"
          "nearest same team else any [days, teamid, playerid, matchid]|IDs actually on board")
    for key, count in absences.most_common(75):
        print("ABSENCE", count, *key, sep="|")


if __name__ == "__main__":
    try:
        emit(*records(os.environ.pop("HLTV_DB_DSN")), sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception as exc:
        print(f"Audit aborted during {STAGE} ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
