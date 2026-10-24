"""Thunderpick partner odds (CS2) for CS2 Scout: one read per run, saved to the shared database.

Owner 2026-10-16: Thunderpick's edge (Cloudflare) answers CS2 Scout's own server with HTTP 429 for hours at a time, while
one read from a GitHub runner returns every CS2 match's odds. The props workflow reads it once per run and saves the
answer as received (table thunderpick_snapshots); CS2 Scout uses the newest saved answer whenever it is newer than its
own. The key comes from THUNDERPICK_API_KEY and is never logged or stored.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

URL = "https://aggr.mightykiwi.xyz/api/partners-odds/esport/csgo"
PATH = "/api/partners-odds/esport/csgo"
KEEP_DAYS = 7
TIMEOUT = 15
log = logging.getLogger(__name__)


class NetworkError(Exception):
    """No HTTP answer (DNS, connection, timeout)."""


def fetch(key: str, timeout: float = TIMEOUT):
    """(HTTP status, body bytes, when the request was sent, duration in ms). HTTP errors are returned, not raised."""
    req = urllib.request.Request(URL, headers={"api-key": key, "Accept": "application/json",
                                               "User-Agent": "hltv-scraper/thunderpick"})
    sent, t0 = datetime.now(timezone.utc), time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status, body = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read() or b""
    except (urllib.error.URLError, OSError) as e:      # DNS, refused, reset, timeout
        raise NetworkError(type(e).__name__) from None
    return status, body, sent, round((time.monotonic() - t0) * 1000)


def _result(outcome, status=None, body=None, sent=None, ms=None, events=None, error=None):
    return {"outcome": outcome, "status": status, "events": events, "body": body if outcome == "ok" else None,
            "sent_at": sent or datetime.now(timezone.utc), "duration_ms": ms,
            "sha256": hashlib.sha256(body).hexdigest() if outcome == "ok" else None, "error": error}


def read(key: str, fetch_fn=fetch, attempts: int = 3, wait: float = 20.0, sleep=time.sleep) -> dict:
    """One answer. A 429, a 5xx, a network error or an empty list is tried again after `wait` s (doubling), `attempts`
    tries at most; 401 / 403 / 404 are configuration problems and are not retried. Returns the last attempt's result.

    An empty list is not an answer to keep: the feed returns one now and then between full answers (2026-10-23: 51
    CS2 events at 22:38, none at 23:08), and CS2 Scout uses the newest ok answer, so it would show no odds until the
    next run. It ends as outcome "empty" (events 0, no body) and CS2 Scout keeps the last ok one."""
    last = None
    for i in range(attempts):
        try:
            status, body, sent, ms = fetch_fn(key)
        except NetworkError as e:
            last = _result("network", error=str(e))
        else:
            if status == 200:
                try:
                    data = json.loads(body)
                except ValueError:
                    last = _result("bad_json", status, sent=sent, ms=ms)
                else:
                    if isinstance(data, list) and data:
                        return _result("ok", status, body, sent, ms, events=len(data))
                    last = (_result("empty", status, sent=sent, ms=ms, events=0) if isinstance(data, list)
                            else _result("bad_shape", status, sent=sent, ms=ms))
            else:
                kind = "rate_limited" if status == 429 else "auth" if status in (401, 403) else "http"
                last = _result(kind, status, sent=sent, ms=ms)
                if status in (401, 403, 404):
                    break
        if i + 1 < attempts:
            sleep(wait * 2 ** i)
    return last


def save(con, res: dict, runner: str | None = None) -> None:
    """One row per read (the answer itself only when it is ok); rows older than KEEP_DAYS go."""
    with con, con.cursor() as cur:
        cur.execute(
            "INSERT INTO thunderpick_snapshots (fetched_at, path, http_status, outcome, events, sha256, body_gz, "
            "duration_ms, runner, error) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (res["sent_at"], PATH, res["status"], res["outcome"], res["events"], res["sha256"],
             gzip.compress(res["body"]) if res.get("body") is not None else None, res["duration_ms"], runner,
             res["error"]))
        cur.execute("DELETE FROM thunderpick_snapshots WHERE fetched_at < now() - make_interval(days => %s)", (KEEP_DAYS,))
