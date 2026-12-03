"""OpenDota enrichment: patch, start time and laning numbers for stored DLTV games.

``GET https://api.opendota.com/api/matches/<steam_match_id>`` (no key). The free tier allows about
60 requests a minute and a daily cap, so calls are paced (``MIN_INTERVAL`` apart), a run makes at
most ``limit`` of them, and a 429 waits once and then ends the run. A parse is never requested
(no ``POST /request``): a match OpenDota has not parsed yet is stored without its lane fields and
fetched again later (see the ``OD_*`` retry windows in dota.store).

Per game it stores ``game_meta`` (patch, start, winner, parsed or not) and one
``game_player_lanes`` row per player: lane / lane role / roaming / lane efficiency and gold, XP,
last hits, denies, kills, deaths and assists at 10:00 - those only when OpenDota parsed the
replay. Each OpenDota account is matched to a DLTV player: ``players.steam_id`` first, else the
DLTV player on the same side who played the same hero, else NULL.
"""

from __future__ import annotations

import http.client
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)

API = "https://api.opendota.com/api"
MIN_INTERVAL = 1.1          # seconds between two requests (free tier: ~60 a minute)
KEYED_MIN_INTERVAL = 0.1    # with the API key: at most ~600 a minute, a fifth of the paid tier's 3000
# With the key every request is paid (the owner approved faster enrichment on 2026-12-03 with no
# amount named): a hard ceiling per calendar month (UTC) for all runs together, kept in
# scraper_state. About $10 a month at most at OpenDota's per-call price; the backlog is far less.
MONTHLY_CAP_KEYED = 100_000
MONTH_STATE_KEY = "opendota_month"
RATE_LIMIT_WAIT = 30.0      # after a 429: wait this long (or Retry-After), once
MAX_RATE_LIMIT_WAIT = 2 * RATE_LIMIT_WAIT  # a longer Retry-After (e.g. the daily cap) ends the run
TIMEOUT = 20
MINUTE = 10                 # the "_10" numbers: index 10 of the per-minute arrays, logs before 600 s
OK_STATE_KEY = "opendota_ok_at"          # last time a match was fetched (scraper_state)
SUMMARY_STATE_KEY = "opendota_summary"   # the last enrichment run, as JSON
KEY_ENV = "OPENDOTA_API_KEY"   # optional OpenDota API key (GitHub secret of the same name)
KEY_HOST = "api.opendota.com"  # the key is sent to this host over HTTPS only, nowhere else
_SECRETS: set[str] = set()     # keys in use, scrubbed from every logged error


def redact(text) -> str:
    """``text`` with any API key in use replaced by ***."""
    text = str(text)
    for secret in _SECRETS:
        text = text.replace(secret, "***")
    return text


class RateLimited(RuntimeError):
    """OpenDota kept answering 429: stop this run, the games stay due."""


class Client:
    """Paced GETs against the OpenDota API. ``get`` returns (HTTP status, parsed JSON or None)."""

    def __init__(self, base: str = API, min_interval: float | None = None,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 opener=urlopen, api_key: str | None = None):
        self.base = base.rstrip("/")
        self.sleep, self.clock, self.opener = sleep, clock, opener
        self.requests = 0
        self._last: float | None = None
        key = (api_key if api_key is not None else os.environ.get(KEY_ENV, "")).strip()
        target = urlsplit(self.base)
        # Only for the OpenDota API itself, over HTTPS: never to a test server or another host.
        self._key = key if key and target.scheme == "https" and target.hostname == KEY_HOST else None
        if self._key:
            _SECRETS.add(self._key)
        self.min_interval = (min_interval if min_interval is not None
                             else KEYED_MIN_INTERVAL if self._key else MIN_INTERVAL)
        # With the key: faster pacing (KEYED_MIN_INTERVAL) and the monthly ceiling in enrich().

    @property
    def authenticated(self) -> bool:
        return self._key is not None

    def _url(self, path: str) -> str:
        if not self._key:
            return self.base + path
        return self.base + path + ("&" if "?" in path else "?") + urlencode({"api_key": self._key})

    def _pace(self) -> None:
        if self._last is not None:
            wait = self.min_interval - (self.clock() - self._last)
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()

    def _once(self, path: str):
        self._pace()
        self.requests += 1
        req = Request(self._url(path), headers={"Accept": "application/json",
                                                 "User-Agent": "dota-collector"})
        try:
            with self.opener(req, timeout=TIMEOUT) as r:
                return r.status, json.loads(r.read().decode("utf-8")), None
        except HTTPError as e:
            return e.code, None, e.headers.get("Retry-After") if e.headers else None

    def get(self, path: str, budget_left: Callable[[], float] | None = None):
        status, body, retry_after = self._once(path)
        if status == 429:
            try:
                wait = float(retry_after) if retry_after else RATE_LIMIT_WAIT
            except ValueError:
                wait = RATE_LIMIT_WAIT
            if wait > MAX_RATE_LIMIT_WAIT:
                raise RateLimited(f"OpenDota rate limit (429), Retry-After {wait:.0f} s is too long to wait")
            if budget_left is not None and budget_left() < wait + 5:
                raise RateLimited("OpenDota rate limit (429), no time left to wait")
            log.warning("OpenDota rate limit: waiting %.0f s", wait)
            self.sleep(wait)
            status, body, _ = self._once(path)
            if status == 429:
                raise RateLimited("OpenDota rate limit (429) twice")
        return status, body


