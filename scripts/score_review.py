"""Read-only review of published October–December 2026 headshots.

From the checkout, run python -Bu scripts/grade_coverage.py /tmp/props/history.csv
with HLTV_DB_DSN. No changes, requests to providers, or line IDs. Only public
game labels on exceptions and aggregates. Never used by the grading worker.
"""
import gzip
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path.cwd()))
import pandas as pd

from hltv_scraper.db import Database
from hltv_scraper.hs_fixtures import official_url
from hltv_scraper.parsers.common import make_soup, team_id_from_href
from hltv_scraper.props import grade as g

START = datetime(2026, 10, 1, tzinfo=timezone.utc)
END = datetime(2027, 1, 1, tzinfo=timezone.utc)
NY = ZoneInfo("America/New_York")
STAGE = "setup"
UNSAFE = re.compile(r"(?i)(?:postgres|://|@|=|password|secret|private.key|access.token|api.key|bearer|"
                    r"credential|github_pat|gh[pousr]_|AKIA[0-9A-Z]{16})")


def label(value, team=False):
    if not isinstance(value, str) or len(value) > 48 or UNSAFE.search(value):
        return "_"
    key = (g.team_key if team else g.name_key)(value)
    return key if re.fullmatch("[a-z0-9]{1,30}", key) and not UNSAFE.search(key) else "_"


