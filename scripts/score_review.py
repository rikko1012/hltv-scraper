"""Read-only December 2026 HS review. Run in a trusted checkout of the candidate.

python -B /tmp/hs-grade-diff.py /tmp/props/history.csv
Requires HLTV_DB_DSN and the baseline git object. No schema initialization,
publication, issue changes or exports. Only public scores and counts reach logs.
"""
import json
import math
import os
import re
import subprocess
import sys
import types
from collections import Counter
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

BASELINE = "46a8992a99caf4044af6500f11c1af719ad9c4ad"
TZ = ZoneInfo("America/New_York")
START = pd.Timestamp("2026-12-01T00:00:00Z")
END = pd.Timestamp("2027-01-01T00:00:00Z")
ID = ["book", "line_id"]
FIELDS = ["status", "matchid", "actual", "result", "map_values"]
PUBLIC = {"pending", "no_match", "graded", "void", "higher", "lower", "push", ""}
STAGE = "setup"


def grader(rev):
    # Only the pinned baseline and the reviewed checkout are executable.
    if rev not in (BASELINE, "HEAD"):
        raise ValueError()
    path = rev + ":hltv_scraper/props/grade.py"
    src = subprocess.check_output(["git", "-C", "before" if rev == BASELINE else ".", "show", path], stderr=subprocess.DEVNULL, timeout=10)
    mod = types.ModuleType("hltv_scraper.props._audit_" + rev[:8])
    mod.__package__ = "hltv_scraper.props"
    exec(compile(src, path, "exec"), mod.__dict__)
    return mod