def key_configured() -> bool:
    """Whether a default Client would send the API key (the secret is set)."""
    return bool(os.environ.get(KEY_ENV, "").strip())


def month_requests(store, month: str) -> int:
    """OpenDota requests counted for ``month`` (YYYY-MM, UTC) by all runs together."""
    try:
        saved = json.loads(store.get_state(MONTH_STATE_KEY) or "{}")
    except ValueError:
        return 0
    return int(saved.get("requests") or 0) if saved.get("month") == month else 0


def _add_month_requests(store, month: str, n: int) -> None:
    if n <= 0:
        return
    store.set_state(MONTH_STATE_KEY, json.dumps({"month": month, "requests": month_requests(store, month) + n}))


# --------------------------------------------------------------------------- parsing


def _at(values, i: int = MINUTE):
    return values[i] if isinstance(values, list) and len(values) > i else None


def _before(log_entries, seconds: int = MINUTE * 60):
    if not isinstance(log_entries, list):
        return None
    return sum(1 for e in log_entries if isinstance(e, dict) and (e.get("time") or 0) < seconds)


def is_parsed(match: dict) -> bool:
    od = match.get("od_data") or {}
    if "has_parsed" in od:
        return bool(od["has_parsed"])
    return match.get("version") is not None


def parse_match(match: dict, patch_names: dict[int, str] | None = None) -> tuple[dict, list[dict]]:
    """OpenDota match JSON -> (game_meta fields, game_player_lanes rows without player_id).

    kills/deaths/assists at 10:00 count kills_log / deaths_log / assists_log entries before 600 s
    (parsed matches only; a log OpenDota did not send leaves its column NULL)."""
    parsed = is_parsed(match)
    start = match.get("start_time")
    patch = match.get("patch")
    meta = {
        "patch": patch,
        "patch_name": (patch_names or {}).get(patch) if patch is not None else None,
        "od_start_time": datetime.fromtimestamp(start, timezone.utc) if start else None,
        "radiant_win": match.get("radiant_win"),
        "od_parsed": parsed,
    }
    rows = []
    for p in match.get("players") or []:
        radiant = p.get("isRadiant")
        if radiant is None and p.get("player_slot") is not None:
            radiant = p["player_slot"] < 128
        row = {"account_id": p.get("account_id"), "is_radiant": radiant,
               "hero_id_valve": p.get("hero_id"), "lane": None, "lane_role": None,
               "is_roaming": None, "lane_efficiency_pct": None, "gold_10": None, "xp_10": None,
               "lh_10": None, "dn_10": None, "kills_10": None, "deaths_10": None, "assists_10": None}
        if parsed:
            eff = p.get("lane_efficiency")
            row.update({
                "lane": p.get("lane"), "lane_role": p.get("lane_role"), "is_roaming": p.get("is_roaming"),
                "lane_efficiency_pct": round(eff * 100, 2) if isinstance(eff, (int, float)) else None,
                "gold_10": _at(p.get("gold_t")), "xp_10": _at(p.get("xp_t")),
                "lh_10": _at(p.get("lh_t")), "dn_10": _at(p.get("dn_t")),
                "kills_10": _before(p.get("kills_log")), "deaths_10": _before(p.get("deaths_log")),
                "assists_10": _before(p.get("assists_log")),
            })
        rows.append(row)
    return meta, rows


def _norm(name) -> str:
    return re.sub(r"[^a-z0-9]", "", str(name or "").lower())


