"""Round histories (overtime included) from archived map-stats overview pages, written into map_rounds.

Overview parser version 1 stored no rounds at all for a map that went to overtime (two round-history boxes = four
team rows, which it did not expect); version 2 reads them, and would download every such page from HLTV again. The pages themselves were archived on disk before their HTML left the database
(``<kind>/<mapstatsid>.html.gz`` members in ``part-*.tar``, each with a ``part-*.csv`` manifest: mapstatsid,
kind, matchid, parser_version, fetched_at, bytes, md5, part, member). This reads them again with the current
parser - no network - and fills in the maps that have no rounds:

* only ``map_rounds`` rows of maps that have NO rows yet are written; existing rows are never changed. A map
  whose stored rows differ from the page is reported, not overwritten.
* every map is checked before it is written: the running score on the round icons counts up round by round
  (the parser's own check), each team's wins equal its map score on the match page (``matches``), so the round
  count equals the final total, and both team names resolve to the two different teams of the match.
* a page whose HTML is still in the database (read after the archive was made) is taken from there instead.
* dry run by default; ``commit=True`` writes in batches (one transaction each) and keeps a checkpoint so an
  interrupted run carries on where it stopped. Running it again writes nothing (the maps have rows then).
* with ``mark_parsed`` an overview page whose stored rounds now equal what the current parser reads from it is
  marked as read by the current parser version (mapstats_pages.parser_version): the scoreboard part of the
  parser did not change, so the page holds nothing new, and the scraper does not download it from HLTV again.
* a committed run that wrote rows is recorded as one row in ``data_revisions``.

Economy pages are not touched: HLTV's economy page has no overtime tables.
"""

from __future__ import annotations

import csv
import glob
import gzip
import hashlib
import json
import logging
import os
import tarfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

from psycopg2.extras import execute_values

log = logging.getLogger(__name__)

REVISIONS_DDL = """CREATE TABLE IF NOT EXISTS data_revisions (
    id         SERIAL PRIMARY KEY,
    name       TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    rows       BIGINT NOT NULL,
    note       TEXT
)"""


def parse_page(item):
    """(mapstatsid, source, html bytes gz | str) -> (mapstatsid, source, rounds | None, error | None).
    Runs in worker processes: parsing a page is the slow part."""
    from .parsers.common import make_soup
    from .parsers.mapstats import MapStatsParseError, _rounds

    sid, source, page = item
    try:
        html = gzip.decompress(page).decode("utf-8", "replace") if isinstance(page, (bytes, bytearray)) else page
        rounds = _rounds(make_soup(html))      # exactly what a scan stores from the same page
    except MapStatsParseError as e:
        return sid, source, None, str(e)
    except Exception as e:   # a damaged page: reported, never written
        return sid, source, None, f"{type(e).__name__}: {e}"
    return sid, source, [(r.round, r.half, r.winner, r.winner_side, r.win_type) for r in rounds], None


@dataclass
class Summary:
    counts: Counter = field(default_factory=Counter)
    rows_written: int = 0
    ot_maps_written: int = 0
    ot_rounds_written: int = 0
    marked: int = 0
    problems: list = field(default_factory=list)   # (mapstatsid, status, detail)

    def as_dict(self) -> dict:
        return {"counts": dict(self.counts), "rows_written": self.rows_written, "ot_maps_written": self.ot_maps_written,
                "ot_rounds_written": self.ot_rounds_written, "marked": self.marked}

    def add(self, other: dict) -> None:
        self.counts.update(other.get("counts", {}))
        self.rows_written += other.get("rows_written", 0)
        self.ot_maps_written += other.get("ot_maps_written", 0)
        self.ot_rounds_written += other.get("ot_rounds_written", 0)
        self.marked += other.get("marked", 0)


def archive_members(archive: str):
    """(part tar path, {member: (mapstatsid, md5)}) for every overview page in the archive, part by part."""
    for manifest in sorted(glob.glob(os.path.join(archive, "part-*.csv"))):
        with open(manifest, newline="", encoding="utf-8") as f:
            want = {r["member"]: (int(r["mapstatsid"]), r["md5"]) for r in csv.DictReader(f) if r["kind"] == "overview"}
        yield manifest[:-4] + ".tar", want


