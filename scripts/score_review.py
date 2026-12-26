"""Read-only October to December 2026 published-vs-candidate headshot audit.

From the trusted candidate checkout run
    python -Bu /path/to/rematch_evidence.py snapshot/history.csv
Requires HLTV_DB_DSN. No baseline checkout, live HLTV requests or file outputs.
Like scripts/score_review.py, compare published identities privately. Only emit
counts, normalized public CS2 labels, dates, match evidence and public lines.
"""
import gzip
import io
import json
import logging
import math
import os
import re
import signal
import sys
import warnings
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path.cwd()))
import pandas as pd

from hltv_scraper.db import Database
from hltv_scraper.hs_fixtures import confirmed_walkovers, official_url
from hltv_scraper.parsers.common import make_soup, team_id_from_href
from hltv_scraper.props import grade as candidate

START, DEC, END = (pd.Timestamp(d, tz="UTC") for d in ("2026-10-01", "2026-12-01", "2027-01-01"))
TZ = ZoneInfo("America/New_York")
ID = ["book", "line_id"]
FIELDS = ["status", "matchid", "actual", "result", "map_values"]
ALLOWED = {"pending", "no_match", "graded", "void", "higher", "lower", "push", ""}
STAGE = "setup"
DAY = timedelta(days=1)
# No raw database notes or untrusted text in job logs, including exceptions.
SENSITIVE = re.compile(r"(?i)(?:postgres(?:ql)?|://|@|=|password|passwd|credential|private.key|"
                       r"secret|access.token|api.key|bearer|gh[pousr]_|github_pat|AKIA[0-9A-Z]{16})")


def label(value, team=False):
    if not isinstance(value, str) or len(value) > 48 or SENSITIVE.search(value):
        return "_"
    key = (candidate.team_key if team else candidate.name_key)(value)
    return key if re.fullmatch("[a-z0-9]{1,30}", key) and not SENSITIVE.search(key) else "_"


def utc(value):
    return None if pd.isna(value) else value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def num(value):
    return None if pd.isna(value) else int(value)


