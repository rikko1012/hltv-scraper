"""Daily live check of dltv.org (the dota-live-check workflow): fetch the real pages, parse
them and check the result looks sane, so a layout change or a new bot check shows up before
the collector's own scans start failing.

    python -m dota.live_check --out out/ [--browser auto] [--timeout 90]

No database is needed. Every page and its parsed form (JSON) is written to ``--out`` for the
workflow's artifact. Exit code 0 when every check passes, 1 when one fails, 2 when DLTV's bot
check blocked every backend.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import asdict
from pathlib import Path

from . import dltv
from .collector import RANKING_URL, scrape_series
from .hltv_bridge import BlockedError, PageNotFound, add_browser_args, make_dltv_fetcher, options_from_args
from .models import Heroes

log = logging.getLogger("dota.live_check")

MATCHES_URL = dltv.matches_url()
RESULTS_URL = dltv.results_url()

MIN_MATCHES = 10
MIN_RESULTS = 10
MIN_RANKING = 20
SERIES_TRIES = 5  # the newest result may not have its games posted yet


def _save(out: Path | None, name: str, html: str | None = None, parsed=None) -> None:
    if out is None:
        return
    out.mkdir(parents=True, exist_ok=True)
    if html is not None:
        (out / f"{name}.html").write_text(html, encoding="utf-8")
    if parsed is not None:
        data = [asdict(x) for x in parsed] if isinstance(parsed, list) else asdict(parsed)
        (out / f"{name}.json").write_text(
            json.dumps(data, default=str, indent=2, ensure_ascii=False), encoding="utf-8")


def _page(fetcher, url: str, name: str, parse, out: Path | None, problems: list[str]):
    """Fetch and parse one page; a parse error or a 404 is a problem, a block is raised."""
    try:
        html = fetcher.get(url)
    except PageNotFound as e:
        problems.append(f"{name}: {e}")
        return None
    try:
        parsed = parse(html)
    except dltv.ParseError as e:
        _save(out, name, html)
        problems.append(f"{name}: {url} did not parse ({e})")
        return None
    _save(out, name, html, parsed)
    return parsed


def run(fetcher, out: Path | None = None, series_tries: int = SERIES_TRIES) -> list[str]:
    """Run every check with ``fetcher``; returns the problems found (empty when healthy).

    ``BlockedError`` is passed on: a blocked run is not a layout problem."""
    problems: list[str] = []

    matches = _page(fetcher, MATCHES_URL, "matches", dltv.parse_listing, out, problems)
    if matches is not None:
        log.info("matches: %d listed (%d live)", len(matches), sum(m.status == "live" for m in matches))
        if len(matches) < MIN_MATCHES:
            problems.append(f"matches: only {len(matches)} listed series (expected >= {MIN_MATCHES})")

    results = _page(fetcher, RESULTS_URL, "results", dltv.parse_listing, out, problems)
    finished = [m for m in results or [] if m.status == "finished"]
    if results is not None:
        log.info("results: %d listed, %d finished", len(results), len(finished))
        if len(finished) < MIN_RESULTS:
            problems.append(f"results: only {len(finished)} finished series (expected >= {MIN_RESULTS})")

    ranking = _page(fetcher, RANKING_URL, "ranking", dltv.parse_ranking, out, problems)
    if ranking is not None:
        log.info("ranking: %d teams", len(ranking))
        if len(ranking) < MIN_RANKING:
            problems.append(f"ranking: only {len(ranking)} teams (expected >= {MIN_RANKING})")

    if finished:
        heroes = Heroes()
        good = None
        tried = []
        for m in finished[:series_tries]:
            tried.append(m.url)
            try:
                series, html = scrape_series(fetcher, m.url, heroes)
            except dltv.ParseError as e:
                log.warning("series %s did not parse: %s", m.url, e)
                continue
            except PageNotFound as e:  # DLTV deleted it but still lists it: try the next one
                log.warning("series %s skipped: %s", m.url, e)
                continue
            full = [g for g in series.games if len(g.players) == 10]
            log.info("series %s: %s, %d games, %d with 10 players",
                     series.series_id, series.status, len(series.games), len(full))
            if series.finished and full:
                good = series
                _save(out, "series", html, series)
                break
        if good is None:
            problems.append("series: none of the newest finished series had a game with 10 players "
                            f"(tried {', '.join(tried)})")
    return problems


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m dota.live_check", description=__doc__.split("\n\n")[0])
    p.add_argument("--out", default=None, help="folder for the fetched pages and parsed JSON")
    p.add_argument("--series-tries", type=int, default=SERIES_TRIES,
                   help=f"finished series to try for one with full player data (default {SERIES_TRIES})")
    add_browser_args(p)
    p.set_defaults(timeout=90.0)
    return p


def main(argv: list[str] | None = None, fetcher=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    out = Path(args.out) if args.out else None
    if fetcher is None:
        fetcher = make_dltv_fetcher(options_from_args(args))
    try:
        with fetcher:
            problems = run(fetcher, out, args.series_tries)
    except BlockedError as e:
        log.error("blocked by DLTV's bot check on every backend: %s", e)
        return 2
    for p in problems:
        print(f"::error::{p}" if _in_actions() else f"PROBLEM: {p}")
    if not problems:
        print("DLTV live check passed")
    return 1 if problems else 0


def _in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true"


if __name__ == "__main__":
    sys.exit(main())
