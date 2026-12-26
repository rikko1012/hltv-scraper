"""Command line interface: ``hltv-scraper <command>`` (or ``python -m hltv_scraper``)."""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import asdict
from datetime import date
from functools import partial
from pathlib import Path

import pandas as pd

from . import pipeline
from .browser import BlockedError, BrowserOptions, make_fetcher

log = logging.getLogger("hltv_scraper")


def _browser_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("browser")
    g.add_argument("--browser", default="auto", choices=["auto", "flaresolverr", "scrapling", "camoufox", "uc", "firefox"],
                   help="browser backend used to get past Cloudflare (default: auto - the first one that works, "
                        "switching when one gets blocked)")
    g.add_argument("--headful", action="store_true", help="show the browser window")
    g.add_argument("--proxies", metavar="FILE", help="proxy list, one host:port[:user:pass] per line")
    g.add_argument("--user-agents", metavar="FILE", help="JSON list of user agents to rotate")
    g.add_argument("--cookies", metavar="FILE", help="JSON list of cookies (e.g. an HLTV autologin cookie)")
    g.add_argument("--delay", type=float, nargs=2, default=(1.0, 2.5), metavar=("MIN", "MAX"),
                   help="random pause between page loads, seconds (default: 1.0 2.5)")
    g.add_argument("--timeout", type=float, default=45.0, help="page load timeout, seconds")
    g.add_argument("--flaresolverr-url", default=None,
                   help="FlareSolverr endpoint (default: $FLARESOLVERR_URL or http://localhost:8191/v1)")


def _db_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", "-c", metavar="INI",
                   help="database.ini with a [postgresql] section (default: DB_* / HLTV_DB_DSN env vars)")


def _fetcher_factory(args):
    options = BrowserOptions.load(
        backend=args.browser,
        headless=not args.headful,
        proxy_file=args.proxies,
        user_agents_file=args.user_agents,
        cookies_file=args.cookies,
        delay=tuple(args.delay),
        timeout=args.timeout,
        **({"flaresolverr_url": args.flaresolverr_url} if args.flaresolverr_url else {}),
    )
    return partial(make_fetcher, options)