class Importer:
    def __init__(self, db, commit: bool = False, mark_parsed: bool = False, batch: int = 500, workers: int = 1):
        from .parsers import MAPSTATS_VERSIONS

        self.db, self.commit, self.mark_parsed, self.batch, self.workers = db, commit, mark_parsed, batch, workers
        self.version = MAPSTATS_VERSIONS["overview"]
        self._load()

    # -- what the database holds (read once, in bulk) ---------------------------------------
    def _load(self) -> None:
        with self.db.con.cursor() as cur:
            cur.execute("SELECT mapstatsid, matchid, parser_version, html_gz IS NOT NULL FROM mapstats_pages WHERE kind = 'overview'")
            self.pages = {sid: (mid, ver, has_html) for sid, mid, ver, has_html in cur.fetchall()}
            cur.execute("SELECT mm.mapstatsid, mm.matchid FROM match_maps mm JOIN match_overview mo USING (matchid) "
                        "WHERE mm.mapstatsid IS NOT NULL")
            self.maps = dict(cur.fetchall())
            cur.execute("SELECT DISTINCT m.matchid, t.name, t.teamid FROM matches m JOIN teams t USING (teamid) WHERE m.mapid = 0")
            self.teams: dict[int, dict[str, int]] = {}
            for mid, name, tid in cur.fetchall():
                self.teams.setdefault(mid, {})[name] = tid
            cur.execute("SELECT mm.mapstatsid, m.teamid, m.score FROM match_maps mm JOIN matches m ON m.matchid = mm.matchid "
                        "AND m.mapid = mm.mapid AND m.sideid = 0 WHERE mm.mapstatsid IS NOT NULL AND m.score IS NOT NULL")
            self.scores: dict[int, dict[int, int]] = {}
            for sid, tid, score in cur.fetchall():
                self.scores.setdefault(sid, {})[tid] = score
        self.db.con.commit()

    def _existing(self, ids: list[int]) -> dict[int, list[tuple]]:
        out: dict[int, list[tuple]] = {}
        with self.db.con.cursor() as cur:
            cur.execute("SELECT mapstatsid, round, half, winnerid, winner_side, win_type FROM map_rounds "
                        "WHERE mapstatsid = ANY(%s) ORDER BY mapstatsid, round", (ids,))
            for sid, *row in cur.fetchall():
                out.setdefault(sid, []).append(tuple(row))
        self.db.con.commit()
        return out

    # -- one batch of parsed pages -----------------------------------------------------------
    def _rows(self, sid: int, rounds: list[tuple]) -> list[tuple]:
        """Checked map_rounds rows (raises ValueError with the reason)."""
        mid = self.maps[sid]
        teams, score = self.teams.get(mid, {}), self.scores.get(sid, {})
        if len(score) != 2:
            raise ValueError("no map score on the match page to check the rounds against")
        names = {r[2] for r in rounds}
        lookup = self.db._team_lookup(teams)          # the same name -> team lookup a scan uses
        ids = {n: lookup(n) for n in names}
        if None in ids.values() or len(set(ids.values())) != len(ids) or not set(ids.values()) <= set(score):
            raise ValueError(f"team names {sorted(names)} do not resolve to different teams of the match")
        rows = [(sid, mid, rnd, half, ids[winner], side, how) for rnd, half, winner, side, how in rounds]
        won = {t: sum(1 for r in rows if r[4] == t) for t in score}
        if won != score or len(rows) != sum(score.values()):
            raise ValueError(f"round history wins {won} differ from the match page score {score}")
        return rows

    def handle(self, results: list[tuple], summary: Summary) -> None:
        """results: (mapstatsid, source, rounds | None, error | None)."""
        existing = self._existing([r[0] for r in results if r[2]])
        inserts, mark = [], []
        for sid, source, rounds, error in results:
            if error is not None:
                summary.counts["parse_error"] += 1
                summary.problems.append((sid, "parse_error", error[:300]))
                continue
            if not rounds:
                summary.counts["no_round_history"] += 1
                if sid not in existing:
                    mark.append(sid)   # nothing on the page, nothing stored: what the current parser reads too
                continue
            try:
                rows = self._rows(sid, rounds)
            except ValueError as e:
                summary.counts["check_failed"] += 1
                summary.problems.append((sid, "check_failed", str(e)[:300]))
                continue
            mine = [r[2:] for r in rows]
            if sid in existing:
                if existing[sid] == mine:
                    summary.counts["already_equal"] += 1
                    mark.append(sid)
                else:
                    summary.counts["stored_differs"] += 1
                    summary.problems.append((sid, "stored_differs", f"{len(existing[sid])} stored rows, {len(mine)} on the page"))
                continue
            overtime = sum(1 for r in rows if r[3] >= 3)
            summary.counts["to_write_overtime" if overtime else "to_write_regulation"] += 1
            inserts.append((sid, rows, overtime))
        if not self.commit:
            summary.rows_written += sum(len(r) for _, r, _ in inserts)          # would be written
            summary.ot_maps_written += sum(1 for *_, ot in inserts if ot)
            summary.ot_rounds_written += sum(ot for *_, ot in inserts)
            summary.marked += len(mark) + len(inserts)
            return
        with self.db.con, self.db.con.cursor() as cur:
            ids = [sid for sid, _, _ in inserts]
            cur.execute("SELECT DISTINCT mapstatsid FROM map_rounds WHERE mapstatsid = ANY(%s)", (ids,))
            taken = {r[0] for r in cur.fetchall()}            # stored meanwhile by a scan: left alone
            fresh = [(sid, rows, ot) for sid, rows, ot in inserts if sid not in taken]
            if len(fresh) < len(inserts):
                summary.counts["stored_meanwhile"] += len(inserts) - len(fresh)
            values = [row for _, rows, _ in fresh for row in rows]
            if values:
                execute_values(cur, "INSERT INTO map_rounds (mapstatsid, matchid, round, half, winnerid, winner_side, win_type) "
                                    "VALUES %s ON CONFLICT (mapstatsid, round) DO NOTHING", values, page_size=len(values))
                inserted = cur.rowcount
                if values and inserted != len(values):
                    # a scan stored some of these maps while this batch ran (ON CONFLICT waited for it): fine
                    # when its rows are the same as ours; anything else rolls the batch back
                    cur.execute("SELECT mapstatsid, round, half, winnerid, winner_side, win_type FROM map_rounds "
                                "WHERE mapstatsid = ANY(%s) ORDER BY mapstatsid, round", (ids,))
                    now: dict[int, list[tuple]] = {}
                    for sid, *row in cur.fetchall():
                        now.setdefault(sid, []).append(tuple(row))
                    bad = [sid for sid, rows, _ in fresh if now.get(sid) != [r[2:] for r in rows]]
                    if bad:
                        raise RuntimeError(f"maps {bad[:5]} hold other rounds than this batch wrote - rolled back")
                    summary.counts["rows_stored_meanwhile"] += len(values) - inserted
            summary.rows_written += inserted if values else 0
            summary.ot_maps_written += sum(1 for *_, ot in fresh if ot)
            summary.ot_rounds_written += sum(ot for *_, ot in fresh)
            if self.mark_parsed:
                done = mark + [sid for sid, _, _ in fresh]
                if done:
                    cur.execute("UPDATE mapstats_pages SET parser_version = %s WHERE kind = 'overview' "
                                "AND mapstatsid = ANY(%s) AND parser_version < %s", (self.version, done, self.version))
                    summary.marked += cur.rowcount

    # -- sources -----------------------------------------------------------------------------
    def archive_items(self, tar_path: str, want: dict, summary: Summary):
        with tarfile.open(tar_path) as tar:
            for member in tar:
                hit = want.get(member.name)
                if hit is None:
                    continue
                sid, md5 = hit
                if sid not in self.maps or sid not in self.pages:
                    summary.counts["not_in_database"] += 1
                    continue
                if self.pages[sid][2]:
                    summary.counts["newer_page_in_database"] += 1   # read from the database instead
                    continue
                data = tar.extractfile(member).read()
                if hashlib.md5(data).hexdigest() != md5:
                    summary.counts["md5_mismatch"] += 1
                    summary.problems.append((sid, "md5_mismatch", member.name))
                    continue
                yield sid, "archive:" + os.path.basename(tar_path), data

    def database_items(self, summary: Summary, batch: int = 100):
        ids = sorted(sid for sid, (_, _, has_html) in self.pages.items() if has_html and sid in self.maps)
        for i in range(0, len(ids), batch):
            with self.db.con.cursor() as cur:
                cur.execute("SELECT mapstatsid, html_gz FROM mapstats_pages WHERE kind = 'overview' AND mapstatsid = ANY(%s) "
                            "AND html_gz IS NOT NULL", (ids[i:i + batch],))
                rows = cur.fetchall()
            self.db.con.commit()
            for sid, blob in rows:
                yield sid, "db:mapstats_pages", bytes(blob)

    def run_items(self, items, summary: Summary, pool=None) -> None:
        """Parse and store in batches of ``batch`` pages (only one batch of pages in memory at a time)."""
        chunk: list = []
        for item in items:
            chunk.append(item)
            if len(chunk) >= self.batch:
                self._parse_and_handle(chunk, summary, pool)
                chunk = []
        if chunk:
            self._parse_and_handle(chunk, summary, pool)

    def _parse_and_handle(self, chunk: list, summary: Summary, pool) -> None:
        results = list(pool.map(parse_page, chunk, chunksize=8) if pool else map(parse_page, chunk))
        self.handle(results, summary)


