"""Round history of maps that went to overtime (parser version 2) and the archive backfill.

Fixtures: four real overview pages from the 2026-10-15 page archive, byte for byte (md5 as in its manifest):
185415 NAVI Junior 11-13 Preasy (Inferno, regulation), 185498 Wildcard 13-0 BOSS (Ancient), 185441 UNiTY 12-16
Partizan (Mirage, one overtime), 230497 Gentle Mates 34-32 Eternal Fire (7 overtimes, 42 overtime rounds).
reference_rounds.json is what an independent implementation (research/cs2_accuracy_2y rounds_from_archive.py,
identical to the stored rounds on 42,623 regulation maps) read from the same pages.
"""
import csv
import gzip
import hashlib
import io
import json
import tarfile
from collections import Counter
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from hltv_scraper.parsers import mapstats_version, parse_mapstats_detail, parse_rounds
from hltv_scraper.parsers.mapstats import RoundHistoryError

ARCHIVE = Path(__file__).parent / "fixtures" / "mapstats_archive"
REFERENCE = json.loads((ARCHIVE / "reference_rounds.json").read_text())
PAGES = {185415: ("NAVI Junior", 10371, 11, "Preasy", 12334, 13, "Inferno", 2376487),
         185498: ("Wildcard", 12257, 13, "BOSS", 12534, 0, "Ancient", 2376419),
         185441: ("UNiTY", 12267, 12, "Partizan", 11838, 16, "Mirage", 2376388),
         230497: ("Gentle Mates", 0, 34, "Eternal Fire", 0, 32, None, None)}


def page(sid: int) -> str:
    return gzip.decompress((ARCHIVE / f"{sid}.html.gz").read_bytes()).decode("utf-8")


@pytest.mark.parametrize("sid", sorted(PAGES))
def test_archived_pages_read_like_the_reference(sid):
    rounds = parse_rounds(page(sid))
    assert [[r.round, r.half, r.winner, r.winner_side, r.win_type] for r in rounds] == REFERENCE[str(sid)]
    a, _, wa, b, _, wb, _, _ = PAGES[sid]
    assert Counter(r.winner for r in rounds) == {k: v for k, v in {a: wa, b: wb}.items() if v}
    assert len(rounds) == wa + wb and [r.round for r in rounds] == list(range(1, wa + wb + 1))


def test_overtime_rounds_and_halves_number_on():
    """Version 1 stored no rounds at all here (4 team rows); now regulation 1-24, overtime 25+."""
    d = parse_mapstats_detail(page(185441))
    assert d.rounds_error is None and len(d.headshots) == 10
    assert len(d.rounds) == 28 and [r.round for r in d.rounds] == list(range(1, 29))
    assert [r.half for r in d.rounds] == [1] * 12 + [2] * 12 + [3] * 3 + [4]
    assert Counter(r.winner for r in d.rounds[:24]) == {"UNiTY": 12, "Partizan": 12}      # 12-12 after regulation
    assert Counter(r.winner for r in d.rounds[24:]) == {"Partizan": 4}
    long = parse_rounds(page(230497))
    assert len(long) == 66 and max(r.half for r in long) == 16                             # 2 + 7 overtimes x 2
    assert Counter(r.half for r in long if r.half >= 3) == {h: 3 for h in range(3, 17)}


def _soup(sid):
    return BeautifulSoup(page(sid), "html.parser")


def test_unpairable_overtime_rows_are_an_error_not_silence():
    soup = _soup(185441)
    soup.select("div.round-history-overtime .round-history-team-row")[1].decompose()
    with pytest.raises(RoundHistoryError, match="1 team rows"):
        parse_rounds(str(soup))
    d = parse_mapstats_detail(str(soup))                         # the scoreboard is still read
    assert d.rounds == [] and "team rows" in d.rounds_error and len(d.headshots) == 10


def test_running_score_and_final_score_are_checked():
    soup = _soup(185441)
    soup.select("div.round-history-overtime .round-history-outcome[title='12-14']")[0]["title"] = "12-15"
    with pytest.raises(RoundHistoryError, match="score '12-15' on the page"):
        parse_rounds(str(soup))
    soup = _soup(185441)
    soup.select_one(".match-info-box .team-right .bold").string = "17"
    with pytest.raises(RoundHistoryError, match="differ from the map score"):
        parse_rounds(str(soup))
    soup = _soup(185441)                                         # an overtime round dropped from both rows
    for row in soup.select("div.round-history-overtime .round-history-team-row"):
        row.select(".round-history-outcome")[3]["src"] = "/img/static/scoreboard/emptyHistory.svg"
    with pytest.raises(RoundHistoryError):
        parse_rounds(str(soup))


