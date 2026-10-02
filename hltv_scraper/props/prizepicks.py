"""PrizePicks projections from ``api.prizepicks.com/projections`` (JSON:API).

The board is ``data`` (one ``projection`` per line) plus ``included`` resources it links to:
``new_player`` (name, team), ``league``, ``stat_type`` and ``game`` (home/away teams).

PrizePicks puts bot protection (PerimeterX / DataDome) in front of the API: from a home
connection a plain request usually works, from cloud/datacenter IPs it answers 403 with a
challenge page. Three ways to get the board, tried in this order by ``scrape()``:

1. ``http``    - plain request (default)
2. ``browser`` - your own visible Chrome window loads the same URL; if PrizePicks shows a
                 check, complete it in that window and the scrape carries on
3. ``apify``   - the paid Apify actor ``zen-studio~prizepicks-player-props`` (needs
                 ``APIFY_API_TOKEN``); works from servers where the direct API is blocked
4. ``file``    - a JSON file you saved yourself by opening the URL in your browser
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from . import BlockedError, Prop, get_json, normalize_sport, parse_json, parse_time, plain, to_float

log = logging.getLogger(__name__)

API = "https://api.prizepicks.com/projections"
APIFY_URL = "https://api.apify.com/v2/acts/zen-studio~prizepicks-player-props/run-sync-get-dataset-items"
BOOK = "prizepicks"
# PrizePicks league ids (from github.com/lilfourn/PrizePicksAPI). PrizePicks adds and renumbers
# leagues - CS2 replaced CSGO (124) under a new number not listed here - so every full board that
# is read also records the ids it contains in LEAGUE_CACHE; after the first full pull,
# `--sport CS2` asks PrizePicks for the CS2 league alone.
LEAGUE_CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "hltv-scraper" / "prizepicks_leagues.json"
LEAGUE_IDS = {
    "PGA": 1, "MLB": 2, "WNBA": 3, "NASCAR": 4, "TENNIS": 5, "MLS": 6, "NBA": 7, "NHL": 8, "NFL": 9,
    "CFL": 11, "MMA": 12, "EPL": 14, "CFB": 15, "CBB": 20, "UCL": 79, "SOCCER": 82, "LOL": 121,
    "F1": 125, "COD": 145, "VAL": 159, "RL": 161, "CRICKET": 162, "AFL": 165, "DOTA2": 174,
}


def learned_leagues() -> dict[str, int]:
    try:
        return {k: int(v) for k, v in json.loads(LEAGUE_CACHE.read_text()).items()}
    except (OSError, ValueError, AttributeError):
        return {}


def learn_leagues(body: dict) -> None:
    """Remember the league ids of a full board (``league`` entries in ``included``)."""
    found = {normalize_sport(plain((r.get("attributes") or {}).get("name"))): int(r["id"])
             for r in body.get("included") or []
             if r.get("type") == "league" and str(r.get("id", "")).isdigit()}
    found.pop("", None)
    known = learned_leagues()
    if found and any(known.get(k) != v for k, v in found.items()):
        try:
            LEAGUE_CACHE.parent.mkdir(parents=True, exist_ok=True)
            LEAGUE_CACHE.write_text(json.dumps({**known, **found}, indent=1, sort_keys=True))
        except OSError as e:
            log.debug("could not save league ids: %s", e)


def resolve_league(name_or_id: str | int | None, strict: bool = True) -> str | None:
    """"LoL" / "valorant" / "121" -> "121". Unknown names raise (``strict``) or give None."""
    if name_or_id in (None, ""):
        return None
    text = str(name_or_id).strip()
    if text.isdigit():
        return text
    key = normalize_sport(text)
    ids = {**LEAGUE_IDS, **learned_leagues()}
    if key not in ids:
        if not strict:
            return None
        raise ValueError(f"unknown PrizePicks league {text!r}: pass its number "
                         f"(known: {', '.join(sorted(ids))})")
    return str(ids[key])


HEADERS = {
    "Origin": "https://app.prizepicks.com",
    "Referer": "https://app.prizepicks.com/",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-site",
}


def url(league_id: int | str | None = None, page: int | None = None, per_page: int = 1000) -> str:
    query = {"per_page": per_page, "single_stat": "true", "game_mode": "pickem",
             "include": "new_player,league,stat_type,game"}
    if league_id:
        query["league_id"] = resolve_league(league_id)
    if page:
        query["page"] = page
    return f"{API}?{urlencode(query)}"


def _next_page(body: dict, page: int) -> int | None:
    meta = body.get("meta") or {}
    total = meta.get("total_pages") or (meta.get("pagination") or {}).get("total_pages")
    if total and page < int(total):
        return page + 1
    if (body.get("links") or {}).get("next") and body.get("data"):
        return page + 1
    return None


def merge(pages: list[dict]) -> dict:
    """Join paginated responses into one body (``included`` de-duplicated)."""
    data, included, seen = [], [], set()
    for body in pages:
        data += body.get("data") or []
        for res in body.get("included") or []:
            key = (res.get("type"), res.get("id"))
            if key not in seen:
                seen.add(key)
                included.append(res)
    return {"data": data, "included": included}


def fetch_http(league_id=None, max_pages: int = 10, delay: float = 1.5) -> dict:
    pages, page = [], 1
    while page and len(pages) < max_pages:
        body = get_json(url(league_id, page if page > 1 else None), headers=HEADERS)
        if not isinstance(body.get("data"), list):
            raise BlockedError(f"PrizePicks: unexpected response {str(body)[:200]}")
        pages.append(body)
        if not league_id:
            learn_leagues(body)
        page = _next_page(body, page)
        if page:
            time.sleep(delay)
    return merge(pages)


def fetch_browser(league_id=None, timeout: float = 180.0, profile_dir: str | None = None) -> dict:
    """Load the API URL in a normal, visible Chrome and read the JSON off the page.

    Uses a persistent Chrome profile (``~/.prizepicks-chrome`` by default) so a check you
    complete once is remembered for the next runs.
    """
    from selenium import webdriver

    options = webdriver.ChromeOptions()
    options.add_argument(f"--user-data-dir={profile_dir or Path.home() / '.prizepicks-chrome'}")
    options.add_argument("--window-size=1280,900")
    driver = webdriver.Chrome(options=options)
    try:
        driver.get("https://app.prizepicks.com/")
        time.sleep(3)
        driver.get(url(league_id))
        deadline = time.monotonic() + timeout
        warned = False
        while True:
            text = driver.execute_script("return document.body ? document.body.innerText : ''") or ""
            if text.lstrip().startswith("{"):
                return parse_json(text, API)
            if time.monotonic() > deadline:
                raise BlockedError("PrizePicks: no JSON in the browser window before the timeout")
            if not warned:
                log.warning("PrizePicks is showing a check in the Chrome window - complete it there "
                            "(waiting up to %.0fs)", timeout)
                warned = True
            time.sleep(2)
            if "projections" not in driver.current_url:
                driver.get(url(league_id))
    finally:
        driver.quit()


def fetch_apify(leagues: list[str] | None = None, token: str | None = None, timeout: float = 300.0) -> list[dict]:
    token = token or os.environ.get("APIFY_API_TOKEN", "").strip()
    if not token:
        raise BlockedError("set APIFY_API_TOKEN to use the Apify actor")
    payload = json.dumps({"leagues": leagues} if leagues else {}).encode()
    request = urllib.request.Request(APIFY_URL, data=payload, method="POST", headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            rows = parse_json(response.read(), "apify")
    except OSError as e:  # never log the request: it carries the token
        raise BlockedError(f"Apify actor failed: {getattr(e, 'code', '')} {getattr(e, 'reason', e)}") from None
    if not isinstance(rows, list):
        raise BlockedError(f"Apify actor: expected a list, got {str(rows)[:200]}")
    return rows


def parse_apify(rows: list[dict], league: str = "") -> list[Prop]:
    """Rows from the Apify actor (already flattened: player_name, stat, line, home_team, ...).

    Rows don't always name their league; ``league`` is used for those (the one that was asked for).
    """
    props = []
    for row in rows:
        line = to_float(row.get("line"))
        if line is None or line <= 0 or (row.get("status") not in (None, "pre_game")):
            continue
        team, home, away = (plain(row.get(k) or "") for k in ("player_team", "home_team", "away_team"))
        opponent = away if team and team == home else home if team and team == away else ""
        odds_type = str(row.get("odds_tier") or row.get("odds_type") or "standard").lower()
        odds_type = odds_type if odds_type in ("goblin", "demon") else "standard"
        row_league = plain(row.get("league") or row.get("league_name") or "") or league
        props.append(Prop(
            book=BOOK, sport=normalize_sport(row_league), league=row_league,
            player=plain(row.get("player_name") or ""), team=team, opponent=opponent,
            matchup=f"{away} @ {home}" if home and away else "",
            stat=plain(row.get("stat") or ""), line=line, odds_type=odds_type,
            higher=1.0, lower=1.0 if odds_type == "standard" else None,
            start_time=parse_time(row.get("start_time")),
            line_id=str(row.get("projection_id") or ""), updated_at=row.get("updated_at") or "",
        ))
    return props


def _browser(league_id) -> dict:
    body = fetch_browser(league_id)
    if not league_id:
        learn_leagues(body)
    return body


def fetch_file(path: str) -> dict:
    return parse_json(Path(path).read_bytes(), path)


def parse(body: dict, include_live: bool = False) -> list[Prop]:
    included: dict[tuple[str, str], dict] = {}
    for res in body.get("included") or []:
        included[(res.get("type"), str(res.get("id")))] = res.get("attributes") or {}

    def linked(projection: dict, rel: str, kind: str) -> dict:
        ref = ((projection.get("relationships") or {}).get(rel) or {}).get("data") or {}
        return included.get((kind, str(ref.get("id"))), {}) if ref else {}

    props = []
    for projection in body.get("data") or []:
        a = projection.get("attributes") or {}
        status = a.get("status") or "pre_game"
        if status != "pre_game" and not (include_live and status == "in_game"):
            continue
        line = to_float(a.get("line_score"))
        if line is None or line <= 0:
            continue
        player = linked(projection, "new_player", "new_player")
        league = linked(projection, "league", "league")
        game = linked(projection, "game", "game")

        league_name = plain(league.get("name") or player.get("league") or "")
        team = plain(player.get("team") or "")
        name = plain(player.get("display_name") or player.get("name") or player.get("team_name")
                     or a.get("description") or "")

        teams = ((game.get("metadata") or {}).get("game_info") or {}).get("teams") or {}
        home = plain((teams.get("home") or {}).get("abbreviation") or "")
        away = plain((teams.get("away") or {}).get("abbreviation") or "")
        description = plain(a.get("description") or "")
        if home and away and team in (home, away):
            opponent = away if team == home else home
        else:
            opponent = description
        matchup = f"{away} @ {home}" if home and away else (f"{team} vs {description}" if team else description)

        odds_type = str(a.get("odds_type") or "standard").lower()
        props.append(Prop(
            book=BOOK,
            sport=normalize_sport(league_name),
            league=league_name,
            player=name,
            team=team,
            opponent=opponent,
            matchup=matchup,
            stat=plain(a.get("stat_display_name") or a.get("stat_type") or ""),
            line=line,
            odds_type=odds_type if odds_type in ("goblin", "demon") else "standard",
            # Goblins/demons can only be played "more" on PrizePicks
            higher=1.0,
            lower=1.0 if odds_type not in ("goblin", "demon") else None,
            start_time=parse_time(a.get("start_time")),
            line_id=str(projection.get("id", "")),
            updated_at=a.get("updated_at") or "",
        ))
    return props


def scrape(method: str = "auto", league_id=None, file: str | None = None,
           sports: list[str] | None = None) -> list[Prop]:
    """``method``: auto | http | browser | apify | file.

    ``auto`` tries the plain request, then Apify (if ``APIFY_API_TOKEN`` is set), then Chrome.
    With a single sport in ``sports`` and its league id known, only that league is requested.
    """
    apify_leagues = [normalize_sport(s) for s in sports] if sports else None
    one_league = apify_leagues[0] if apify_leagues and len(apify_leagues) == 1 else ""
    if file or method == "file":
        if not file:
            raise ValueError("method 'file' needs a file path")
        body = fetch_file(file)
        if isinstance(body, list):
            return parse_apify(body, one_league)
        learn_leagues(body)
        return parse(body)
    if league_id is None and sports and len(sports) == 1:
        league_id = resolve_league(sports[0], strict=False)
        if league_id:
            log.info("PrizePicks: %s only (league %s)", sports[0], league_id)
    if method == "browser":
        return parse(_browser(league_id))
    if method == "apify":
        return parse_apify(fetch_apify(apify_leagues), one_league)
    try:
        return parse(fetch_http(league_id))
    except BlockedError as e:
        if method == "http":
            raise
        log.warning("PrizePicks blocked the plain request (%s)", e)
    if os.environ.get("APIFY_API_TOKEN"):
        log.info("trying the Apify actor")
        try:
            return parse_apify(fetch_apify(apify_leagues), one_league)
        except BlockedError as e:
            log.warning("%s", e)
    log.info("opening a Chrome window for PrizePicks")
    try:
        return parse(_browser(league_id))
    except Exception as e:
        raise BlockedError(
            f"PrizePicks: every method failed (last: {e}). Open {url()} in your browser, save the page "
            "as JSON and pass it with --pp-file, or set APIFY_API_TOKEN") from None
