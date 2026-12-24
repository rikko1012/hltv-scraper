"""An MCP server for the prop grader: HLTV pages read with Scrapling's browser on the machine
the server runs on, returned as small structured answers, plus one tool that fills the
headshot counts the scans are missing.

    pip install ".[mcp]" "scrapling[fetchers]" && scrapling install
    hltv-mcp                      # stdio, for Claude Code / Claude Desktop on the same machine

Tools:

* ``headshot_status``        what is missing: maps without a headshot count, newest first (database)
* ``fill_missing_headshots`` read those maps' map-stats pages here and store them (database)
* ``read_map_headshots``     one map-stats page -> kills and headshots per player (no database)
* ``read_match``             one match page -> maps, scores, kills per map, demo link (no database)
* ``upcoming_matches``       hltv.org/matches (no database)

The pages are loaded the way the scans load them (the ``scrapling`` backend of
``hltv_scraper.browser``; ``HLTV_MCP_BROWSER`` picks another, ``HLTV_MCP_HEADFUL=1`` shows the
window) and nothing is added to get past a check: where HLTV refuses a page - as it does the
map-stats pages for the cloud machines the scans run on since 2026-12-21 - the tool says so and
stops after two refusals in a row. It is meant for a machine HLTV serves, such as the owner's
own computer. Stored headshots pass the scans' guard (the same ten players with the same kills
as the match page). The database tools need ``HLTV_DB_DSN`` in the server's environment.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import asdict

from . import pipeline
from .browser import BlockedError, BrowserOptions, NotFoundError, make_fetcher
from .parsers import parse_mapstats_detail, parse_match, parse_upcoming

log = logging.getLogger(__name__)

REFUSALS_IN_A_ROW = 2   # then a tool stops asking: the page is refused here too
MISSING_SQL = """
    SELECT mm.matchid, mm.number, mm.mapstatsid, mm.url, mm.mapid, mp.name AS map, mo.date,
           (SELECT string_agg(t.name, ' vs ' ORDER BY t.name) FROM
               (SELECT DISTINCT teamid FROM matches x WHERE x.matchid = mm.matchid) x JOIN teams t USING (teamid)) AS teams
    FROM match_maps mm
    JOIN match_overview mo USING (matchid)
    JOIN maps mp USING (mapid)
    WHERE mm.mapstatsid IS NOT NULL AND mm.url IS NOT NULL
      AND mo.date >= current_date - %(days)s::int
      AND NOT EXISTS (SELECT 1 FROM map_headshots h WHERE h.mapstatsid = mm.mapstatsid)
    ORDER BY mo.date DESC, mm.matchid DESC, mm.number
