"""Early-game numbers for games stored before they existed (``dota-collector early-refill``).

``games.radiant_gold_lead_10`` / ``radiant_kills_10`` / ``dire_kills_10`` come from the charts on
the DLTV match page (dltv.early_game; COLLECTOR.md, "Early game at 10:00"). New pages store them
with the series. For games stored earlier this re-parses the archived page in ``raw_pages`` - no
network: a game whose page is no longer archived is only counted (``no_page``). The player
backfill's early refetch (dota/backfill.py, ``early_refetch``) fetches those pages again, for
finished series of the last year, and fills only these three columns.
"""

from __future__ import annotations

import gzip
import logging

from . import dltv

log = logging.getLogger(__name__)

_MISSING = """g.radiant_gold_lead_10 IS NULL AND g.radiant_kills_10 IS NULL AND g.dire_kills_10 IS NULL"""


def refill(store, limit: int | None = None, series_ids: list[int] | None = None) -> dict:
    """Fill the three columns from archived pages for games where all three are NULL, newest
    archived page first, at most ``limit`` pages. Returns counts: ``pages`` parsed, ``games``
    filled, ``no_data`` (page parsed, chart gives no 10-minute numbers), ``no_page`` (games
    without an archived page), ``errors`` (pages that failed to parse), ``skipped`` (games still
    NULL whose page was already parsed by an earlier run and not re-archived since).

    Every parsed page (or page that failed to parse) gets ``raw_pages.early_checked_at``; it is
    not picked again until it is re-archived (``fetched_at`` newer), so pages without chart data
    never fill ``limit`` run after run and older refillable pages are still reached.

    ``series_ids`` limits it to those series (the backfill's early refetch: one shard's share)."""
    summary = {"pages": 0, "games": 0, "no_data": 0, "no_page": 0, "errors": 0, "skipped": 0}
    only = "" if series_ids is None else " AND g.series_id = ANY(%(ids)s)"
    only_r = "" if series_ids is None else " AND r.series_id = ANY(%(ids)s)"
    params = {"ids": list(series_ids or [])}
    with store.con, store.con.cursor() as cur:
        cur.execute(store._q(f"""
            SELECT count(*) FROM {{s}}.games g
            WHERE {_MISSING}{only}
              AND NOT EXISTS (SELECT 1 FROM {{s}}.raw_pages r WHERE r.series_id = g.series_id)"""), params)
        summary["no_page"] = cur.fetchone()[0]
        cur.execute(store._q(f"""
            SELECT DISTINCT ON (r.series_id) r.series_id, r.url, r.fetched_at,
                   r.early_checked_at IS NOT NULL AND r.early_checked_at >= r.fetched_at
            FROM {{s}}.raw_pages r
            WHERE EXISTS (SELECT 1 FROM {{s}}.games g WHERE g.series_id = r.series_id AND {_MISSING}){only_r}
            ORDER BY r.series_id, r.fetched_at DESC"""), params)
        latest = cur.fetchall()
        checked = [row[0] for row in latest if row[3]]
        if checked:
            cur.execute(store._q(f"""
                SELECT count(*) FROM {{s}}.games g WHERE g.series_id = ANY(%s) AND {_MISSING}"""),
                (checked,))
            summary["skipped"] = cur.fetchone()[0]
        pages = sorted((row[:3] for row in latest if not row[3]), key=lambda row: row[2], reverse=True)
    if limit is not None:
        pages = pages[:max(limit, 0)]

    for series_id, url, _ in pages:
        with store.con, store.con.cursor() as cur:
            cur.execute(store._q("SELECT html_gz FROM {s}.raw_pages WHERE url = %s"), (url,))
            row = cur.fetchone()
        if not row:
            continue
        try:
            html = gzip.decompress(bytes(row[0])).decode("utf-8")
            series = dltv.parse_series(html, url)
        except Exception as e:  # one bad archived page never stops the rest
            log.warning("early-refill: series %s (%s): %s", series_id, url, e)
            summary["errors"] += 1
            _mark_checked(store, url)
            continue
        summary["pages"] += 1
        with store.con, store.con.cursor() as cur:
            for g in series.games:
                if g.radiant_gold_lead_10 is None and g.radiant_kills_10 is None and g.dire_kills_10 is None:
                    cur.execute(store._q(f"""
                        SELECT count(*) FROM {{s}}.games g
                        WHERE g.map_id = %s AND g.series_id = %s AND {_MISSING}"""), (g.map_id, series_id))
                    summary["no_data"] += cur.fetchone()[0]
                    continue
                cur.execute(store._q(f"""
                    UPDATE {{s}}.games g SET radiant_gold_lead_10 = %s, radiant_kills_10 = %s,
                        dire_kills_10 = %s
                    WHERE g.map_id = %s AND g.series_id = %s AND {_MISSING}"""),
                    (g.radiant_gold_lead_10, g.radiant_kills_10, g.dire_kills_10, g.map_id, series_id))
                summary["games"] += cur.rowcount
            _mark_checked(store, url, cur)
    return summary


def _mark_checked(store, url: str, cur=None) -> None:
    sql = store._q("UPDATE {s}.raw_pages SET early_checked_at = clock_timestamp() WHERE url = %s")
    if cur is not None:
        cur.execute(sql, (url,))
        return
    with store.con, store.con.cursor() as c:
        c.execute(sql, (url,))


def summary_line(summary: dict) -> str:
    return (f"early-refill: {summary['games']} games filled from {summary['pages']} archived pages; "
            f"{summary['no_data']} without 10-minute chart data, {summary['no_page']} could not be "
            f"refilled (no archived page), {summary['errors']} page errors, "
            f"{summary.get('skipped', 0)} skipped (page already parsed, no data; re-archive it to retry)")