def emit(kind, **fields):
    text = json.dumps(fields, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    if SENSITIVE.search(text) or len(text) > 24000:
        raise ValueError()
    print(kind, text)


def reason(note):
    # Fixed categories, including notes with variable player and team suffixes.
    for prefix, key in (
        ("Multiple HLTV fixtures without", "same_day_rematch"),
        ("Multiple HLTV fixtures fit", "equidistant_rematch"),
        ("No unique match", "kickoff_conflict"),
        ("Player or team does not match", "verified_id_conflict"),
        ("Player identity or absence", "absence_unconfirmed"),
        ("Player and fixture team", "team_mismatch"),
        ("Incomplete or inconsistent", "incomplete_scoreboard"),
        ("no HLTV match", "no_fixture"),
        ("Verified rematch", "verified_kickoff"),
        ("Verified listing spelling", "verified_spelling"),
        ("The player represented", "wrong_side"),
        ("Did not play", "absent"),
        ("not started", "future"),
    ):
        if str(note).startswith(prefix):
            return key
    return "other" if note else "none"


def window(times):
    return (times >= START) & (times < END)


def pregame(history):
    starts = pd.to_datetime(history.start_time).dt.tz_localize(
        TZ, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    before = pd.to_datetime(history.seen_at).dt.tz_localize("UTC") < starts
    rosters = defaultdict(set)
    for r in history.assign(start_utc=starts)[before & window(starts)].itertuples(index=False):
        nick = label(r.player)
        if nick != "_":
            rosters[r.start_utc, label(r.team, True), label(r.opponent, True)].add(nick)
    return starts, rosters


@contextmanager
def readonly(dsn):
    with Database({"dsn": dsn, "connect_timeout": 8}, waits=()) as db:
        db.con.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        try:
            with db.con.cursor() as cur:
                cur.execute("SHOW transaction_read_only")
                if cur.fetchone() != ("on",):
                    raise RuntimeError()
                cur.execute("SET LOCAL statement_timeout = '40s'")
                cur.execute("SET LOCAL lock_timeout = '3s'")
            yield db
        finally:
            db.con.rollback()


def published(db):
    rows = db.frame("""SELECT book,line_id,status,matchid,actual::integer AS actual,
             coalesce(result,'') AS result,coalesce(map_values,'') AS map_values,
             start_time AS start_utc,team,opponent,player,maps,line::float8 AS line
        FROM prop_grades WHERE market='headshots' AND start_time >= %(start)s AND start_time < %(end)s""",
        {"start": START.to_pydatetime(), "end": END.to_pydatetime()})
    return rows.set_index(ID, verify_integrity=True).sort_index()


def compare(dsn, history):
    global STAGE
    STAGE = "closing offers"
    starts, rosters = pregame(history)
    closing = candidate.closing_lines(history, TZ)
    expected = closing[(closing.market == "headshots") & window(closing.start_utc)].set_index(
        ID, verify_integrity=True).sort_index()
    if expected.empty:
        raise ValueError()
    # Preserve pregame roster witnesses in other markets and all versions of each prop.
    scope = history[window(starts) | candidate.prop_keys(history).isin(expected.prop)].copy()
    STAGE = "published snapshot"
    with readonly(dsn) as db:
        with db.con.cursor() as cur:
            cur.execute("SELECT now()")
            now = cur.fetchone()[0]
        old = published(db)
        stats = candidate.load_stats(db, START.date() - DAY, END.date()).sort_values(
            ["matchid", "number", "teamid", "playerid"]).reset_index(drop=True)
        # This helper closes the read transaction, so it must be the last read.
        defaults = confirmed_walkovers(db)
    if old.empty or stats.empty:
        raise ValueError()
    STAGE = "candidate grading"
    results = candidate.grade(scope, stats, now=now, tz=TZ, verified_defaults=defaults)
    times = pd.to_datetime(results.start_time).dt.tz_localize(
        TZ, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")
    new = results[(results.market == "headshots") & window(times)].set_index(ID, verify_integrity=True).sort_index()
    if not new.index.equals(expected.index) or not new[["maps", "line", "start_time"]].equals(
            expected[["maps", "line", "start_time"]]):
        raise ValueError()
    for frame in (old, new):
        if not set(frame.status) <= ALLOWED or not set(frame.result.fillna("")) <= ALLOWED:
            raise ValueError()
    common = old.index.intersection(new.index)
    a, b = old.loc[common, FIELDS].copy(), new.loc[common, FIELDS].copy()
    for df in (a, b):
        for column in ("matchid", "actual"):
            df[column] = df[column].astype("Int64").fillna(-1)
        for column in ("result", "map_values"):
            df[column] = df[column].fillna("")
    changed = a.ne(b)
    when = expected.loc[common].start_utc
    for tag, mask in (("all", window(when)), ("legacy", when < DEC), ("december", when >= DEC)):
        keys = common[mask & changed.any(axis=1)]
        shifts = Counter((a.at[k, "status"], b.at[k, "status"], reason(new.at[k, "note"])) for k in keys)
        emit("COMPARE", period=tag, common=int(mask.sum()), changed=len(keys),
             published=dict(Counter(a.loc[mask].status)), candidate=dict(Counter(b.loc[mask].status)),
             fields={k: int(v) for k, v in changed.loc[mask].sum().items()},
             shifts=[[*k, n] for k, n in sorted(shifts.items())])
    only_old, only_new = old.index.difference(new.index), new.index.difference(old.index)
    emit("SCOPE", published=len(old), candidate=len(new), only_published=len(only_old), only_candidate=len(only_new))
    affected = common[changed.any(axis=1)].union(only_old).union(only_new)
    grouped = defaultdict(list)
    for key in affected:
        prev = old.loc[key] if key in old.index else None
        nxt = new.loc[key] if key in new.index else None
        r = expected.loc[key] if nxt is not None else prev
        before, after = (num(v.matchid) if v is not None else None for v in (prev, nxt))
        who = label(r.player)
        sel = str(r.maps) if re.fullmatch(r"[1-5](?:-[1-5])?", str(r.maps)) else "_"
        line = float(r.line) if pd.notna(r.line) and math.isfinite(r.line) and 0 <= r.line < 1000 else None
        book = key[0] if key[0] in ("underdog", "prizepicks") else "other"
        group = (before, after, r.start_utc, label(r.team, True), label(r.opponent, True), book,
                 prev.status if prev is not None else "absent", nxt.status if nxt is not None else "absent",
                 reason(nxt.note) if nxt is not None else "unpublished")
        grouped[group].append((who, sel, line, nxt is not None and bool(r.seen_utc < r.start_utc),
                            num(prev.actual) if prev is not None else None, num(nxt.actual) if nxt is not None else None))
    return old, grouped, rosters


def archive(mid, url, raw):
    # An HTML kickoff is evidence only when its original archived HLTV URL
    # contains this match's ID. Never infer the kickoff from the result date.
    if not official_url(mid, url) or not raw:
        return {"state": "unavailable"}
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(bytes(raw))) as source:
            html = source.read(3_000_001)
        if len(html) > 3_000_000:
            return {"state": "oversize"}
        page = make_soup(html.decode("utf-8", "replace"))
        canonical = page.select_one('link[rel="canonical"][href]')
        if canonical and not re.fullmatch(rf"(?:https://www\.hltv\.org)?/matches/{mid}(?:/[a-z0-9-]*)?/?",
                                          canonical["href"], re.I):
            return {"state": "wrong_page"}
        raw_times = {tag["data-unix"] for tag in page.select(
            ".timeAndEvent .time[data-unix], .timeAndEvent .date[data-unix]")}
        clocks = sorted({utc(datetime.fromtimestamp(int(x)/1000, timezone.utc))
                         for x in raw_times if re.fullmatch(r"\d{13}", x)})
        ids = sorted({tid for a in page.select(".team1-gradient a[href],.team2-gradient a[href]")
                      if (tid := team_id_from_href(a["href"]))})
        defaults, played = [], []
        for slot, holder in enumerate(page.select(".mapholder"), 1):
            name = holder.select_one(".mapname")
            half = holder.select_one(".results-center-half-score")
            if name and name.get_text(strip=True).lower() == "default":
                defaults.append(slot)
            elif name and half and half.get_text(strip=True):
                played.append(slot)
        return {"state": "single" if len(clocks) == 1 else "conflict" if clocks else "missing",
                "utc": clocks, "team_ids": ids, "default_slots": defaults, "played_slots": played}
    except (ValueError, OSError, EOFError, OverflowError):
        return {"state": "unreadable"}


def records(dsn, old, grouped):
    global STAGE
    focus = sorted({m for group in grouped for m in group[:2] if m is not None})
    names = sorted({nick for values in grouped.values() for nick, *_ in values if nick != "_"})
    if len(focus) > 250 or len(names) > 600:
        raise RuntimeError()
    if not focus:
        return {}, [], [], [], []
    # Don't keep the first DB transaction idle during grading. Check for a
    # changed publication before taking this second read-only evidence snapshot.
    STAGE = "official evidence snapshot"
    with readonly(dsn) as db, db.con.cursor() as c:
        if not published(db).equals(old):
            raise RuntimeError()
        STAGE = "same-pair rematches"
        c.execute("""WITH pairs AS (
              SELECT mo.matchid,mo.date,array_agg(m.teamid ORDER BY m.teamid) AS pair
              FROM match_overview mo JOIN matches m USING(matchid)
              WHERE mo.date BETWEEN date '2026-09-29' AND date '2027-01-02'
                AND m.mapid=0 AND m.sideid=0
              GROUP BY mo.matchid,mo.date HAVING count(*)=2)
            SELECT f.matchid,p.matchid FROM pairs f JOIN pairs p ON p.pair=f.pair
              AND abs(f.date-p.date)<=1 AND f.matchid<>p.matchid
            WHERE f.matchid=ANY(%s) ORDER BY f.matchid,p.matchid LIMIT 501""", (focus,))
        pairs = c.fetchall()
        mids = sorted(set(focus) | {other for _, other in pairs})
        if len(pairs) > 500 or len(mids) > 350:
            raise RuntimeError()
        related = {mid: set() for mid in mids}
        for mid, other in pairs:
            related[mid].add(other)
            related[other].add(mid)
        STAGE = "official team IDs"
        c.execute("""SELECT m.matchid,m.teamid,t.name,m.score
            FROM matches m JOIN teams t USING(teamid)
            WHERE m.matchid=ANY(%s) AND m.mapid=0 AND m.sideid=0
            ORDER BY m.matchid,m.teamid""", (mids,))
        teams = c.fetchall()
        STAGE = "map scoreboards"
        c.execute("""SELECT mm.matchid,mm.number,mm.mapstatsid,ps.teamid,ps.playerid,p.name,ps.k,h.hs,
                (a.teamid=ps.teamid AND a.k=ps.k AND a.hs=h.hs AND h.hs BETWEEN 0 AND ps.k) IS TRUE
            FROM match_maps mm
            LEFT JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
            LEFT JOIN players p USING(playerid)
            LEFT JOIN map_headshots h ON h.matchid=mm.matchid AND h.mapstatsid=mm.mapstatsid
              AND h.playerid=ps.playerid AND h.k=ps.k
            LEFT JOIN map_player_stats a ON a.matchid=mm.matchid AND a.mapstatsid=mm.mapstatsid
              AND a.playerid=ps.playerid AND a.sideid=0
            WHERE mm.matchid=ANY(%s) ORDER BY mm.matchid,mm.number,ps.teamid,ps.playerid LIMIT 25001""", (mids,))
        maps = c.fetchall()
        if len(maps) > 25000:
            raise RuntimeError()
        STAGE = "historical roster witnesses"
        c.execute("""WITH target AS (
              SELECT playerid,name FROM players
              WHERE regexp_replace(lower(name),'[^a-z0-9]','','g')=ANY(%s))
            SELECT t.name,t.playerid,ps.teamid,ps.matchid,mo.date
            FROM target t JOIN player_stats ps USING(playerid) JOIN match_overview mo USING(matchid)
            WHERE ps.sideid=0 AND ps.mapid=0 AND mo.date BETWEEN date '2026-09-01' AND date '2027-01-21'
            ORDER BY mo.date,ps.matchid LIMIT 40001""", (names,))
        prior = c.fetchall()
        if len(prior) > 40000:
            raise RuntimeError()
        STAGE = "archived official pages"
        c.execute("""SELECT q.matchid,mo.date,mo.forfeited_maps,r.url,
                   CASE WHEN octet_length(r.html_gz)<1500000 THEN r.html_gz END,f.starts
            FROM unnest(%s::int[]) AS q(matchid)
            LEFT JOIN match_overview mo USING(matchid)
            LEFT JOIN raw_pages r USING(matchid)
            LEFT JOIN hs_fixtures f USING(matchid)
            ORDER BY q.matchid""", (mids,))
        pages = c.fetchall()
    return related, teams, maps, prior, pages


def evidence(old, grouped, pre, related, teams, maps, prior, pages):
    global STAGE
    STAGE = "fixture evidence"
    scores = defaultdict(dict)
    lineups = defaultdict(lambda: defaultdict(dict))
    slots = defaultdict(dict)
    players = defaultdict(list)
    for mid, tid, name, score in teams:
        scores[mid][tid] = [label(name, True), score]
    for mid, n, sid, tid, pid, name, k, hs, agrees in maps:
        m = slots[mid].setdefault(n, {"sid": sid, "by_team": defaultdict(list), "verified": 0})
        if pid is None:
            continue
        m["by_team"][tid].append([pid, k, hs, int(agrees)])
        m["verified"] += int(agrees)
        lineups[mid][tid][pid] = label(name)
    for name, pid, tid, mid, date in prior:
        players[label(name)].append((date, tid, pid, mid))
    book_times = defaultdict(Counter)
    for r in old[old.matchid.isin(related)].itertuples(index=False):
        pair = sorted((label(r.team, True), label(r.opponent, True)))
        book_times[int(r.matchid)][utc(r.start_utc), *pair] += 1
    clocks = {}
    for mid, day, forfeits, url, raw, scheduled in pages:
        page = archive(mid, url, raw)
        clocks[mid] = page.get("utc", [])
        if page.get("team_ids"):
            page["ids_agree"] = sorted(scores[mid]) == page["team_ids"]
        official = []
        for n, m in sorted(slots[mid].items()):
            sides = m["by_team"]
            detail = dict(slot=n, sid=m["sid"], verified=m["verified"],
                          sizes={tid: len(rows) for tid, rows in sides.items()})
            if set(sides) != set(scores[mid]) or any(len(v) != 5 for v in sides.values()) or m["verified"] != 10:
                # Include IDs for substitutions and every unverified scoreboard row.
                detail["pid_k_hs_verified"] = dict(sides)
            official.append(detail)
        played = set(page.get("played_slots", []))
        emit("FIXTURE", mid=mid, date=str(day) if day else None, archive=page,
             schedule=utc(scheduled), teams=scores[mid], forfeits=forfeits, peers=sorted(related[mid]),
             book_starts=[[*k, c] for k, c in sorted(book_times[mid].items())],
             missing_slots=sorted(played - set(slots[mid])), maps=official,
             roster={tid: dict(ids) for tid, ids in lineups[mid].items()})
    STAGE = "pregame and missing players"
    for group, offers in sorted(grouped.items(), key=lambda item: str(item[0])):
        before, after, kickoff, own, other, book, prev, nxt, note = group
        listed = pre[kickoff, own, other]
        rival = pre[kickoff, other, own]
        roots = sorted({m for m in (before, after) if m is not None})
        peers = sorted(set(roots).union(*(related[m] for m in roots)))
        overlap = {mid: {tid: [len(listed & set(team.values())), len(rival & set(team.values()))]
                         for tid, team in lineups[mid].items()} for mid in peers}
        exact = [m for m in peers if clocks.get(m) == [utc(kickoff)]]
        emit("OFFERS", old_mid=before, new_mid=after, utc=utc(kickoff), book=book, team=own, opp=other,
             shift=[prev, nxt, note], n=len(offers), same_clock=exact,
             pregame=[sorted(listed), sorted(rival)], overlap=overlap,
             nick_maps_line_pre_old_new=sorted(offers, key=str))
        for nick in sorted({r[0] for r in offers}):
            if nick == "_":
                continue
            requested = sorted({i for who, sel, *_ in offers if who == nick for i in candidate.map_numbers(sel)})
            for mid in roots:
                rows = [(tid, pid, player) for tid, ids in lineups[mid].items() for pid, player in ids.items()]
                exact = [(tid, pid) for tid, pid, key in rows if key == nick]
                similar = [(tid, pid, key) for tid, pid, key in rows
                           if key not in (nick, "_") and candidate.name_fit(nick, key)]
                pids = {pid for _, pid in exact}
                missing = [n for n in requested if n in slots[mid] and not any(
                    v[0] in pids for side in slots[mid][n]["by_team"].values() for v in side)]
                unplayed = sorted(set(requested) - set(slots[mid]))
                if len(exact) == 1 and not (missing or unplayed or similar) and (
                        scores[mid].get(exact[0][0], [None])[0] == own and note != "absence_unconfirmed"):
                    continue
                # Nearest independently observed fixture for each possible numeric identity.
                # Positive day offsets happened after the listing. This is evidence, never an alias.
                nearby = sorted(((day - kickoff.date()).days, tid, pid, match)
                                for day, tid, pid, match in players[nick] if match != mid)
                closest = {}
                for delta, tid, pid, match in sorted(nearby, key=lambda r: (abs(r[0]), r)):
                    closest.setdefault((tid, pid), [delta, tid, pid, match])
                refs = list(closest.values())
                refs.sort(key=lambda r: (r[1] not in scores[mid], abs(r[0])))
                emit("CHECK", mid=mid, utc=utc(kickoff), team=own, opp=other, nick=nick, exact=exact,
                     similar=similar, missing_on_played=missing, not_listed=unplayed,
                     nearby_days_tid_pid_mid=refs[:6], identities=len(refs))


def main():
    global STAGE
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    dsn = os.environ.pop("HLTV_DB_DSN")
    history = pd.read_csv(Path(sys.argv[1]), dtype={"line_id": str})
    old, grouped, pre = compare(dsn, history)
    sources = records(dsn, old, grouped)
    evidence(old, grouped, pre, *sources)
    emit("DONE", fixture_count=len(sources[0]), groups=len(grouped), offers=sum(map(len, grouped.values())))


if __name__ == "__main__":
    try:
        if hasattr(signal, "alarm"):
            signal.alarm(450)
        main()
    except Exception as exc:
        print(f"Read-only review stopped during {STAGE} ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