def start_utc(frame):
    return pd.to_datetime(frame.start_time).dt.tz_localize(
        TZ, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")


def december(times):
    return (START <= times) & (times < END)


def history_scope(history, baseline):
    # Compute closing identities across the full history before trimming to
    # December. Preserve all pregame roster witnesses, including kills lines.
    closing = baseline.closing_lines(history, TZ)
    target = closing[(closing.market == "headshots") & december(closing.start_utc)]
    expected = target.set_index(ID, verify_integrity=True).sort_index()
    if target.empty:
        raise ValueError()
    keep = december(start_utc(history)) | baseline.prop_keys(history).isin(target.prop)
    return history[keep].copy(), expected


def snapshot(dsn, old, new):
    from hltv_scraper.db import Database
    from hltv_scraper.hs_fixtures import confirmed_walkovers

    with Database({"dsn": dsn, "connect_timeout": 8}, waits=()) as db:
        # Database.frame leaves the transaction open. confirmed_walkovers
        # exits the connection context, so read it last in the same snapshot.
        db.con.set_session(readonly=True, isolation_level="REPEATABLE READ", autocommit=False)
        with db.con.cursor() as cur:
            cur.execute("SHOW transaction_read_only")
            if cur.fetchone() != ("on",):
                raise RuntimeError()
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute("SET LOCAL lock_timeout = '3s'")
            cur.execute("SELECT now()")
            now = cur.fetchone()[0]
            cur.execute("""SELECT book,line_id,status,matchid,actual::integer,coalesce(result,''),coalesce(map_values,''),maps,line::float8
                    FROM prop_grades WHERE market='headshots'
                     AND start_time >= %s AND start_time < %s""", (START.to_pydatetime(), END.to_pydatetime()))
            as_shown = pd.DataFrame(cur.fetchall(),columns=ID+FIELDS+["maps","line"]).set_index(ID,verify_integrity=True).sort_index()
        start, end = START.date() - timedelta(days=1), END.date()
        order = ["matchid", "number", "teamid", "playerid"]
        before, after = [mod.load_stats(db, start, end).sort_values(order).reset_index(drop=True)
                         for mod in (old, new)]
        if before.empty or not before.equals(after[before.columns]):
            raise ValueError()
        archive = new.load_archived_headshots(db)
        defaults = confirmed_walkovers(db)
    return now, before, after, defaults, as_shown, archive


non_hs = []
def evaluate(mod, history, expected, stats, now, defaults, **kw):
    results = mod.grade(history, stats, now=now, tz=TZ, verified_defaults=defaults, **kw)
    subset = results[(results.market == "headshots") & december(start_utc(results))]
    rows = subset.set_index(ID, verify_integrity=True).sort_index()
    if (not rows.index.equals(expected.index)
            or not rows[["maps", "line", "start_time"]].equals(expected[["maps", "line", "start_time"]])
            or not set(rows.status).issubset(PUBLIC) or not set(rows.result).issubset(PUBLIC)):
        raise ValueError()
    non_hs.append(results.loc[results.market!='headshots',ID+FIELDS].reset_index(drop=True))
    print("HISTORY archive retention with listed team checks",int(rows.note.fillna("").str.startswith("Retained").sum()))
    return rows


def sample(row):
    values = str(row.map_values)
    return dict(status=row.status, match=None if pd.isna(row.matchid) else int(row.matchid),
                actual=None if pd.isna(row.actual) else int(row.actual), result=row.result,
                maps=values if re.fullmatch(r"[0-9]{1,3}(?:\+[0-9]{1,3}){0,4}", values) else None)


def report(before, after):
    # Compare line identities internally. Never print line IDs, player/team
    # names, raw notes, SQL text, paths, errors, or credentials.
    changed = before[FIELDS].fillna({"matchid": -1, "actual": -1}).ne(
        after[FIELDS].fillna({"matchid": -1, "actual": -1}))
    mask = changed.any(axis=1)
    shifts = Counter(a + " -> " + b for a, b in zip(before.status, after.status) if a != b)
    examples = []
    # Include grade-to-grade score changes before routine unresolved lines.
    priority = (before.status == "graded") & (after.status == "graded")
    for key in list(before.index[mask & priority])[:15] + list(before.index[mask & ~priority])[:15]:
        a, b = before.loc[key], after.loc[key]
        line = float(a.line)
        examples.append(dict(book=key[0] if key[0] in ("prizepicks", "underdog") else "other",
                             selection=str(a.maps) if re.fullmatch(r"[1-5](?:-[1-5])?", str(a.maps)) else None,
                             line=line if math.isfinite(line) else None, old=sample(a), new=sample(b)))
        if len(examples) == 15:
            break
    return dict(period="All recorded offers", closing_headshots=len(before), changed=int(mask.sum()),
                before=dict(Counter(before.status)), after=dict(Counter(after.status)),
                status_changes=dict(shifts), changed_fields={k: int(v) for k, v in changed.sum().items()},
                changed_while_graded=int((priority & mask).sum()), examples=examples)


def main():
    global STAGE, START
    dsn = os.environ.pop("HLTV_DB_DSN")
    sys.path.insert(0, str(Path.cwd()))
    STAGE = "trusted git revisions"
    old, new = grader(BASELINE), grader("HEAD")
    STAGE = "closing lines"
    history = pd.read_csv(Path(sys.argv[1]), dtype={"line_id": str})
    START = start_utc(history.loc[history.market=='headshots']).min().floor('D')
    if START < pd.Timestamp('2024-01-01', tz='UTC'):
        raise RuntimeError()
    print('HISTORY', START.isoformat(), len(history))
    scoped, expected = history_scope(history, old)
    STAGE = "read-only snapshot"
    now, prior, candidate, defaults, shown, archive = snapshot(dsn, old, new)
    STAGE = "baseline grade"
    before = evaluate(old, scoped, expected, prior, now, defaults)
    STAGE = "candidate grade"
    after = evaluate(new, scoped, expected, candidate, now, defaults,archived_headshots=archive)
    print("HISTORY non-HS unchanged",len(non_hs[0]),non_hs[0].equals(non_hs[1]))
    STAGE = "aggregate comparison"
    result = report(before,after)
    print(json.dumps(result, allow_nan=False, indent=2))
    STAGE="published vs candidate"
    common = shown.index.intersection(after.index)
    print("PUBLISHED",len(shown),len(after),len(common))
    STAGE = "verify current HS reports and incomplete series"
    for label, frame in (("store", shown), ("candidate", after)):
        original = frame[frame.matchid.isin((2401406, 2401407, 2401259))]
        completed = original[(original.status == "graded") & original.actual.notna()]
        print("HISTORY originally reported", label, len(original), len(completed),
              dict(Counter(completed.result)), dict(Counter(completed.index.get_level_values("book"))))
        partial = frame[frame.index.get_level_values("line_id").isin(new.METANOIA_OFFERS)]
        print("HISTORY forfeit", label, len(partial), dict(Counter(partial.status)))
        if label == "candidate" and (len(partial) != 7 or not (partial.status == "void").all()
                or not (partial.matchid == 2399183).all() or not partial.actual.isna().all()):
            raise ValueError()
    STAGE = "published vs candidate"
    a,b = shown.loc[common].copy(),after.loc[common].copy()
    for frame in (a,b):
        for key in ("map_values","result"):
            frame[key]=frame[key].fillna("")
    diff=report(a,b)
    print("CHANGES", json.dumps({k:v for k,v in diff.items() if k!='examples'}))
    for tag in ('legacy','december'):
        sel=expected.loc[common].start_utc < pd.Timestamp("2026-12-01",tz="UTC")
        if tag=='december':
            sel=~sel
        pair=report(a[sel],b[sel])
        print("DEC",tag,json.dumps({k:v for k,v in pair.items() if k!='examples'}))
    unresolved=after.loc[after.status.isin(['pending','no_match'])].join(expected[['start_utc','team','opponent']],rsuffix='_book')
    for key,group in unresolved.groupby(['team_book','opponent_book','start_utc']):
        if key[2]>=pd.Timestamp('2026-12-01',tz='UTC'):
            print("GRADE",len(group),re.sub(r'[^a-zA-Z0-9 .+-]','',str(key[0]))[:32],re.sub(r'[^a-zA-Z0-9 .+-]','',str(key[1]))[:32],key[2].isoformat())
    changed=a[FIELDS].fillna({"matchid":-1,"actual":-1}).ne(b[FIELDS].fillna({"matchid":-1,"actual":-1})).any(axis=1)
    for key in list(a.index[changed])[:60]:
        left,right=a.loc[key],b.loc[key]
        print("REVIEW", key[0] if key[0] in ("prizepicks","underdog") else "other",float(left.line),float(right.line),
              json.dumps(sample(left)),json.dumps(sample(right)))
    mask = before[FIELDS].fillna({"matchid": -1,"actual": -1}).ne(after[FIELDS].fillna({"matchid": -1,"actual":-1})).any(axis=1)
    groups=Counter()
    clean=lambda s: re.sub("[^a-zA-Z0-9 ._*/+-]", "", str(s))[:40]
    for key in before.index[mask]:
        a, b, e = before.loc[key], after.loc[key], expected.loc[key]
        match = int(a.matchid) if not pd.isna(a.matchid) else 0
        official = candidate[candidate.matchid == match]
        summ = ','.join(sorted(set(map(clean,official.team))))
        counts = ','.join(str((len(m),int(m.hs.notna().sum()))) for _,m in official.groupby('number'))
        groups[(match,summ,counts,clean(e.team),clean(e.opponent),a.status,b.status,clean(a.note),clean(b.note))]+=1
    for k,c in groups.most_common(60):
        print("SHIFT",c,*k,sep='|')


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Comparison aborted during {STAGE} ({type(exc).__name__})", file=sys.stderr)
        raise SystemExit(1) from None