def _failsafe_args(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("failsafe (Cito API, used only when HLTV is unreachable; needs CITO_API_KEY)")
    g.add_argument("--no-failsafe", action="store_true", help="never use the backup API")
    g.add_argument("--failsafe-every", type=float, default=240,
                   help="minutes between backup refreshes of rankings/schedule/results (default 240)")
    g.add_argument("--failsafe-matches", type=int, default=5, help="max matches fetched from the backup per run")
    g.add_argument("--failsafe-reserve", type=int, default=25, help="monthly requests never used (default 25)")


def _failsafe(args, db):
    from .sources.cito import CitoClient

    if getattr(args, "no_failsafe", False):
        return None
    client = CitoClient.from_env(reserve=args.failsafe_reserve)
    if client is None:
        return None
    log.info("failsafe API enabled (used only if HLTV cannot be scraped)")
    return pipeline.Failsafe(db, client, every_minutes=args.failsafe_every, max_matches=args.failsafe_matches)


def _db(args):
    from .db import Database

    return Database.from_config(args.config)


def _write(df: pd.DataFrame, output: str | None) -> None:
    if output:
        Path(output).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(output, index=False)
        log.info("wrote %d rows to %s", len(df), output)
    else:
        with pd.option_context("display.max_rows", 200, "display.width", 200):
            print(df.to_string(index=False))


# -- commands ----------------------------------------------------------------

def cmd_init_db(args) -> int:
    with _db(args) as db:
        db.init_schema()
    log.info("schema ready")
    return 0


def cmd_rankings(args) -> int:
    with _fetcher_factory(args)() as fetcher:
        teams = pipeline.scrape_rankings(fetcher)
    df = pd.DataFrame([asdict(t) for t in teams])
    output = args.output
    if output is None and args.dir:
        output = str(Path(args.dir) / f"{date.today():%Y-%m-%d}.csv")
    _write(df, output)
    if args.save:
        with _db(args) as db:
            db.save_rankings(teams)
    return 0


def cmd_results(args) -> int:
    team_names = None
    with _fetcher_factory(args)() as fetcher:
        if args.top:
            ranked = pipeline.scrape_rankings(fetcher)
            team_names = {t.name.lower() for t in ranked if t.rank <= args.top}
        results = pipeline.collect_results(fetcher, team_names, set(), args.max_pages, stop_when_caught_up=False)
    _write(pd.DataFrame([asdict(r) for r in results]), args.output)
    return 0


def cmd_upcoming(args) -> int:
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(args.tz) if args.tz else timezone.utc
    with _fetcher_factory(args)() as fetcher:
        matches = pipeline.scrape_upcoming(fetcher, save_html=args.save_html)
        top_names = None
        if args.top:
            top_names = {t.name.lower() for t in pipeline.scrape_rankings(fetcher) if t.rank <= args.top}

    now = datetime.now(tz)
    if args.date:
        day = now.date() + timedelta(days=1) if args.date == "tomorrow" else (
            now.date() if args.date == "today" else date.fromisoformat(args.date))
        matches = [m for m in matches if m.time and m.time.astimezone(tz).date() == day]
    if top_names is not None:
        matches = [m for m in matches if m.team1.lower() in top_names or m.team2.lower() in top_names]
    if args.min_stars:
        matches = [m for m in matches if m.stars >= args.min_stars]

    rows = [{
        "time": "LIVE" if m.live else m.time.astimezone(tz).strftime("%Y-%m-%d %H:%M") if m.time else "",
        "match": m.title or f"{m.team1} vs {m.team2}",
        "format": m.format,
        "stars": m.stars,
        "event": m.event,
        "match_id": m.match_id,
        "url": m.url,
    } for m in matches]
    df = pd.DataFrame(rows, columns=["time", "match", "format", "stars", "event", "match_id", "url"])
    if not args.output:
        df = df.drop(columns=["url"])
    log.info("%d matches (times in %s)", len(df), tz)
    _write(df, args.output)
    return 0


def cmd_fetch(args) -> int:
    """Save raw pages (for building parsers / test fixtures from what HLTV really serves)."""
    from pathlib import Path

    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    failed = 0
    with _fetcher_factory(args)() as fetcher:
        for i, url in enumerate(args.urls, 1):
            try:
                html = fetcher.get(url)
            except Exception as e:
                log.error("%s: %s", url, e)
                failed += 1
                continue
            path = out / f"page{i}.html"
            path.write_text(html, encoding="utf-8")
            log.info("saved %s (%d bytes) -> %s", url, len(html), path)
    return 1 if failed else 0


def cmd_demo_headshots(args) -> int:
    """Headshots per player and map counted from a match's demo, next to the match page's kills
    (no database): shows whether a match's demo can stand in for its map-stats pages."""
    from . import demos
    from .parsers import parse_match

    status = 0
    options = _fetcher_factory(args).args[0]
    if options:
        for url in args.urls:
            try:
                html, maps = demos.fetch_demo_maps(options, url)
            except Exception as e:
                log.error("%s: %s: %s", url, type(e).__name__, e)
                status = 1
                continue
            match = parse_match(html, pipeline.parse_match_id(url))
            print(f"# {url}")
            for demo in maps:
                kills = {s.player_id: s.k for s in match.player_stats
                         if s.map == demo.map and s.side == "total" and s.k is not None}
                found = demos.assign(demo, kills, match.players)
                print(f"## {demo.file}: {demo.map} - {'kills agree for all ' + str(len(kills)) + ' players' if found else 'NOT matched'}")
                print("demo:", sorted(((p.name, p.kills, p.headshots) for p in demo.players.values()), key=lambda r: -r[1]))
                print("hltv:", sorted(((match.players.get(pid, pid), k) for pid, k in kills.items()), key=lambda r: -r[1]))
                if found:
                    print("headshots:", {match.players.get(pid, pid): hs for pid, (_, hs) in found.items()})
                else:
                    status = 1
    return status


def cmd_mapstats(args) -> int:
    """Map-stats pages for stored matches (every scan does some; this catches up a backlog)."""
    kinds = ["overview", "economy"] if args.kind == "all" else [args.kind]
    with _db(args) as db:
        db.init_schema()
        stored = failed = 0
        budget = args.minutes * 60
        for kind in kinds:
            import time

            t0 = time.monotonic()
            s, f = pipeline.scrape_mapstats(
                db, _fetcher_factory(args), kind, limit=args.limit, max_seconds=budget,
                oldest_first=args.oldest_first, shard=_shard(args.shard), give_up_after=args.give_up_after,
                workers=args.workers)
            stored, failed = stored + s, failed + f
            budget = max(0.0, budget - (time.monotonic() - t0))
        pipeline.log_coverage(db)
    return 1 if failed and not stored else 0


def cmd_roles(args) -> int:
    """IGL / AWPer roles from Liquipedia for recently seen players (normally done by every scan, daily)."""
    with _db(args) as db:
        db.init_schema()
        pipeline.refresh_roles(db, days=args.days, force=True)
        _write(db.frame("SELECT nickname, hltv_team, roles, is_igl, is_awper, team_match, status "
                        "FROM player_roles ORDER BY hltv_team, nickname"), args.output)
    return 0


def cmd_weapons(args) -> int:
    """AWP (and other weapon) kills from HLTV weapon pages (normally done by every scan, capped)."""
    with _db(args) as db:
        db.init_schema()
        stored, failed = pipeline.scrape_weapons(db, _fetcher_factory(args), limit=args.limit, days=args.days,
                                                 max_seconds=args.minutes * 60)
        _write(db.frame("SELECT * FROM player_awp ORDER BY awp_share DESC NULLS LAST"), args.output)
    return 1 if failed and not stored else 0


def cmd_map_chances(args) -> int:
    """HLTV's veto simulation ("Map chances") for upcoming matches: printed for the given match
    URLs, or, without URLs, read for every upcoming match into the database (normally done by
    every scan, capped)."""
    if args.urls:
        from .parsers import parse_map_chances

        status = 0
        with _fetcher_factory(args)() as fetcher:
            for url in args.urls:
                found = parse_map_chances(fetcher.get(url, wait_for=".teamsBox"), pipeline.parse_match_id(url))
                if found is None:
                    print(f"# {url}: no veto simulation on the page (finished, live or a team not known yet)")
                    status = 1
                    continue
                print(f"# {url}")
                _write(pd.DataFrame(found.chances, columns=["map", "chance"]), None)
                for v in found.vetoes:
                    print(f"## simulated veto {v.rank}: {', '.join(v.maps)} ({v.chance}% of simulations)")
                    _write(pd.DataFrame([asdict(s) for s in v.steps]), None)
        return status
    with _db(args) as db:
        db.init_schema()
        stored, _, failed = pipeline.scrape_map_chances(db, _fetcher_factory(args), hours_ahead=args.hours,
                                                        max_seconds=args.minutes * 60)
        _write(db.frame("SELECT u.time, u.team1, u.team2, c.map, c.chance FROM map_chances c "
                        "JOIN upcoming_matches u USING (matchid) ORDER BY u.time, u.matchid, c.position"),
               args.output)
    return 1 if failed and not stored else 0


def cmd_match(args) -> int:
    from .models import Result

    results = []
    for url in args.urls:
        match_id = pipeline.parse_match_id(url)
        results.append(Result(match_id, "", 0, "", 0, "", url))
    matches = []
    with _db(args) if args.save else _nullcontext() as db:
        report = pipeline.scrape_matches(
            results, _fetcher_factory(args),
            (db.save_match if db else lambda m, *_: matches.append(m)), workers=args.workers,
            retries=args.retries,
        )
    for m in matches:
        print(f"# {m.match_id} {m.date} {m.event}: {m.team1.name} vs {m.team2.name}")
        _write(pd.DataFrame([asdict(s) for s in m.scores]), None)
        _write(pd.DataFrame([asdict(s) for s in m.player_stats]), None)
    return 1 if report.failed else 0


def cmd_update(args) -> int:
    with _db(args) as db:
        db.init_schema()
        report = pipeline.update(
            db, _fetcher_factory(args), top=args.top or None, max_pages=args.max_pages,
            workers=args.workers, stop_when_caught_up=not args.no_stop,
            start=args.start_date, end=args.end_date, retries=args.retries,
            max_attempts=args.max_attempts, limit=args.limit, failsafe=_failsafe(args, db),
            scrape=not args.no_scrape,
        )
        _write(db.queue_summary(), None)
    for match_id, error in report.failed.items():
        log.error("match %s failed: %s", match_id, error)
    return 1 if report.failed and not report.scraped else 0


def cmd_watch(args) -> int:
    import signal
    import threading

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):  # docker stop / Ctrl+C: finish the current cycle
        signal.signal(sig, lambda *_: (log.info("stopping after this cycle"), stop.set()))
    with _db(args) as db:
        db.init_schema()
        ran, failed = pipeline.watch(
            db, _fetcher_factory(args), interval=args.interval * 60, cycles=1 if args.once else None,
            duration=args.duration * 60 if args.duration else None, top=args.top or None,
            workers=args.workers, rankings_every=args.rankings_every * 3600,
            wait_minutes=args.stats_wait, stop=stop, failsafe=_failsafe(args, db),
        )
        if args.check:
            return _report_health(db, args) or int(failed == ran)
    return 1 if ran and failed == ran else 0