def match_players(rows: list[dict], context: dict, by_steam: dict[int, list[int]],
                  hero_names: Callable[[], dict[int, str]]) -> int:
    """Fill ``player_id`` in ``rows`` (in place); returns how many were matched.

    1. ``players.steam_id`` == account id (DLTV stores the 32-bit account id for most players;
       among several DLTV players with that id, the one in this game wins);
    2. else the DLTV player on the same side (radiant/dire team id) with the same hero;
    3. else NULL. ``hero_names`` (Valve hero id -> name) is only called when step 2 is needed."""
    in_game = {p["player_id"] for p in context["players"] if p["player_id"] is not None}
    taken: set[int] = set()
    matched = 0
    pending = []
    for r in rows:
        r["player_id"] = None
        ids = by_steam.get(r.get("account_id")) or []
        pick = next((i for i in ids if i in in_game), ids[0] if ids else None)
        if pick is not None:
            r["player_id"] = pick
            taken.add(pick)
            matched += 1
        else:
            pending.append(r)
    if not pending:
        return matched
    names = hero_names() or {}
    for r in pending:
        team = context["radiant_team_id"] if r.get("is_radiant") else context["dire_team_id"]
        hero = _norm(names.get(r.get("hero_id_valve")))
        if team is None or r.get("is_radiant") is None or not hero:
            continue
        cands = [p["player_id"] for p in context["players"]
                 if p["player_id"] is not None and p["player_id"] not in taken
                 and p["team_id"] == team and _norm(p["hero"]) == hero]
        if len(cands) == 1:
            r["player_id"] = cands[0]
            taken.add(cands[0])
            matched += 1
    return matched


# --------------------------------------------------------------------------- run


class _Constants:
    """OpenDota /constants, fetched at most once per run (lazily) and kept in memory."""

    def __init__(self, client: Client, budget_left: Callable[[], float],
                 can_fetch: Callable[[], bool] = lambda: True):
        self.client, self.budget_left, self.can_fetch = client, budget_left, can_fetch
        self._patch: dict[int, str] | None = None
        self._heroes: dict[int, str] | None = None

    def _get(self, path: str):
        try:
            status, body = self.client.get(path, self.budget_left)
        except RateLimited:
            raise
        except (URLError, OSError, ValueError, http.client.HTTPException) as e:
            log.warning("OpenDota %s: %s", path, redact(e))
            return None
        return body if status == 200 else None

    def patches(self) -> dict[int, str] | None:
        """Patch id -> name; None when not cached and the run's request limit is spent."""
        if self._patch is None:
            if not self.can_fetch():
                return None
            body = self._get("/constants/patch")
            self._patch = {int(p["id"]): str(p["name"]) for p in body or []
                           if isinstance(p, dict) and p.get("id") is not None and p.get("name")}
        return self._patch

    def heroes(self) -> dict[int, str] | None:
        """Valve hero id -> name; None when not cached and the run's request limit is spent."""
        if self._heroes is None:
            if not self.can_fetch():
                return None
            body = self._get("/constants/heroes")
            self._heroes = {int(h["id"]): str(h.get("localized_name") or "") for h in (body or {}).values()
                            if isinstance(h, dict) and h.get("id") is not None}
        return self._heroes