def utc(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def emit(code, **fields):
    data = json.dumps(fields, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if len(data) > 8500 or UNSAFE.search(data):
        raise ValueError()
    print(code, data)


def pregame(path):
    if Path(path).stat().st_size > 100_000_000:
        raise ValueError()
    rows = pd.read_csv(path, usecols=["seen_at", "start_time", "player", "team", "opponent"], nrows=250001)
    if len(rows) > 250000:
        raise ValueError()
    starts = pd.to_datetime(rows.start_time).dt.tz_localize(
        NY, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    seen = pd.to_datetime(rows.seen_at).dt.tz_localize("UTC")
    offers = defaultdict(set)
    for r in rows.assign(start=starts)[(seen < starts) & (START <= starts) & (starts < END)].itertuples():
        nick = label(r.player)
        if nick != "_":
            offers[r.start, label(r.team, True), label(r.opponent, True)].add(nick)
    return offers


def limited(c, sql, params, limit):
    c.execute(sql + " LIMIT %s", (*params, limit + 1))
    result = c.fetchall()
    if len(result) > limit:
        raise ValueError()
    return result


def snapshot(c):
    global STAGE
    STAGE = "published headshots"
    rows = limited(c, """SELECT start_time,book,team,opponent,player,maps,status,matchid
        FROM prop_grades WHERE market='headshots' AND start_time >= %s AND start_time < %s
        ORDER BY start_time,matchid,team,opponent,player""", (START, END), 20000)
    if not rows:
        raise ValueError()
    mids = sorted({r[7] for r in rows if r[7]})
    days = sorted({r[0].astimezone(timezone.utc).date() + timedelta(days=d)
                   for r in rows if r[6] == "no_match" for d in (-1, 0, 1)})
    if len(days) > 75 or len(mids) > 2200:
        raise ValueError()
    STAGE = "official teams"
    games = defaultdict(lambda: dict(teams={}, slots=set(), members=defaultdict(dict)))
    teams = limited(c, """SELECT mo.matchid,mo.date,m.teamid,t.name,mo.forfeited_maps
        FROM match_overview mo JOIN matches m ON mo.matchid=m.matchid
        JOIN teams t ON t.teamid=m.teamid
        WHERE m.mapid=0 AND m.sideid=0 AND (mo.matchid=ANY(%s) OR mo.date=ANY(%s))
        AND mo.date BETWEEN date '2026-09-30' AND date '2027-01-01'
        ORDER BY mo.matchid,m.teamid""", (mids, days), 8000)
    for mid, day, tid, name, defaults in teams:
        games[mid].update(day=day, defaults=defaults)
        games[mid]["teams"][tid] = name
    STAGE = "official roster identities"
    # Indexed match IDs only. Do not scan each player's career or map details.
    roster = limited(c, """SELECT mm.matchid,mm.number,p.teamid,p.playerid,n.name
        FROM match_maps mm JOIN player_stats p ON p.matchid=mm.matchid AND p.mapid=mm.mapid
        JOIN players n ON n.playerid=p.playerid WHERE p.sideid=0 AND mm.matchid=ANY(%s)
        ORDER BY mm.matchid,mm.number,p.teamid,p.playerid""", (sorted(games),), 95000)
    for mid, number, tid, pid, nick in roster:
        m = games[mid]
        m["slots"].add(number)
        m["members"][tid].setdefault(pid, [label(nick), set()])[1].add(number)
    return rows, games


def assess(row, games):
    start, book, team, opp, player, maps, status, mid = row
    if status in ("pending", "no_match"):
        return status, None
    game = games.get(mid)
    if not game or not game["members"]:
        return ("void_no_scoreboard" if status == "void" else "E_NO_SCOREBOARD"), None
    teams, roster = game["teams"], game["members"]
    if len(teams) != 2 or set(roster) != set(teams):
        return "E_TEAM_COUNT", None
    own, other, nick = label(team, True), label(opp, True), label(player)
    if "_" in (own, other, nick):
        return "E_MISSING_KEY", None
    people = [(tid, pid, n, slots) for tid, group in roster.items() for pid, (n, slots) in group.items()]
    exact = [p for p in people if p[2] == nick]
    found = exact or [p for p in people if g.name_fit(nick, p[2])]
    if not found:
        return ("void_absent" if status == "void" else "E_NO_NICK"), None
    if len(found) > 1:
        found = [p for p in found if label(teams[p[0]], True) == own]
    if len(found) != 1:
        return "E_NICK_COLLISION", None
    tid, pid, name, played = found[0]
    rival = next(t for t in teams if t != tid)
    a, b = label(teams[tid], True), label(teams[rival], True)
    identity = (tid, pid, name, rival)
    if a == other or b == own:
        return ("E_REVERSED" if status == "graded" else "V_OTHER_SIDE"), identity
    wanted = g.map_numbers(maps)
    if len(wanted) >= 3 and wanted[0] == 1 and len(game["slots"]) >= 2:
        wanted = [i for i in wanted if i in game["slots"]]
    available = bool(wanted) and set(wanted) <= played
    if status == "void":
        if available and not game["defaults"]:
            return "V_PRESENT", identity
        return "void_unplayed_slot", identity
    if not available:
        return "E_MAP_ABSENT", identity
    if not g.opponent_fit(team, teams[tid]):
        return "E_TEAM_LABEL", identity
    if not g.opponent_fit(opp, teams[rival]):
        return "E_OPP_LABEL", identity
    if not exact:
        return "graded_spelling", identity
    return ("graded_exact" if (own, other) == (a, b) else "graded_labels"), identity


def candidate_list(key, group, games, pre):
    when, own, other = key
    mine, theirs = pre[key], pre[when, other, own]
    names = {label(r[4]) for r in group}
    best = {}
    for mid, item in games.items():
        distance = abs((item["day"] - when.astimezone(timezone.utc).date()).days)
        if distance > 1 or len(item["teams"]) != 2:
            continue
        for tid, rival in (tuple(item["teams"]), tuple(reversed(item["teams"]))):
            our_label, their_label = [label(item["teams"][t], True) for t in (tid, rival)]
            our_team, their_team = [{v[0] for v in item["members"].get(t, {}).values()} for t in (tid, rival)]
            matching = len(mine & our_team), len(theirs & their_team)
            fit = g.opponent_fit(own, our_label), g.opponent_fit(other, their_label)
            target = len(names & our_team)
            if not (min(fit) > 0 or sum(matching) >= 4 or (target and max(fit) >= 2)
                    or (other == their_label and matching[1] >= 3)):
                continue
            rank = (int(min(fit) > 0), sum(matching), target, sum(fit), -distance)
            if mid not in best or rank > best[mid][0]:
                best[mid] = (rank, [mid, tid, rival, *matching, target])
    return [v for _, v in sorted(best.values(), reverse=True)[:3]]


def kickoff(mid, url, raw, team_ids):
    if not raw or not official_url(mid, url):
        return None
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(bytes(raw))) as f:
            html = f.read(3_000_001)
        if len(html) > 3_000_000:
            return None
        page = make_soup(html.decode("utf-8", "replace"))
        canon = page.select_one('link[rel="canonical"][href]')
        if canon and not re.fullmatch(rf"(?:https://www\.hltv\.org)?/matches/{mid}(?:/[a-z0-9-]*)?/?",
                                      canon["href"], re.I):
            return None
        ids = {team_id_from_href(a["href"]) for a in page.select(".team1-gradient a[href],.team2-gradient a[href]")}
        clocks = {e["data-unix"] for e in page.select(".timeAndEvent .time[data-unix],.timeAndEvent .date[data-unix]")}
        if ids - {None} == set(team_ids) and len(clocks) == 1:
            stamp = clocks.pop()
            if re.fullmatch("[0-9]{13}", stamp):
                return utc(datetime.fromtimestamp(int(stamp) / 1000, timezone.utc))
    except (ValueError, OSError, EOFError, OverflowError):
        return None
    return None


def detail(c, mids, games):
    global STAGE
    # Only unresolved candidate fixtures. Never transfer the archive of every match.
    STAGE = "unmatched candidates"
    if not mids:
        return []
    if len(mids) > 40:
        raise ValueError()
    summary = defaultdict(list)
    for mid, number, total, verified in limited(c, """SELECT mm.matchid,mm.number,count(*),
            count(*) FILTER (WHERE h.k=p.k AND h.hs BETWEEN 0 AND p.k)
        FROM match_maps mm JOIN player_stats p ON p.matchid=mm.matchid AND p.mapid=mm.mapid AND p.sideid=0
        LEFT JOIN map_headshots h ON h.matchid=mm.matchid AND h.mapstatsid=mm.mapstatsid AND h.playerid=p.playerid
        WHERE mm.matchid=ANY(%s) GROUP BY mm.matchid,mm.number ORDER BY mm.matchid,mm.number""", (mids,), 200):
        summary[mid].append([number, total, verified])
    pages = limited(c, """SELECT matchid,url,CASE WHEN octet_length(html_gz)<=900000 THEN html_gz END
                         FROM raw_pages WHERE matchid=ANY(%s) ORDER BY matchid""", (mids,), 40)
    clocks = {mid: kickoff(mid, url, raw, games[mid]["teams"]) for mid, url, raw in pages}
    return [dict(mid=mid, day=str(games[mid]["day"]), utc=clocks.get(mid),
                 teams={t: label(n, True) for t,n in games[mid]["teams"].items()},
                 roster={t: {pid: p[0] for pid,p in group.items()} for t,group in games[mid]["members"].items()},
                 scoreboards=summary[mid], defaults=games[mid]["defaults"]) for mid in mids]


def main():
    global STAGE
    STAGE = "pregame witnesses"
    pre = pregame(sys.argv[1])
    STAGE = "read-only session"
    with Database({"dsn": os.environ.pop("HLTV_DB_DSN"), "connect_timeout": 8}, waits=()) as db:
        db.con.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with db.con.cursor() as c:
            c.execute("SHOW transaction_read_only")
            if c.fetchone() != ("on",):
                raise RuntimeError()
            c.execute("SET LOCAL statement_timeout='22s'")
            c.execute("SET LOCAL lock_timeout='3s'")
            rows, games = snapshot(c)
            STAGE = "unresolved fixture search"
            missing = defaultdict(list)
            for r in rows:
                if r[6] == "no_match":
                    missing[r[0], label(r[2], True), label(r[3], True)].append(r)
            if len(missing) > 60:
                raise ValueError()
            picks = {k: candidate_list(k, group, games, pre) for k,group in missing.items()}
            candidates = sorted({v[0] for values in picks.values() for v in values})
            details = detail(c, candidates[:40], games)
            db.con.rollback()
    STAGE = "aggregate checks"
    counts, flags = Counter(), defaultdict(list)
    for r in rows:
        code, identity = assess(r, games)
        counts[code] += 1
        if not code.startswith(("E_", "V_")):
            continue
        mid = r[7]
        key = (code, mid, utc(r[0]), label(r[2], True), label(r[3], True), r[6])
        flags[key].append([label(r[4]), identity])
    emit("COVERAGE", n=len(rows), counts=counts, exceptions=len(flags), unresolved=len(missing),
         candidate_ids=len(candidates), omitted_details=max(0, len(candidates)-40))
    for (code,mid,when,own,other,status), people in sorted(flags.items(), key=lambda x:str(x[0]))[:100]:
        official = {tid: label(name,True) for tid,name in games.get(mid, {}).get("teams", {}).items()}
        emit("FLAG", code_id=code, mid=mid, utc=when, status=status, team=own, opp=other,
             official=official, n=len(people), nick_tid_pid_name_rival=people[:10])
    for key, group in missing.items():
        when, own, other = key
        emit("UNMATCHED", utc=utc(when), team=own, opp=other, n=len(group),
             listed=[[label(r[1]),label(r[4]),str(r[5]) if re.fullmatch("[1-5](-[1-5])?",str(r[5])) else "_"]
                     for r in group[:15]], pregame=[sorted(pre[key])[:12], sorted(pre[when,other,own])[:12]],
             mid_tid_rival_overlaps_target=picks[key])
    for item in details:
        emit("CANDIDATE", **item)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Coverage stopped during {STAGE} ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