def test_economy_pages_keep_their_own_version():
    """Only overview pages are due again after this bump: economy pages hold no overtime at the source."""
    assert mapstats_version("overview") == 2 and mapstats_version("economy") == 1


# ---------------------------------------------------------------- database


def _setup(db, sid, stored_rounds=None, version=1):
    """One map's match (teams, map score, match_maps) and its overview page row as the 2026-10-15 archive
    left it (page read by ``version``, HTML not in the database)."""
    a, ida, wa, b, idb, wb, mapname, mid = PAGES[sid]
    with db.con, db.con.cursor() as cur:
        mapid = db._map_id(cur, mapname)
        cur.execute("INSERT INTO teams (teamid, name) VALUES (%s, %s), (%s, %s) ON CONFLICT DO NOTHING", (ida, a, idb, b))
        cur.execute("INSERT INTO match_overview (matchid, event, date) VALUES (%s, 'e', '2024-10-01')", (mid,))
        for tid, w in ((ida, wa), (idb, wb)):
            cur.execute("INSERT INTO matches (matchid, teamid, mapid, sideid, score) VALUES (%s, %s, 0, 0, %s), (%s, %s, %s, 0, %s)",
                        (mid, tid, int(w > (wa + wb - w)), mid, tid, mapid, w))
        cur.execute("INSERT INTO match_maps (matchid, number, mapid, mapstatsid, url) VALUES (%s, 1, %s, %s, '/x')", (mid, mapid, sid))
        cur.execute("INSERT INTO mapstats_pages (mapstatsid, kind, matchid, parser_version) VALUES (%s, 'overview', %s, %s), "
                    "(%s, 'economy', %s, 1)", (sid, mid, version, sid, mid))
        if stored_rounds:
            cur.executemany("INSERT INTO map_rounds (mapstatsid, matchid, round, half, winnerid, winner_side, win_type) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s)", [(sid, mid, *r) for r in stored_rounds])
    return mid, ida, idb


def _rows(db, sid):
    return db.frame("SELECT round, half, winnerid, winner_side, win_type FROM map_rounds WHERE mapstatsid = %(s)s "
                    "ORDER BY round", {"s": sid}).values.tolist()


def test_overtime_map_is_stored_with_every_round(db):
    mid, unity, partizan = _setup(db, 185441)
    db.save_mapstats_overview(mid, 185441, parse_mapstats_detail(page(185441)))
    rows = _rows(db, 185441)
    assert len(rows) == 28 and Counter(r[2] for r in rows) == {partizan: 16, unity: 12}
    assert [r[1] for r in rows[24:]] == [3, 3, 3, 4]
    assert db.frame("SELECT count(*) AS n FROM mapstats_page_status")["n"][0] == 0
    assert db.frame("SELECT parser_version FROM mapstats_pages WHERE kind = 'overview'")["parser_version"][0] == 2
    assert db.frame("SELECT parser_version FROM mapstats_pages WHERE kind = 'economy'")["parser_version"][0] == 1
    assert 185441 not in [t[1] for t in db.mapstats_todo("overview")]


def test_round_history_that_disagrees_with_the_match_page_keeps_stored_rounds(db):
    mid, unity, partizan = _setup(db, 185441)
    db.save_mapstats_overview(mid, 185441, parse_mapstats_detail(page(185441)))
    before = _rows(db, 185441)
    with db.con, db.con.cursor() as cur:                     # the match page now says 13-16
        cur.execute("UPDATE matches SET score = 13 WHERE matchid = %s AND teamid = %s AND mapid <> 0", (mid, unity))
    db.save_mapstats_overview(mid, 185441, parse_mapstats_detail(page(185441)))
    assert _rows(db, 185441) == before                       # nothing deleted, nothing rewritten
    st = db.frame("SELECT kind, last_error, not_before FROM mapstats_page_status")
    assert st["kind"].tolist() == ["rounds"] and "match page score" in st["last_error"][0] and st["not_before"].isna().all()
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10   # the scoreboard is stored either way


def test_overview_version_bump_does_not_queue_economy_pages(db):
    _setup(db, 185441)
    assert [t[1] for t in db.mapstats_todo("overview")] == [185441]          # read by version 1: due again
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_pages SET parser_version = 2 WHERE kind = 'overview'")
    assert db.mapstats_todo("overview") == [] and db.mapstats_todo("economy") == []