def _report_health(db, args) -> int:
    from .validate import ERROR, health_check

    report = health_check(db)
    problems = [r for r in report if not r["ok"]]
    for r in report:
        (log.info if r["ok"] else log.warning if r["severity"] != ERROR else log.error)(
            "%-5s %-28s %6d  %s", "ok" if r["ok"] else r["severity"], r["check"], r["count"], r["description"])
    if getattr(args, "markdown", None):
        lines = ["| | Check | Count | What it means |", "|---|---|---|---|"]
        lines += [f"| {'❌' if r['severity'] == ERROR else '⚠️'} | `{r['check']}` | {r['count']} | {r['description']} |"
                  for r in problems]
        recent = db.frame(
            "SELECT matchid, severity, code, message FROM data_issues "
            "ORDER BY severity = 'error' DESC, found_at DESC, matchid DESC LIMIT 15")   # errors first, never crowded out
        if not recent.empty:
            lines += ["", "Latest data issues:", "", recent.to_markdown(index=False)]
        outliers = db.frame(
            "SELECT matchid, mapid, sideid, playerid, rating FROM player_stats WHERE rating < 0 OR rating > 20 LIMIT 10")   # same bound as the rating_outliers check
        if not outliers.empty:
            lines += ["", "Player rows with an impossible rating:", "", outliers.to_markdown(index=False)]
        failed = db.frame("SELECT matchid, attempts, last_error FROM scrape_queue WHERE status = 'failed' "
                          "ORDER BY updated_at DESC LIMIT 10")
        if not failed.empty:
            lines += ["", "Latest scrape failures:", "", failed.to_markdown(index=False)]
        Path(args.markdown).write_text("\n".join(lines) + "\n" if problems else "")
    fail_on = {"error": {ERROR}, "warn": {ERROR, "warn"}, "never": set()}[getattr(args, "fail_on", "error")]
    return 1 if any(r["severity"] in fail_on for r in problems) else 0


def cmd_check(args) -> int:
    with _db(args) as db:
        db.init_schema()
        return _report_health(db, args)


def cmd_schema(args) -> int:
    with _db(args) as db:
        done = db.init_schema(force=True)
        for change in done:
            log.info("%s", change)
        log.info("schema up to date (%d repairs)", len(done))
    return 0


def cmd_cito(args) -> int:
    from .sources.cito import CitoClient

    client = CitoClient.from_env(reserve=0)
    if client is None:
        log.error("set CITO_API_KEY (free key: https://cs2-api.org)")
        return 2
    if args.what == "quota":
        client.get("/cs2/rankings/vrs", limit=1)
        print(f"{client.monthly_remaining} requests left this month")
        return 0
    if args.what == "match":
        match = client.match(pipeline.parse_match_id(args.arg) if "/" in (args.arg or "") else int(args.arg))
        print(f"# {match.match_id} {match.date} {match.event}: {match.team1.name} vs {match.team2.name}")
        _write(pd.DataFrame([asdict(s) for s in match.scores]), None)
        _write(pd.DataFrame([asdict(s) for s in match.player_stats]), args.output)
    else:
        rows = {"upcoming": client.upcoming, "results": client.results, "rankings": client.rankings}[args.what]()
        _write(pd.DataFrame([asdict(r) for r in rows]), args.output)
    log.info("%s requests left this month", client.monthly_remaining)
    return 0