"""


def _absolute(url: str) -> str:
    return url if url.startswith("http") else pipeline.HLTV + url


def _hltv(url: str) -> str:
    url = _absolute(url.strip())
    if not url.startswith("https://www.hltv.org/"):
        raise ValueError("an hltv.org address is expected, e.g. https://www.hltv.org/matches/<id>/<name>")
    return url


class Service:
    """The tools' work, without the MCP wiring (tests drive this with fixture pages)."""

    def __init__(self, fetcher_factory: Callable[[], object], db_factory: Callable[[], object] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self.fetcher_factory, self.db_factory, self.clock = fetcher_factory, db_factory, clock

    # -- pages, no database -----------------------------------------------------------------

    def _get(self, url: str, wait_for: str) -> str:
        with self.fetcher_factory() as fetcher:
            return fetcher.get(url, wait_for=wait_for)

    def read_map_headshots(self, url: str) -> dict:
        url = _hltv(url)
        try:
            detail = parse_mapstats_detail(self._get(url, ".stats-table"))
        except BlockedError as e:
            return {"url": url, "refused": True, "reason": str(e)[:300]}
        rows = [{"player_id": p.player_id, "team": p.team, "kills": p.k, "headshots": p.hs,
                 "assists": p.a, "deaths": p.d, "adr": p.adr, "rating": p.rating}
                for p in detail.players if p.side == "total"]
        return {"url": url, "rounds": len(detail.rounds),
                "players": sorted(rows, key=lambda r: (r["team"], -r["kills"], r["player_id"]))}

    def read_match(self, url: str) -> dict:
        from .demos import demo_link

        url = _hltv(url)
        try:
            html = self._get(url, ".teamsBox")
        except BlockedError as e:
            return {"url": url, "refused": True, "reason": str(e)[:300]}
        m = parse_match(html, pipeline.parse_match_id(url))
        names = {m.team1.team_id: m.team1.name, m.team2.team_id: m.team2.name}
        maps = []
        for played in m.maps:
            score = {names.get(s.team_id, s.team_id): s.score for s in m.scores if s.map == played.map and s.side == "total"}
            kills = {m.players.get(s.player_id, str(s.player_id)): s.k for s in m.player_stats
                     if s.map == played.map and s.side == "total"}
            maps.append({"map": played.map, "score": score, "kills": kills,
                         "map_stats_url": _absolute(played.mapstats_url) if played.mapstats_url else None})
        series = {names.get(s.team_id, s.team_id): s.score for s in m.scores if s.map == "All" and s.side == "total"}
        return {"url": url, "match_id": m.match_id, "date": str(m.date), "event": m.event, "lan": m.lan,
                "teams": [m.team1.name, m.team2.name], "series": series, "maps": maps, "demo": demo_link(html)}

    def upcoming_matches(self, limit: int = 50) -> dict:
        try:
            matches = parse_upcoming(self._get(pipeline.MATCHES_URL, 'a[href*="/matches/"]'))
        except BlockedError as e:
            return {"refused": True, "reason": str(e)[:300]}
        rows = [{**asdict(m), "time": m.time.isoformat() if m.time else None} for m in matches]
        return {"matches": rows[:max(1, limit)], "listed": len(rows)}

    # -- database -----------------------------------------------------------------------------

    def _db(self):
        if self.db_factory is None:
            raise RuntimeError("this tool needs the database: set HLTV_DB_DSN in the server's environment")
        return self.db_factory()

    def _missing(self, db, days: int) -> list[dict]:
        rows = db.frame(MISSING_SQL, {"days": days}).to_dict("records")
        db.con.commit()
        return rows

    def headshot_status(self, days: int = 21, limit: int = 25) -> dict:
        with self._db() as db:
            missing = self._missing(db, days)
            coverage = db.mapstats_coverage()
            paused = pipeline.Refusals(db, "overview")
        return {
            "maps_without_headshots": len(missing), "days": days,
            "newest": [{"match_id": r["matchid"], "date": str(r["date"]), "teams": r["teams"], "map": r["map"],
                        "map_number": r["number"], "url": _absolute(r["url"])} for r in missing[:max(0, limit)]],
            "all_time": {k: int(v) for k, v in coverage.items()},
            "scans": ({"refused_in_a_row": paused.count, "since": paused.since,
                       "left_alone_until": paused.until.isoformat() if paused.until else None}
                      if paused.count else {"refused_in_a_row": 0}),
        }

    def fill_missing_headshots(self, limit: int = 20, days: int = 21, minutes: float = 10) -> dict:
        """Read the newest maps without a headshot count on this machine and store those whose
        kills agree with the match page. Stops at ``limit`` pages, ``minutes``, or two refusals
        in a row. The scans' own pause is left as it is: it describes their machines."""
        stored, failed, refused, streak, notes = 0, 0, 0, 0, []
        deadline = self.clock() + minutes * 60
        with self._db() as db:
            todo = self._missing(db, days)[:max(1, limit)]
            if todo:
                with self.fetcher_factory() as fetcher:
                    for r in todo:
                        if self.clock() > deadline:
                            notes.append("time budget used")
                            break
                        label = f"{r['teams']} {r['map']} ({r['date']})"
                        try:
                            page = fetcher.get(_absolute(r["url"]), wait_for=".stats-table")
                        except NotFoundError as e:
                            failed, streak = failed + 1, 0
                            notes.append(f"{label}: not on HLTV ({str(e)[:80]})")
                            continue
                        except BlockedError as e:
                            refused, streak = refused + 1, streak + 1
                            notes.append(f"{label}: refused ({str(e)[:120]})")
                            if streak >= REFUSALS_IN_A_ROW:
                                notes.append("HLTV refuses map-stats pages on this machine too - stopped asking")
                                break
                            continue
                        except Exception as e:     # the page did not load for another reason
                            failed, streak = failed + 1, 0
                            notes.append(f"{label}: not read ({type(e).__name__}: {str(e)[:120]})")
                            continue
                        streak = 0
                        try:
                            stored += pipeline.self_check_and_save(db, "overview", int(r["matchid"]), int(r["mapstatsid"]),
                                                                   int(r["mapid"]), page)
                        except Exception as e:
                            failed += 1
                            db.con.rollback()
                            notes.append(f"{label}: not stored ({type(e).__name__}: {str(e)[:120]})")
            left = len(self._missing(db, days))
        return {"asked_for": len(todo), "stored": stored, "refused": refused, "not_stored": failed,
                "maps_still_without_headshots": left, "notes": notes[:40]}


# -- wiring -------------------------------------------------------------------------------------

def service_from_env() -> Service:
    options = BrowserOptions.load(backend=os.environ.get("HLTV_MCP_BROWSER", "scrapling"),
                                  headless=os.environ.get("HLTV_MCP_HEADFUL", "") not in ("1", "true", "yes"))
    db_factory = None
    if os.environ.get("HLTV_DB_DSN"):
        from .db import Database, load_db_config

        def db_factory():
            db = Database(load_db_config())
            db.init_schema()
            return db
    return Service(lambda: make_fetcher(options), db_factory)


def build_server(service: Service):
    """The FastMCP server with the tools above (needs the ``mcp`` package)."""
    try:    # mcp 2.x renamed FastMCP to MCPServer; the tool decorator and run() are the same
        from mcp.server.mcpserver import MCPServer as FastMCP
    except ImportError:
        from mcp.server.fastmcp import FastMCP

    server = FastMCP("hltv-prop-grader", instructions=(
        "HLTV data for the CS2 prop grader, read with a browser on this machine. Start with "
        "headshot_status; fill_missing_headshots stores what the scans could not read. A result with "
        "\"refused\": true means HLTV did not serve the page here: report it, do not retry in a loop."))

    @server.tool()
    def headshot_status(days: int = 21, limit: int = 25) -> dict:
        """Maps of the last `days` days that have no headshot count yet (newest first, up to `limit` listed),
        the all-time coverage, and whether the scheduled scans are being refused."""
        return service.headshot_status(days, limit)

    @server.tool()
    def fill_missing_headshots(limit: int = 20, days: int = 21, minutes: float = 10) -> dict:
        """Read the map-stats pages of up to `limit` maps without a headshot count (newest first) on this
        machine and store each one whose kills match the match page for all ten players. Stops after
        `minutes` or two refusals in a row."""
        return service.fill_missing_headshots(limit, days, minutes)

    @server.tool()
    def read_map_headshots(url: str) -> dict:
        """Kills and headshot kills per player from one HLTV map-stats page
        (https://www.hltv.org/stats/matches/mapstatsid/<id>/<name>). Nothing is stored."""
        return service.read_map_headshots(url)

    @server.tool()
    def read_match(url: str) -> dict:
        """One HLTV match page: teams, series score, each map's score and kills per player, the map-stats
        addresses and the demo link. Nothing is stored."""
        return service.read_match(url)

    @server.tool()
    def upcoming_matches(limit: int = 50) -> dict:
        """Live and upcoming matches from hltv.org/matches (time in UTC, teams, event, format, address)."""
        return service.upcoming_matches(limit)

    return server


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")   # stderr: stdout is the protocol
    build_server(service_from_env()).run()


if __name__ == "__main__":
    main()
