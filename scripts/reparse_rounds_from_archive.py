"""Fill in map_rounds (overtime included) from the archived map-stats overview pages - no HLTV requests.

    python scripts/reparse_rounds_from_archive.py --archive <dir>                 # dry run: counts only
    python scripts/reparse_rounds_from_archive.py --archive <dir> --commit --mark-parsed --checkpoint run.json

Writes only map_rounds rows of maps that have none (existing rows are never changed; a map whose stored rows differ
from its page is reported). With --mark-parsed, overview pages whose stored rounds now equal the current parser's
reading are marked as read by it, so the scraper does not download them again after the parser version bump.
Database: HLTV_DB_DSN (or database.ini), as for hltv-scraper. See hltv_scraper/archive_rounds.py.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from hltv_scraper import archive_rounds  # noqa: E402
from hltv_scraper.db import Database  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--archive", help="folder with part-*.tar + part-*.csv (the 2026-10-15 page archive)")
    ap.add_argument("--commit", action="store_true", help="write (default: dry run, nothing is written)")
    ap.add_argument("--mark-parsed", action="store_true", help="mark pages whose stored rounds equal the parse as read by the current parser")
    ap.add_argument("--no-database-pages", action="store_true", help="skip pages whose HTML is still in the database")
    ap.add_argument("--checkpoint", help="JSON file: sources finished so far (a committed run resumes from it)")
    ap.add_argument("--report", help="CSV of every map that was not written or confirmed, with the reason")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2), help="parsing processes")
    ap.add_argument("--batch", type=int, default=500, help="pages per database transaction")
    ap.add_argument("--config", help="database.ini (default: HLTV_DB_DSN)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not args.archive and args.no_database_pages:
        ap.error("nothing to read: give --archive and/or allow the database pages")
    with Database.from_config(args.config) as db:
        result = archive_rounds.run(db, args.archive, commit=args.commit, mark_parsed=args.mark_parsed,
                                    checkpoint=args.checkpoint, workers=args.workers, batch=args.batch,
                                    include_database=not args.no_database_pages, report=args.report)
    print(("COMMITTED " if args.commit else "DRY RUN (nothing written) ") + json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