def _shard(text: str | None):
    if not text:
        return None
    index, count = (int(x) for x in text.split("/"))
    if not 0 <= index < count:
        raise SystemExit(f"--shard {text}: expected i/n with 0 <= i < n")
    return index, count


def cmd_scrape(args) -> int:
    with _db(args) as db:
        report = pipeline.scrape_queue(
            db, _fetcher_factory(args), workers=args.workers, retries=args.retries,
            max_attempts=args.max_attempts, limit=args.limit, shard=_shard(args.shard),
            failsafe=_failsafe(args, db),
        )
    log.info("done: %d scraped, %d waiting for stats, %d failed",
             len(report.scraped), len(report.waiting), len(report.failed))
    return 1 if report.failed and not report.scraped else 0


def cmd_reparse(args) -> int:
    with _db(args) as db:
        db.init_schema()
        report = pipeline.reparse(db, args.match_ids or None)
        for kind in ("overview", "economy"):
            pipeline.reparse_mapstats(db, kind)
    return 1 if report.failed else 0


def cmd_queue(args) -> int:
    with _db(args) as db:
        db.init_schema()
        if args.reset_failed:
            log.info("reset %d failed matches to pending", db.reset_failed())
        if args.requeue_missing:
            log.info("queued %d stored matches whose page is not archived", db.requeue_missing_pages())
        _write(db.queue_summary(), None)
        if args.show_failed:
            _write(db.frame(
                "SELECT matchid, attempts, last_error, url FROM scrape_queue WHERE status = 'failed' "
                "ORDER BY matchid DESC LIMIT 50"), None)
    return 0


def cmd_fantasy_parse(args) -> int:
    from .parsers import parse_fantasy

    picks = parse_fantasy(Path(args.input).read_text(encoding="utf-8"), args.title, args.fantasy_id)
    output = args.output or str(Path(args.input).with_suffix(".csv"))
    _write(pd.DataFrame([asdict(p) for p in picks]), output)
    return 0


def cmd_fantasy_import(args) -> int:
    from .models import FantasyPick
    from .parsers import parse_fantasy

    if args.input.endswith((".html", ".htm")):
        picks = parse_fantasy(Path(args.input).read_text(encoding="utf-8"), args.title, args.fantasy_id)
    else:
        picks = [FantasyPick(**row) for row in pd.read_csv(args.input).to_dict("records")]
    with _db(args) as db:
        skipped = db.save_fantasy(picks)
    for p in skipped:
        log.warning("skipped %s (%s): team not in database - run `update` or `rankings --save` first",
                    p.player_name, p.team)
    log.info("imported %d picks", len(picks) - len(skipped))
    return 0


def cmd_spreadsheet(args) -> int:
    from .analysis import fantasy_sheets, write_workbook

    with _db(args) as db:
        sheets = fantasy_sheets(db, args.fantasy_id, months=args.months)
    path = write_workbook(sheets, args.output or f"fantasy_{args.fantasy_id}.xlsx")
    log.info("wrote %s", path)
    return 0


def cmd_performance(args) -> int:
    from .analysis import player_performance

    team_ids = None
    with _db(args) as db:
        if args.top:
            team_ids = db.latest_ranking(args.top)["teamid"].tolist()
        df = player_performance(db, months=args.months, min_maps=args.min_maps, team_ids=team_ids)
    _write(df, args.output)
    return 0


def cmd_export(args) -> int:
    from .db import TABLES

    out = Path(args.dir)
    out.mkdir(parents=True, exist_ok=True)
    with _db(args) as db:
        for table in TABLES:
            df = db.table(table)
            df.to_csv(out / f"{table}.csv", index=False)
            log.info("%s: %d rows", table, len(df))
    return 0


SPORTS = ["CS2"]
BOOKS = ["prizepicks", "underdog"]


def _read_book(book: str, args, info: dict) -> list:
    from .props import prizepicks, underdog

    if book == "underdog":
        info["source"] = "api.underdogfantasy.com"
        return underdog.scrape(SPORTS)
    return prizepicks.scrape(SPORTS, file=args.pp_file, relay=args.pp_relay, info=info)


def _write_status(path: Path, books: dict, now: str) -> None:
    """status.json: per book, whether the last read worked, lines, source and the last good read."""
    import json

    try:
        old = json.loads(path.read_text()).get("books", {})
    except (OSError, ValueError, AttributeError):
        old = {}
    for book, state in books.items():
        state["last_ok"] = now if state["ok"] else (old.get(book) or {}).get("last_ok", "")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"checked_at": now, "books": {**old, **books}}, indent=1) + "\n")


NONE_READ = 4  # exit status when no book could be read (1 stays Python's own for a crash)


def _props_once(args, tz) -> int:
    """One read of every book. Exit status: 0 all read, 3 some read (others failed), 4 none."""
    from datetime import datetime, timezone

    from .props.board import frame, select

    books = BOOKS if args.book == "all" else [args.book]
    props, failed, state = [], [], {}
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for book in books:
        info: dict = {}
        try:
            rows = _read_book(book, args, info)
        except Exception as e:  # one book's outage or format change never stops the other
            log.error("%s: %s", book, e, exc_info=not isinstance(e, (OSError, RuntimeError, ValueError)))
            failed.append(book)
            state[book] = {"ok": False, "error": str(e)[:500], "checked_at": now}
            continue
        log.info("%s: %d lines (%s)", book, len(rows), info.get("source", ""))
        state[book] = {"ok": True, "lines": len(rows), "source": info.get("source", ""), "error": "",
                       "checked_at": now}
        props += rows

    none_read = len(failed) == len(books)
    out = Path(args.history) if args.history else None
    if none_read and not out:
        return NONE_READ
    markets = None if "all" in args.market else args.market
    props = select(props, SPORTS, standard_only=args.standard_only, markets=markets,
                   maps=None if "all" in args.maps else args.maps)
    log.info("%d lines after filters", len(props))
    df = frame(props, tz)
    if out:
        from .props.board import append_history, carry_over, scout

        if not none_read:
            added = append_history(df, out / "history.csv", now[:16])
            log.info("history: %d new or moved lines", added)
        # an unreadable book keeps its last board, without the matches that have started since
        df = carry_over(df, out / "latest.csv", failed, tz)
        if not none_read or (out / "latest.csv").exists():
            _write(df, str(out / "latest.csv"))
            history = (pd.read_csv(out / "history.csv", dtype={"line_id": str})
                       if (out / "history.csv").exists() else None)
            _write(scout(df, history), str(out / "scout.csv"))
        _write_status(out / "status.json", state, now)
    else:
        _write(df, args.output)
    return NONE_READ if none_read else 3 if failed else 0