def _archive(tmp_path, sids, corrupt=()):
    """A one-part archive in the 2026-10-15 layout (part-000.tar + part-000.csv manifest)."""
    tar_path, rows = tmp_path / "part-000.tar", []
    with tarfile.open(tar_path, "w") as tar:
        for sid in sids:
            data = (ARCHIVE / f"{sid}.html.gz").read_bytes()
            md5 = hashlib.md5(data).hexdigest()
            if sid in corrupt:
                data = gzip.compress(b"<html>changed</html>")
            info = tarfile.TarInfo(f"overview/{sid}.html.gz")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
            rows.append({"mapstatsid": sid, "kind": "overview", "matchid": PAGES[sid][7], "parser_version": 1,
                         "fetched_at": "", "bytes": len(data), "md5": md5, "part": "part-000.tar",
                         "member": f"overview/{sid}.html.gz"})
    with open(tmp_path / "part-000.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    return str(tmp_path)


def test_archive_import_writes_only_missing_rounds(db, tmp_path):
    from hltv_scraper import archive_rounds

    regulation = [(r[0], r[1], 10371 if r[2] == "NAVI Junior" else 12334, r[3], r[4]) for r in REFERENCE["185415"]]
    _setup(db, 185415, stored_rounds=regulation)             # stored by version 1: identical
    _setup(db, 185441)                                       # overtime: version 1 stored nothing
    wrong = [(r[0], r[1], 12257, "ct", "elimination") for r in REFERENCE["185498"]]
    _setup(db, 185498, stored_rounds=wrong)                  # stored rows that differ from the page: reported only
    folder = _archive(tmp_path, [185415, 185441, 185498])
    stored = {s: _rows(db, s) for s in (185415, 185498)}

    dry = archive_rounds.run(db, folder, include_database=False)
    assert dry["rows_written"] == 28 and dry["ot_maps_written"] == 1 and dry["ot_rounds_written"] == 4
    assert dry["counts"] == {"already_equal": 1, "to_write_overtime": 1, "stored_differs": 1}
    assert _rows(db, 185441) == [] and db.frame("SELECT max(parser_version) AS v FROM mapstats_pages")["v"][0] == 1

    report = tmp_path / "report.csv"
    done = archive_rounds.run(db, folder, commit=True, mark_parsed=True, include_database=False,
                              checkpoint=str(tmp_path / "cp.json"), report=str(report))
    assert done["rows_written"] == 28 and done["marked"] == 2
    assert len(_rows(db, 185441)) == 28 and {s: _rows(db, s) for s in (185415, 185498)} == stored
    versions = db.frame("SELECT mapstatsid, parser_version FROM mapstats_pages WHERE kind = 'overview' ORDER BY 1")
    assert versions.values.tolist() == [[185415, 2], [185441, 2], [185498, 1]]   # the differing page is read again
    assert "stored_differs" in report.read_text()
    rev = db.frame("SELECT name, rows, note FROM data_revisions")
    assert rev["rows"].tolist() == [28] and json.loads(rev["note"][0])["parser_version"] == 2

    # resumable: a finished part is skipped; and a fresh run writes nothing
    assert archive_rounds.run(db, folder, commit=True, include_database=False,
                              checkpoint=str(tmp_path / "cp.json"))["rows_written"] == 28   # from the checkpoint
    again = archive_rounds.run(db, folder, commit=True, mark_parsed=True, include_database=False)
    assert again["rows_written"] == 0 and again["counts"]["already_equal"] == 2
    assert len(db.frame("SELECT * FROM data_revisions")) == 1


def test_archive_import_rejects_a_page_that_does_not_match_its_manifest(db, tmp_path):
    from hltv_scraper import archive_rounds

    _setup(db, 185441)
    folder = _archive(tmp_path, [185441], corrupt={185441})
    out = archive_rounds.run(db, folder, commit=True, include_database=False)
    assert out["counts"] == {"md5_mismatch": 1} and out["rows_written"] == 0 and _rows(db, 185441) == []


def test_archive_import_checks_the_match_page_score(db, tmp_path):
    from hltv_scraper import archive_rounds

    mid, unity, _ = _setup(db, 185441)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE matches SET score = 13 WHERE matchid = %s AND teamid = %s AND mapid <> 0", (mid, unity))
    out = archive_rounds.run(db, _archive(tmp_path, [185441]), commit=True, mark_parsed=True, include_database=False)
    assert out["counts"] == {"check_failed": 1} and _rows(db, 185441) == [] and out["marked"] == 0


def test_archive_import_reads_pages_still_in_the_database(db):
    from hltv_scraper import archive_rounds

    mid, _, _ = _setup(db, 185441)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_pages SET html_gz = %s WHERE mapstatsid = 185441 AND kind = 'overview'",
                    ((ARCHIVE / "185441.html.gz").read_bytes(),))
    out = archive_rounds.run(db, None, commit=True, mark_parsed=True)
    assert out["rows_written"] == 28 and len(_rows(db, 185441)) == 28
