"""Resumable six-calendar-month results discovery, separate from live polling.

Discover the shared match catalogue rather than guessing a player's old teams.
The existing collector drains the resulting series queue and keeps player IDs.
An indexed date range is not a claim that DLTV supplied every player's stats.
"""
import calendar
import hashlib
import json
import logging
import time
from datetime import date
from urllib.parse import urlparse

from . import dltv

KEY = "history_backfill_v1"
# Set by the collector when history_step raises, cleared on the next clean step; the health check
# warns (history_stalled) when it is older than a day, so a stuck backfill is not silent.
ERROR_SINCE_KEY = "history_error_since"

log = logging.getLogger(__name__)


def six_months_before(day):
    month = day.year * 12 + day.month - 1 - 6
    year, month = divmod(month, 12)
    month += 1
    return day.replace(year=year, month=month,
                       day=min(day.day, calendar.monthrange(year, month)[1]))


def history_step(store, fetcher, now, *, max_pages=10, seconds=90,
                 clock=time.monotonic, stop=None):
    """Checkpoint each page after saving it; failures never advance the cursor.

    Cap the normal series queue so history cannot grow an unbounded backlog.
    Do not stop at an already-known page: that is correct for live polling only.
    """
    raw = store.get_state(KEY)
    state = json.loads(raw) if raw else {
        "start": six_months_before(now.date()).isoformat(),
        "cursor": dltv.results_url(), "pages": 0,
        "index_complete": False,
    }
    if state["index_complete"]:
        return state
    floor = date.fromisoformat(state["start"])
    deadline = clock() + seconds
    for _ in range(max_pages):
        if clock() >= deadline or (stop is not None and stop.is_set()):
            break
        if len(store.due_series(limit=100)) >= 100:
            break
        url = state["cursor"]
        html = fetcher.get(url)
        if dltv.is_gate(html):
            raise ValueError("History source returned a browser check; cursor retained")
        rows = dltv.parse_listing(html)
        older = dltv.next_page_url(html)
        if not rows and not older:
            raise ValueError("History page has no results or older-page link; cursor retained")
        if any(m.status != "finished" for m in rows):
            raise ValueError("History page contains non-final results; cursor retained")
        # Old date pages end with an "Unknown Date" group (a finished series DLTV has no time
        # for). It cannot be placed against the six-month floor, so it is left out; rejecting
        # the whole page instead stalled the backfill there for good.
        undated = [m.series_id for m in rows if m.time is None]
        if undated:
            log.info("history %s: skipping %d undated row(s) %s", url, len(undated), undated[:5])
        dated = [m for m in rows if m.time is not None]
        fingerprint = hashlib.sha256(
            json.dumps(sorted(m.series_id for m in rows)).encode()).hexdigest()
        if rows and fingerprint == state.get("fingerprint"):
            raise ValueError("History source repeated the previous page; cursor retained")
        # Strict date links prevent loops, accidental off-site requests and silently
        # walking forward when the source changes its pagination markup.
        if older:
            parsed = urlparse(older)
            if parsed.scheme != "https" or parsed.netloc != "dltv.org":
                raise ValueError("Unexpected history pagination host")
            older_day = date.fromisoformat(parsed.path.removeprefix("/results/"))
            if parsed.path != "/results/" + older_day.isoformat() or parsed.query:
                raise ValueError("Unexpected history pagination path")
            current_path = urlparse(url).path
            if current_path != "/results" and older_day >= date.fromisoformat(current_path.rsplit("/", 1)[1]):
                raise ValueError("History pagination did not move backwards")
        eligible = [m for m in dated if floor <= m.time.date() <= now.date()]
        store.save_listing(eligible)
        # Saving rows before the cursor makes retries idempotent, including a crash
        # between those two transactions. No existing player/game rows are deleted.
        state = {**state, "pages": state["pages"] + 1,
                 "fingerprint": fingerprint, "updated_at": now.isoformat(),
                 "index_complete": bool(dated and max(m.time.date() for m in dated) < floor)
                     or bool(older and older_day < floor),
                 "cursor": older or url}
        if not older and not state["index_complete"]:
            # An unexpectedly short catalogue is not six months of coverage.
            raise ValueError("History pagination ended before six-month boundary")
        store.set_state(KEY, json.dumps(state))
        if state["index_complete"]:
            break
    return state