def cmd_props(args) -> int:
    from datetime import timezone
    from zoneinfo import ZoneInfo

    tz = ZoneInfo(args.tz) if args.tz else timezone.utc
    if not args.watch:
        return _props_once(args, tz)
    import time

    interval, down = args.watch * 60, 0
    while True:  # runs until Ctrl+C: no error ends it
        try:
            code = _props_once(args, tz)
        except KeyboardInterrupt:
            return 0
        except Exception:
            log.exception("props: this read failed, trying again")
            code = 1
        # nothing readable: wait a little longer each time (2x, 4x, ...), at most 5 minutes
        down = min(down + 1, 10) if code in (1, NONE_READ) else 0
        try:
            time.sleep(min(interval * 2 ** down, max(interval, 300)))
        except KeyboardInterrupt:
            return 0


def cmd_props_db(args) -> int:
    """Give the props files (scout.csv, graded.csv, status.json in DIR) to CS2 Scout: the database."""
    import json
    import os
    from zoneinfo import ZoneInfo

    folder = Path(args.dir)
    tz = ZoneInfo(args.tz)

    def read(name):
        path = folder / name
        return pd.read_csv(path, dtype={"line_id": str}) if path.exists() and path.stat().st_size else None

    def local(col):  # start times in the files are local (--tz); the database keeps UTC
        t = pd.to_datetime(col, errors="coerce")
        return t.dt.tz_localize(tz, ambiguous="NaT", nonexistent="NaT").dt.tz_convert("UTC")

    def utc(col):
        return pd.to_datetime(col, errors="coerce").dt.tz_localize("UTC")

    lines = read("scout.csv")
    if lines is None:
        log.error("props-db: no scout.csv in %s - nothing saved", folder)
        return 1
    lines["start_time"] = local(lines["start_time"])
    for c in ("moved_at", "first_seen"):
        if c in lines:
            lines[c] = utc(lines[c])
    grades = None if args.no_grades else read("graded.csv")  # None: the stored grades stay as they are
    if grades is not None:
        grades["start_time"] = local(grades["start_time"])
    status_file = folder / "status.json"
    status = json.loads(status_file.read_text()).get("books") if status_file.exists() else None
    with _db(args) as db:
        db.init_schema()
        if args.unless_worker_active and db.props_writer_active("worker", args.unless_worker_active):
            log.info("props-db: the always-on worker saved props in the last %s minutes - leaving its copy",
                     args.unless_worker_active)
            return 0
        db.save_props(lines, grades, status, writer=args.writer, hs_revision=os.getenv("HS_REVISION"))
    log.info("props-db: %d lines (%s), %s grades saved for CS2 Scout", len(lines),
             ", ".join(f"{b} {n}" for b, n in lines["book"].value_counts().items()),
             "no" if grades is None else len(grades))
    return 0


def cmd_thunderpick(args) -> int:
    """One read of Thunderpick's CS2 partner odds, saved for CS2 Scout (table thunderpick_snapshots)."""
    import os
    import socket

    from . import thunderpick

    key = (os.environ.get("THUNDERPICK_API_KEY") or "").strip()
    if not key:
        log.warning("thunderpick: no THUNDERPICK_API_KEY - nothing read (add it as a repository secret)")
        return 0
    res = thunderpick.read(key, attempts=args.attempts, wait=args.wait)
    with _db(args) as db:
        db.init_schema()
        thunderpick.save(db.con, res, runner=os.environ.get("GITHUB_RUN_ID") or socket.gethostname())
    if res["outcome"] == "ok":
        log.info("thunderpick: %d CS2 events saved for CS2 Scout (%s ms)", res["events"], res["duration_ms"])
        return 0
    if res["outcome"] == "empty":
        log.warning("thunderpick: the feed listed no CS2 events (%d tries) - saved as 'empty', CS2 Scout keeps its "
                    "last odds", args.attempts)
    else:
        log.error("thunderpick: no odds this run - %s%s", res["outcome"], f" (HTTP {res['status']})" if res["status"] else "")
    return 3