def record_revision(db, name: str, rows: int, note: str) -> None:
    with db.con, db.con.cursor() as cur:
        cur.execute(REVISIONS_DDL)
        cur.execute("INSERT INTO data_revisions (name, rows, note) VALUES (%s, %s, %s)", (name, rows, note))


def run(db, archive: str | None, commit: bool = False, mark_parsed: bool = False, checkpoint: str | None = None,
        workers: int = 1, batch: int = 500, include_database: bool = True, report: str | None = None,
        revision_name: str = "map_rounds overtime backfill from archived overview pages (parser v2)") -> dict:
    """Read every archived overview page (and the pages still in the database) and fill in map_rounds.
    Returns the summary (counts per outcome, rows written, overtime maps / rounds written, pages marked)."""
    importer = Importer(db, commit=commit, mark_parsed=mark_parsed, batch=batch, workers=workers)
    state = {"done": [], "summary": {}}
    if checkpoint and os.path.exists(checkpoint):
        with open(checkpoint, encoding="utf-8") as f:
            state = json.load(f)
        log.info("resuming: %d sources already done", len(state["done"]))
    total, this_run = Summary(), Summary()
    total.add(state["summary"])
    started = time.time()

    def save_state():
        if checkpoint:
            tmp = checkpoint + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"done": state["done"], "summary": total.as_dict()}, f)
            os.replace(tmp, checkpoint)

    def write_problems(problems):
        if report and problems:
            new = not os.path.exists(report)
            with open(report, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["mapstatsid", "status", "detail"])
                w.writerows(problems)

    sources = []
    if archive:
        sources += [(os.path.basename(tar), tar, want) for tar, want in archive_members(archive)]
    if include_database:
        sources.append(("database", None, None))
    pool = ProcessPoolExecutor(workers) if workers > 1 else None
    try:
        for name, tar, want in sources:
            if name in state["done"]:
                continue
            part = Summary()
            items = importer.archive_items(tar, want, part) if tar else importer.database_items(part)
            importer.run_items(items, part, pool)
            total.add(part.as_dict())
            this_run.add(part.as_dict())
            write_problems(part.problems)
            state["done"].append(name)
            if commit:
                save_state()
            log.info("%s: %s (%.0fs)", name, part.as_dict(), time.time() - started)
    finally:
        if pool:
            pool.shutdown()
    result = total.as_dict()
    if commit and this_run.rows_written:   # once per import: a resumed run that adds nothing records nothing
        record_revision(db, revision_name, total.rows_written,
                        json.dumps({"parser_version": importer.version, **result}, sort_keys=True))
    return result