def enrich(store, limit: int = 60, *, client: Client | None = None, time_budget: float | None = None,
           clock: Callable[[], float] = time.monotonic) -> dict:
    """Fetch OpenDota data for up to ``limit`` due games, newest first (``limit`` counts every
    request, the /constants ones included). ``time_budget`` (seconds) stops the run early; None
    means no time limit, and 0 means no time left (nothing is fetched).

    The patch table is fetched before the first match (every match needs it); the hero table only
    when a player cannot be matched by steam id. Both are kept for the rest of the run. A game
    whose hero table could not be fetched because the limit was spent is not saved: it stays due
    and comes first next run (unless it is the run's first match, so a tiny limit still progresses).

    Returns a summary: games tried, parsed / unparsed / missing / errors, players matched."""
    client = client or Client()
    started = clock()
    # None = no time limit; 0 (or less) is a spent budget, not "unlimited".
    budget_left = ((lambda: time_budget - (clock() - started)) if time_budget is not None
                   else (lambda: float("inf")))
    summary = {"due": 0, "fetched": 0, "parsed": 0, "unparsed": 0, "missing": 0, "errors": 0,
               "players": 0, "players_matched": 0, "requests": 0, "stopped": None,
               "authenticated": bool(getattr(client, "authenticated", False))}
    if limit <= 0:
        return summary
    log.info("OpenDota: %s", "requests with the API key" if summary["authenticated"] else "no API key (free tier)")
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    if summary["authenticated"]:
        used = month_requests(store, month)
        left = max(0, MONTHLY_CAP_KEYED - used)
        if left < limit:
            log.warning("OpenDota: %d of the %d paid requests allowed this month used - %d left",
                        used, MONTHLY_CAP_KEYED, left)
            limit = left
        if limit <= 0:
            summary["stopped"] = "monthly cap"
            return summary
    due = store.opendota_due(limit=limit)
    summary["due"] = len(due)
    first_requests = client.requests

    def under_limit() -> bool:
        return client.requests - first_requests < limit

    constants = _Constants(client, budget_left, under_limit)
    ok_at = None
    handled = 0  # matches requested this run
    try:
        for map_id, steam_match_id in due:
            if not under_limit():
                summary["stopped"] = "limit"
                break
            if budget_left() < MIN_INTERVAL + TIMEOUT:
                summary["stopped"] = "time"
                break
            try:
                if constants._patch is None and limit - (client.requests - first_requests) >= 2:
                    constants.patches()
                status, body = client.get(f"/matches/{int(steam_match_id)}", budget_left)
                handled += 1
            except RateLimited as e:
                summary["stopped"] = "rate limit"
                log.warning("%s - the rest stays due", redact(e))
                break
            except (URLError, OSError, ValueError, http.client.HTTPException) as e:
                handled += 1
                summary["errors"] += 1
                store.mark_opendota(steam_match_id, "error", redact(f"{type(e).__name__}: {e}"))
                continue
            if status == 404:
                summary["missing"] += 1
                store.mark_opendota(steam_match_id, "missing", "404")
                continue
            if status != 200 or not isinstance(body, dict) or not body.get("players"):
                summary["errors"] += 1
                store.mark_opendota(steam_match_id, "error", f"HTTP {status}" if status != 200
                                    else "no players in the response")
                continue
            try:
                meta, rows = parse_match(body)
                if meta["patch"] is not None:
                    meta["patch_name"] = (constants.patches() or {}).get(meta["patch"])
                context = store.game_context(map_id)
                by_steam = store.player_ids_by_steam(r["account_id"] for r in rows)
                heroes_missing = []

                def heroes():
                    table = constants.heroes()
                    if table is None:
                        heroes_missing.append(True)
                    return table or {}

                match_players(rows, context, by_steam, heroes)
                if heroes_missing and handled > 1:
                    # the hero table is needed but the limit is spent: keep the game due rather
                    # than store it with players left unmatched for good
                    summary["stopped"] = "limit"
                    break
                store.save_opendota(map_id, steam_match_id, meta, rows)
            except RateLimited as e:
                summary["stopped"] = "rate limit"
                log.warning("%s - the rest stays due", redact(e))
                store.con.rollback()
                break
            except Exception as e:  # one odd match never stops the run
                store.con.rollback()
                summary["errors"] += 1
                log.warning("OpenDota match %s: %s", steam_match_id, redact(e))
                store.mark_opendota(steam_match_id, "error", redact(f"{type(e).__name__}: {e}"))
                continue
            ok_at = datetime.now(timezone.utc)
            summary["fetched"] += 1
            summary["parsed" if meta["od_parsed"] else "unparsed"] += 1
            summary["players"] += len([r for r in rows if r.get("account_id") is not None])
            summary["players_matched"] += sum(1 for r in rows if r.get("account_id") is not None
                                              and r.get("player_id") is not None)
    finally:
        # also after an unexpected error: what was fetched still counts (health check, summary)
        summary["requests"] = client.requests - first_requests
        try:
            _add_month_requests(store, month, summary["requests"])
        except Exception as e:
            log.warning("OpenDota: could not count this month's requests: %s", redact(e))
        try:
            if ok_at is not None:
                store.set_state(OK_STATE_KEY, ok_at.isoformat())
            store.set_state(SUMMARY_STATE_KEY, json.dumps({**summary, "at": datetime.now(timezone.utc).isoformat()}))
        except Exception as e:  # never hide the original error
            log.warning("OpenDota: could not record the run: %s", redact(e))
    log.info("OpenDota: %s", summary_line(summary))
    return summary


def summary_line(s: dict) -> str:
    return (f"{s['fetched']} of {s['due']} due games fetched ({s['parsed']} parsed, "
            f"{s['unparsed']} not parsed yet), {s['missing']} unknown, {s['errors']} errors, "
            f"players matched {s['players_matched']}/{s['players']}, {s['requests']} requests"
            + (f", stopped: {s['stopped']}" if s.get("stopped") else ""))