def cmd_map_history(args) -> int:
    """Per-series map history (Maps 1-2 / 1-3 totals as played) of every player with a logged line on --maps."""
    from .props.history import players_of, series_history

    lines = pd.read_csv(args.lines, dtype={"line_id": str})
    players = players_of(lines, None if args.maps == "all" else args.maps)
    log.info("%d players with %s lines", len(players), args.maps)
    with _db(args) as db:
        db.init_schema()  # the player_series view CS2 Scout reads
        df = series_history(db, players, months=args.months)
        if len(df):  # the view must give the same rows as this export
            view = db.frame("SELECT matchid, player, kills_1_3, hs_1_3 FROM player_series WHERE matchid = ANY(%(m)s)",
                            {"m": [int(x) for x in df["matchid"].unique()]})
            view["key"] = view["player"].str.lower()
            mine = df.assign(key=df["hltv_player"].str.lower()).merge(view, on=["matchid", "key"], how="left",
                                                                      suffixes=("", "_view"))
            same = ((mine["kills_1_3"].astype(float) == mine["kills_1_3_view"].astype(float))
                    | (mine["kills_1_3"].isna() & mine["kills_1_3_view"].isna())).sum()
            log.info("player_series view: %d of %d series rows agree with this export", same, len(df))
    found = df.groupby(["player", "team"]).size() if len(df) else pd.Series(dtype=int)
    for p in players.itertuples(index=False):
        log.info("%-12s %-16s %3d series", p.player, p.team, int(found.get((p.player, p.team), 0)))
    _write(df, args.output)
    return 0


def cmd_grade(args) -> int:
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from .props.grade import grade, load_archived_headshots, load_stats, summary
    from .hs_fixtures import confirmed_walkovers

    history = pd.read_csv(args.history, dtype={"line_id": str})
    if history.empty:
        log.info("no lines to grade")
        return 0
    starts = pd.to_datetime(history["start_time"], errors="coerce").dropna()
    with _db(args) as db:
        db.init_schema()  # an older database may lack the map-order tables
        archive = load_archived_headshots(db)
        stats = load_stats(db, starts.min().date() - timedelta(days=1), starts.max().date() + timedelta(days=1))
        defaults = confirmed_walkovers(db)
    graded = grade(history, stats, tz=ZoneInfo(args.tz), verified_defaults=defaults,
                   archived_headshots=archive)
    log.info("%s", summary(graded))
    _write(graded, args.output)
    return 0


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="hltv-scraper", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="create tables and seed maps/sides")
    _db_args(p)
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("rankings", help="scrape the current Valve Regional Standings")
    p.add_argument("--output", "-o", help="CSV file to write (default: print)")
    p.add_argument("--dir", "-d", help="write <dir>/<YYYY-MM-DD>.csv instead")
    p.add_argument("--save", action="store_true", help="also store the snapshot in the database")
    _browser_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_rankings)

    p = sub.add_parser("results", help="list recent results")
    p.add_argument("--top", type=int, default=0, help="only matches where either team is in the top N (0 = all)")
    p.add_argument("--max-pages", type=int, default=1, help="result pages to read, 100 matches each")
    p.add_argument("--output", "-o")
    _browser_args(p)
    p.set_defaults(func=cmd_results)

    p = sub.add_parser("upcoming", help="live and upcoming matches from hltv.org/matches")
    p.add_argument("--date", help="only matches on this day: today, tomorrow or YYYY-MM-DD")
    p.add_argument("--tz", help="time zone for display and --date, e.g. Europe/Berlin (default: UTC)")
    p.add_argument("--top", type=int, default=0, help="only matches involving a top N ranked team")
    p.add_argument("--min-stars", type=int, default=0, help="only matches HLTV rates at least this many stars")
    p.add_argument("--save-html", metavar="FILE", help="also save the raw page (for debugging)")
    p.add_argument("--output", "-o")
    _browser_args(p)
    p.set_defaults(func=cmd_upcoming)

    p = sub.add_parser("fetch", help="save raw pages to a folder (parser fixtures)")
    p.add_argument("urls", nargs="+")
    p.add_argument("--dir", "-d", default="pages")
    _browser_args(p)
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("mapstats", help="read map-stats pages not stored yet (scoreboard detail, rounds, economy) -> database")
    p.add_argument("--kind", default="all", choices=["all", "overview", "economy"], help="which pages (default all)")
    p.add_argument("--limit", type=int, default=100_000, help="pages to read at most, per kind")
    p.add_argument("--minutes", type=float, default=60, help="stop after MINUTES in total (default 60)")
    p.add_argument("--oldest-first", action="store_true", help="oldest matches first (backlog catch-up)")
    p.add_argument("--shard", metavar="I/N", help="only this share (mapstatsid %% N == I), e.g. 0/4")
    p.add_argument("--give-up-after", type=int, default=10, help="stop after this many failures in a row")
    p.add_argument("--workers", "-n", type=int, default=1, help="pages downloaded side by side (default 1)")
    _browser_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_mapstats)
    sub._name_parser_map["headshots"] = p  # the old name

    p = sub.add_parser("roles", help="IGL / AWPer roles from Liquipedia -> database")
    p.add_argument("--days", type=int, default=90, help="players seen in the last DAYS (default 90)")
    p.add_argument("--output", "-o")
    _db_args(p)
    p.set_defaults(func=cmd_roles)

    p = sub.add_parser("weapons", help="AWP kills per player from HLTV weapon pages -> database")
    p.add_argument("--limit", type=int, default=200, help="players to read (default 200)")
    p.add_argument("--days", type=int, default=90, help="stats window in days (default 90)")
    p.add_argument("--minutes", type=float, default=30, help="stop after MINUTES (default 30)")
    p.add_argument("--output", "-o")
    _browser_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_weapons)

    p = sub.add_parser("map-chances", help="HLTV's simulated veto / Map chances for upcoming matches")
    p.add_argument("urls", nargs="*", metavar="URL", help="print these match pages (no database); none: all upcoming -> database")
    p.add_argument("--hours", type=float, default=48, help="matches starting within HOURS (default 48)")
    p.add_argument("--minutes", type=float, default=15, help="stop after MINUTES (default 15)")
    p.add_argument("--output", "-o")
    _browser_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_map_chances)

    p = sub.add_parser("demo-headshots", help="headshots per map counted from a match's demo, checked against the match page")
    p.add_argument("urls", nargs="+", metavar="URL")
    _browser_args(p)
    p.set_defaults(func=cmd_demo_headshots)

    p = sub.add_parser("match", help="scrape one or more match pages")
    p.add_argument("urls", nargs="+", metavar="URL")
    p.add_argument("--save", action="store_true", help="store in the database instead of printing")
    p.add_argument("--workers", "-n", type=int, default=1)
    p.add_argument("--retries", type=int, default=3, help="retries per page with a fresh browser")
    _browser_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_match)

    p = sub.add_parser("update", help="rankings + new results + match stats -> database (run on a schedule)")
    p.add_argument("--top", type=int, default=0,
                   help="only matches where either team is in the top N (default 0: every match HLTV lists)")
    p.add_argument("--max-pages", "-max", type=int, default=1,
                   help="result pages to read, 100 matches each (0 = until the results run out)")
    p.add_argument("--no-stop", action="store_true", help="read all pages even when caught up")
    p.add_argument("--start-date", type=date.fromisoformat, help="only results from this day (YYYY-MM-DD)")
    p.add_argument("--end-date", type=date.fromisoformat, help="only results up to this day (YYYY-MM-DD)")
    p.add_argument("--workers", "-n", type=int, default=2, help="parallel browsers")
    p.add_argument("--retries", type=int, default=3, help="retries per match page within a run")
    p.add_argument("--max-attempts", type=int, default=5, help="runs a failing match is retried in before giving up")
    p.add_argument("--limit", type=int, help="scrape at most this many queued matches this run")
    p.add_argument("--no-scrape", action="store_true", help="only list and queue matches; scrape later (`scrape`)")
    _browser_args(p)
    _failsafe_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("scrape", help="scrape what's in the queue (split across machines with --shard)")
    p.add_argument("--shard", metavar="I/N", help="only this share of the queue, e.g. 0/4 .. 3/4")
    p.add_argument("--workers", "-n", type=int, default=2, help="parallel browsers")
    p.add_argument("--retries", type=int, default=3)
    p.add_argument("--max-attempts", type=int, default=5)
    p.add_argument("--limit", type=int)
    _browser_args(p)
    _failsafe_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_scrape)

    p = sub.add_parser("watch", help="follow HLTV continuously: live/upcoming, finished matches, stats as soon as published")
    p.add_argument("--interval", type=float, default=5, help="minutes between scans (default 5)")
    p.add_argument("--once", action="store_true", help="run a single scan cycle and exit (for cron / CI)")
    p.add_argument("--duration", type=float, help="stop after this many minutes")
    p.add_argument("--top", type=int, default=0,
                   help="only matches where either team is in the top N (default 0: every match HLTV lists)")
    p.add_argument("--workers", "-n", type=int, default=1)
    p.add_argument("--rankings-every", type=float, default=6, help="hours between rankings refreshes")
    p.add_argument("--stats-wait", type=float, default=5,
                   help="minutes between re-checks of a finished match whose stats are not published yet")
    p.add_argument("--check", action="store_true", help="run the health check when done (exit 1 on errors)")
    p.add_argument("--markdown", help=argparse.SUPPRESS)
    p.add_argument("--fail-on", default="error", choices=["error", "warn", "never"], help=argparse.SUPPRESS)
    _browser_args(p)
    _failsafe_args(p)
    _db_args(p)
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("cito", help="query the failsafe API directly (uses your CITO_API_KEY quota)")
    p.add_argument("what", choices=["quota", "upcoming", "results", "rankings", "match"])
    p.add_argument("arg", nargs="?", help="match id or HLTV match URL (for `match`)")
    p.add_argument("--output", "-o")
    p.set_defaults(func=cmd_cito)

    p = sub.add_parser("check", help="scan the database for anything out of place")
    p.add_argument("--fail-on", default="error", choices=["error", "warn", "never"],
                   help="exit 1 when a check at this level fails (default: error)")
    p.add_argument("--markdown", metavar="FILE", help="write a Markdown report of the problems (empty when healthy)")
    _db_args(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("schema", help="create or update the tables now and repair seeded tables (every command "
                                      "does this by itself when the schema file changed)")
    _db_args(p)
    p.set_defaults(func=cmd_schema)

    p = sub.add_parser("reparse", help="re-extract all data from archived match pages (no network)")
    p.add_argument("match_ids", nargs="*", type=int, help="only these matches (default: all)")
    _db_args(p)
    p.set_defaults(func=cmd_reparse)

    p = sub.add_parser("queue", help="show the scrape queue")
    p.add_argument("--show-failed", action="store_true", help="list failed matches and their errors")
    p.add_argument("--reset-failed", action="store_true", help="give failed matches a fresh set of attempts")
    p.add_argument("--requeue-missing", action="store_true",
                   help="queue stored matches whose page is not archived (after a partial restore)")
    _db_args(p)
    p.set_defaults(func=cmd_queue)

    fantasy = sub.add_parser("fantasy", help="HLTV fantasy drafts").add_subparsers(dest="fantasy_cmd", required=True)
    for name, func, helptext in (
        ("parse", cmd_fantasy_parse, "saved fantasy draft page -> CSV"),
        ("import", cmd_fantasy_import, "saved fantasy page or CSV -> database"),
    ):
        p = fantasy.add_parser(name, help=helptext)
        p.add_argument("input", help="saved .html page" + (" or CSV from `fantasy parse`" if name == "import" else ""))
        p.add_argument("--title", "-t", help="fantasy name (default: read from page)")
        p.add_argument("--fantasy-id", type=int, help="fantasy id (default: read from page)")
        if name == "parse":
            p.add_argument("--output", "-o")
        else:
            _db_args(p)
        p.set_defaults(func=func)

    p = sub.add_parser("spreadsheet", help="build the fantasy draft spreadsheet (.xlsx or .ods)")
    p.add_argument("fantasy_id", type=int)
    p.add_argument("--output", "-o", help="default: fantasy_<id>.xlsx")
    p.add_argument("--months", type=int, default=3, help="look-back window")
    _db_args(p)
    p.set_defaults(func=cmd_spreadsheet)

    p = sub.add_parser("performance", help="rank players by a weighted performance score")
    p.add_argument("--top", type=int, default=0, help="only players of the current top N teams")
    p.add_argument("--months", type=int, default=3)
    p.add_argument("--min-maps", type=int, default=10)
    p.add_argument("--output", "-o")
    _db_args(p)
    p.set_defaults(func=cmd_performance)

    p = sub.add_parser("props-db", help="save the props files (scout.csv, graded.csv, status.json) to the database for CS2 Scout")
    p.add_argument("dir", help="folder written by `props --history`")
    p.add_argument("--tz", default="America/New_York", help="time zone of the files' start times (default America/New_York)")
    p.add_argument("--writer", default="github", help="who is saving: github (default) or worker")
    p.add_argument("--unless-worker-active", type=float, metavar="MINUTES",
                   help="do nothing when the always-on worker saved props within MINUTES")
    p.add_argument("--no-grades", action="store_true",
                   help="save the board and status only; the stored grades stay as they are (quick reads)")
    _db_args(p)
    p.set_defaults(func=cmd_props_db)

    p = sub.add_parser("thunderpick", help="one read of Thunderpick's CS2 partner odds -> database for CS2 Scout "
                                           "(key: $THUNDERPICK_API_KEY)")
    p.add_argument("--attempts", type=int, default=3, help="tries on a 429 / 5xx / network error (default 3)")
    p.add_argument("--wait", type=float, default=20.0, help="seconds before the second try, doubling (default 20)")
    _db_args(p)
    p.set_defaults(func=cmd_thunderpick)

    p = sub.add_parser("map-history", help="per-series map history (Maps 1-2 / 1-3 totals) of the players behind logged lines")
    p.add_argument("lines", help="history.csv or graded.csv from the props workflow")
    p.add_argument("--maps", default="1-3", help="the lines' maps: 1-3, 1-2, 1 ... or all (default 1-3)")
    p.add_argument("--months", type=int, default=12, help="how far back (default 12)")
    p.add_argument("--output", "-o")
    _db_args(p)
    p.set_defaults(func=cmd_map_history)

    p = sub.add_parser("grade", help="settle props from `props --history` against the scraped HLTV stats")
    p.add_argument("history", help="history.csv written by `props --history`")
    p.add_argument("--tz", default="America/New_York",
                   help="time zone of start_time in the history (default: America/New_York, as the workflow writes it)")
    p.add_argument("--output", "-o", help="CSV file to write (default: print)")
    _db_args(p)
    p.set_defaults(func=cmd_grade)

    p = sub.add_parser("props", help="CS2 pick'em lines from PrizePicks and Underdog (kills and headshots on Maps 1-2)")
    p.add_argument("--book", default="all", choices=["all", *BOOKS], help="default: all (both)")
    p.add_argument("--market", "-m", nargs="+", default=["kills", "headshots"], metavar="MARKET",
                   help="kills, headshots, ... or all (default: kills headshots)")
    p.add_argument("--maps", nargs="+", default=["1-2"], metavar="MAPS",
                   help="map scope: 1-2, 1, 2, 3, ... or all (default: 1-2)")
    p.add_argument("--standard-only", action="store_true",
                   help="drop PrizePicks goblins, demons and promos, and Underdog alternate-payout lines")
    p.add_argument("--tz", help="time zone for start times, e.g. America/New_York (default: UTC)")
    p.add_argument("--output", "-o", help="CSV file to write (default: print)")
    p.add_argument("--history", metavar="DIR",
                   help="write DIR/latest.csv, DIR/scout.csv (with line bumps) and DIR/status.json, "
                        "and append new or moved lines to DIR/history.csv")
    p.add_argument("--watch", type=float, metavar="MINUTES",
                   help="keep reading every MINUTES (e.g. 1) until stopped; errors never end it")
    g = p.add_argument_group("PrizePicks")
    g.add_argument("--pp-relay", metavar="URL", default=None,
                   help="relay tried when PrizePicks blocks the direct requests (default: $PRIZEPICKS_RELAY_URL; "
                        "$PRIZEPICKS_RELAY_SECRET is sent as X-Relay-Secret)")
    g.add_argument("--pp-file", metavar="JSON", help="read a projections JSON saved from a browser instead")
    p.set_defaults(func=cmd_props)

    p = sub.add_parser("export", help="dump every table to CSV")
    p.add_argument("--dir", "-d", default="data/export")
    _db_args(p)
    p.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    try:
        return args.func(args)
    except BlockedError as e:
        log.error("%s - try another --browser backend, a proxy, or --headful", e)
    except RuntimeError as e:
        if type(e).__module__ != "hltv_scraper.sources.cito":
            raise
        log.error("failsafe API: %s", e)
    except ImportError as e:
        log.error("%s - install the backend's package (see README, 'Browser backends')", e)
    except OSError as e:  # connection refused, DNS, missing files
        log.error("%s", e)
    except Exception as e:
        if type(e).__module__.startswith("psycopg2"):
            log.error("database error: %s", str(e).strip())
        else:
            raise
    return 2


if __name__ == "__main__":
    sys.exit(main())
