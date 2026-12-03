"""Parsers for dltv.org pages (Dota 2). Pure functions: HTML in, dota.models out, no network.

DLTV embeds most of a match page as JSON in ``<script data-js-module="...">`` tags, so the
match parser reads that first and only falls back to the HTML for what the JSON lacks (ban
hero names, or a page whose JSON is missing). Listings, event, team and ranking pages are
plain HTML. Every timestamp DLTV writes is UTC without a zone marker.

Nothing here touches hltv_scraper: the Dota side is kept apart from the HLTV setup on purpose.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import Any, Iterable
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .models import (
    BASE_URL,
    DraftAction,
    EventPage,
    EventRef,
    Game,
    GamePlayer,
    Heroes,
    ListedMatch,
    Odds,
    Player,
    PlayerMatch,
    PlayerMatchesPage,
    RankedTeam,
    Series,
    Team,
    TeamPage,
)

log = logging.getLogger(__name__)

# "/matches/<id>" only: the ad slider links "/l/p-12/banner_matches/<id>", whose "_matches"
# must not count, and its ids duplicate real rows anyway.
_SERIES_STRICT_RE = re.compile(r"/matches/(\d+)(?:/([^/#?\s]+))?")
_PLACEHOLDER_IMAGES = ("/images/desktop/empty/", "empty/team.svg")
_FLAG_RE = re.compile(r"/4x3/([a-z\-]+)\.svg")
_TIER_CODES = {"S": 1, "A": 3, "B": 5, "C": 7}
_GATE_TITLES = ("checking your browser", "please confirm you are human", "just a moment")
_STATUS_CODES = {0: "upcoming", 1: "live", 2: "finished"}


class ParseError(ValueError):
    """The HTML is not the page type the parser expects (e.g. DLTV's bot gate, an error page)."""


# --------------------------------------------------------------------------- urls


def matches_url() -> str:
    return f"{BASE_URL}/matches"


def results_url(page: int = 1) -> str:
    # NB: in the fixtures DLTV ignores ?page=N (page 2 == page 1); next_page_url() gives the
    # date-based link the site really paginates with. Callers dedupe by id either way.
    return f"{BASE_URL}/results" if page <= 1 else f"{BASE_URL}/results?page={page}"


def series_url(series_id: int, slug: str | None = None) -> str:
    return f"{BASE_URL}/matches/{series_id}" + (f"/{slug}" if slug else "")


_PLAYER_SLUG_RE = re.compile(r"[A-Za-z0-9._~%-]+")


def player_matches_url(slug: str, page: int = 1) -> str:
    """A player's match history, newest first: page 1 has no query, later pages ``?page=N``."""
    slug = str(slug or "").strip().strip("/")
    if not _PLAYER_SLUG_RE.fullmatch(slug):
        raise ValueError(f"not a DLTV player slug: {slug!r}")
    return f"{BASE_URL}/players/{slug}/matches" + (f"?page={int(page)}" if page > 1 else "")


def series_id_from_url(url: str) -> int | None:
    """Series id from a match URL (absolute or relative); None for anything else."""
    if url is None:
        return None
    url = str(url).strip()
    if url.isdigit():
        return int(url)
    m = _SERIES_STRICT_RE.search(url if url.startswith("/") or "://" in url else "/" + url)
    return int(m.group(1)) if m else None


def _slug_from_series_url(url: str | None) -> str:
    m = _SERIES_STRICT_RE.search(url or "")
    return (m.group(2) or "") if m else ""


def _last_path_part(href: str | None) -> str | None:
    if not href:
        return None
    path = href.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    part = path.rsplit("/", 1)[-1]
    return part or None


# --------------------------------------------------------------------------- helpers


def _soup(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def is_gate(html: str) -> bool:
    """True for DLTV's own bot check ("Checking your browser..." / "confirm you are human")."""
    if not html:
        return False
    if 'id="challenge-data"' in html or "id='challenge-data'" in html:
        return True
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = (m.group(1) if m else "").strip().lower()
    return any(t in title for t in _GATE_TITLES)


def _check_gate(html: str) -> None:
    if is_gate(html):
        raise ParseError("DLTV bot-check page, not content")


def _text(el: Tag | None, sep: str = " ") -> str:
    return el.get_text(sep, strip=True) if el is not None else ""


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    m = re.search(r"-?\d+", str(value).replace(",", "").replace("\xa0", ""))
    return int(m.group()) if m else None


def _float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _dt(value: Any) -> datetime | None:
    """DLTV time ("2026-12-01 18:11:19" or "2026-12-01T15:07:50.000000Z"), always UTC."""
    if not value:
        return None
    s = str(value).strip().replace("T", " ").rstrip("Z")
    s = s.split("+", 1)[0].split(".", 1)[0]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _image(url: str | None) -> str | None:
    """Absolute image URL, or None for DLTV's placeholder / empty images."""
    if not url or url.strip() in ("/", ""):
        return None
    if any(p in url for p in _PLACEHOLDER_IMAGES):
        return None
    return urljoin(BASE_URL + "/", url)


def _logo(el: Tag | None) -> str | None:
    if el is None:
        return None
    return _image(el.get("data-theme-light") or el.get("data-theme-dark"))


def _flag(el: Tag | None) -> str | None:
    if el is None:
        return None
    m = _FLAG_RE.search(el.get("data-theme-light") or el.get("data-theme-dark") or "")
    return m.group(1) if m else None


def _role(el: Tag | None) -> int | None:
    if el is None:
        return None
    for cls in el.get("class", []):
        m = re.fullmatch(r"role__bg-(\d)", cls)
        if m:
            return int(m.group(1))
    return None


def _modules(soup: BeautifulSoup) -> dict[str, list[Any]]:
    """All embedded ``script[data-js-module]`` JSON payloads, by module name."""
    out: dict[str, list[Any]] = {}
    for tag in soup.select("script[data-js-module]"):
        raw = tag.string or tag.get_text()
        if not raw or not raw.strip():
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            log.debug("unparseable %s module", tag.get("data-js-module"))
            continue
        out.setdefault(tag["data-js-module"], []).append(data)
    return out


def _module(soup: BeautifulSoup, name: str) -> Any:
    found = _modules(soup).get(name)
    return found[0] if found else None


def _ld_json(soup: BeautifulSoup, type_: str) -> dict | None:
    for tag in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(tag.string or "")
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == type_:
            return data
    return None


def _canonical(soup: BeautifulSoup) -> str | None:
    link = soup.select_one("link[rel=canonical]") or soup.select_one('meta[property="og:url"]')
    if link is None:
        return None
    return link.get("href") or link.get("content")


# --------------------------------------------------------------------------- listings


def parse_listing(html: str) -> list[ListedMatch]:
    """Rows of /matches (live + upcoming) or /results (finished), deduped by series id.

    Only rows inside ``section.matches__v2 .matches__v2-items`` count: the ad slider, the date
    calendar and the sidebars link other matches too. A ``.match__head`` (event, stage, format)
    is only printed when it changes, so it is carried forward within each container.
    """
    _check_gate(html)
    soup = _soup(html)
    containers = soup.select("section.matches__v2 div.matches__v2-items")
    if not containers and soup.select_one("section.matches__v2") is None:
        raise ParseError("not a DLTV matches/results page")
    out: list[ListedMatch] = []
    seen: set[int] = set()
    for container in containers:
        head: dict[str, str] = {"event": "", "event_slug": "", "stage": "", "format": ""}
        for row in container.find_all("div", class_="match", recursive=False):
            h = row.find("div", class_="match__head", recursive=False)
            if h is not None:
                head = _listing_head(h)
            try:
                item = _listing_row(row, head)
            except Exception as e:  # one odd row should not lose the page
                log.warning("skipping listing row: %s", e)
                continue
            if item is None or item.series_id in seen:
                continue
            seen.add(item.series_id)
            out.append(item)
    return out


def _listing_head(h: Tag) -> dict[str, str]:
    a = h.find("a", href=True)
    fmt = ""
    stage = ""
    for f in h.select(".match__head-format"):
        if "red" in f.get("class", []):
            stage = _text(f.find("span") or f)
        else:
            fmt = _text(f.find("span") or f).lower()
    return {
        "event": _text(h.select_one(".match__head-event span") or h.select_one(".match__head-event")),
        "event_slug": _last_path_part(a["href"]) if a else "",
        "stage": stage,
        "format": fmt,
    }


def _listing_row(row: Tag, head: dict[str, str]) -> ListedMatch | None:
    classes = row.get("class", [])
    live = "live" in classes
    if live:
        a = row.select_one(".live-match__details > a.live-match__link") or row.select_one(
            'a[href*="/matches/"]'
        )
    else:
        a = row.select_one(".match__body-details > a[href]") or row.select_one('a[href*="/matches/"]')
    href = a.get("href") if a else None
    sid = _int(row.get("data-series-id")) or (series_id_from_url(href) if href else None)
    if sid is None:
        return None
    url = href.split("#", 1)[0] if href else series_url(sid)
    url = urljoin(BASE_URL + "/", url)
    slug = _slug_from_series_url(url)

    event_slug = head.get("event_slug") or ""
    event = head.get("event") or ""
    if event_slug and slug and not slug.endswith(event_slug):
        log.debug("series %s slug %s does not end with event %s", sid, slug, event_slug)

    score1 = score2 = None
    live_map = None
    time = None
    if live:
        status = "live"
        names = [_text(t) for t in row.select(".live-match__team-title")]
        logos = [_logo(t) for t in row.select(".live-match__team-logo")]
        maps = [_int(_text(s.find("small"))) for s in row.select(".live-match__score-team")]
        if len(maps) == 2:
            score1, score2 = maps
        live_map = _int(_text(row.select_one(".live-match__score-map")))
    else:
        if "finished" in classes:
            status = "finished"
        else:
            status = "upcoming"
        names = [_text(s) for s in row.select(".match__body-details__team .team__title span")]
        logos = [_logo(i) for i in row.select(".match__body-details__team .team__image i")]
        stamp = row.get("data-matches-odd")
        if not stamp:
            src = row.select_one(".match__body-details [data-datetime-source]")
            stamp = src.get("data-datetime-source") if src else None
        time = _dt(stamp)  # upcoming: scheduled start; results: series END time
        scores = [_int(_text(s)) for s in row.select(".match__body-details__score .score strong")]
        if len(scores) == 2:
            score1, score2 = scores
            if status == "upcoming":
                status = "finished"
    names = (names + ["TBD", "TBD"])[:2]
    logos = (logos + [None, None])[:2]
    return ListedMatch(
        series_id=sid,
        url=url,
        slug=slug,
        team1=names[0] or "TBD",
        team2=names[1] or "TBD",
        event=event,
        event_slug=event_slug or "",
        status=status,
        format=head.get("format") or "",
        stage=head.get("stage") or "",
        time=time,
        score1=score1,
        score2=score2,
        team1_logo=logos[0],
        team2_logo=logos[1],
        live_map=live_map,
    )


def has_next_page(html: str) -> bool:
    """Results pages end with a "Go to <day>" button while older results exist."""
    return next_page_url(html) is not None


def next_page_url(html: str) -> str | None:
    """The older-results link (``/results/YYYY-MM-DD``). DLTV pages results by date, not ?page."""
    soup = _soup(html)
    a = soup.select_one('a.show__more[href*="/results/"]')
    return urljoin(BASE_URL + "/", a["href"]) if a and a.get("href") else None


# --------------------------------------------------------------------------- player history

_PLAYER_MATCHES_PATH = re.compile(r"/players/([^/?#]+)/matches/?$")
_PAGE_QUERY = re.compile(r"(?:^|[?&])page=(\d+)(?:&|$)")


def _page_number(href: str | None, slug: str) -> int | None:
    """N from ``https://dltv.org/players/<slug>/matches?page=N`` of the same player, else None."""
    if not href:
        return None
    u = urlparse(urljoin(BASE_URL + "/", href))
    m = _PLAYER_MATCHES_PATH.search(u.path)
    if u.netloc != urlparse(BASE_URL).netloc or not m or m.group(1) != slug:
        return None
    q = _PAGE_QUERY.search(u.query)
    return int(q.group(1)) if q else 1


def parse_player_matches(html: str) -> PlayerMatchesPage:
    """One page of ``dltv.org/players/<slug>/matches``: the series the player played, newest first.

    Only rows of the ``div.table.head__to-head`` table count: the sidebars carry other
    ``data-datetime-source`` times (news, a birth date). Each row's first cell holds the series
    START time. Live / upcoming rows can head page 1; the caller keeps the ones in the past.
    The player's own page without the table (no series at all: a debutant, or past the last page)
    is an empty last page. Raises ParseError on anything that is not a player's match history
    (bot gate, team page, ...).
    """
    _check_gate(html)
    soup = _soup(html)
    canonical = _canonical(soup) or ""
    m = _PLAYER_MATCHES_PATH.search(urlparse(canonical).path) if canonical else None
    table = soup.select_one("div.table.head__to-head")
    if table is None and m is not None and soup.select_one("section.profile__card") is not None \
            and soup.select_one("form.jsFiltersForm") is not None:
        # The player's own match-history page with no table: no series on this page at all (a
        # debutant's page 1, or a page past the end). Not an error: an empty, last page.
        q = _PAGE_QUERY.search(urlparse(canonical).query)
        page = int(q.group(1)) if q else 1
        return PlayerMatchesPage(slug=m.group(1), page=page, rows=(), next_page=None, last_page=None)
    if table is None or (canonical and m is None):
        raise ParseError("not a DLTV player match-history page")
    slug = m.group(1) if m else ""
    rows: list[PlayerMatch] = []
    seen: set[int] = set()
    for row in table.select(".table__body .table__body-row"):
        link = row.select_one('a[href*="/matches/"]')
        sid = series_id_from_url(link.get("href")) if link is not None else None
        if sid is None or sid in seen:
            continue
        seen.add(sid)
        when = row.select_one(".cell__num[data-datetime-source]")
        names = [_text(n) for n in row.select(".match .team .cell__name")]
        event = row.select_one(".cell__two-lines") or row.select_one(".cell__text")
        rows.append(PlayerMatch(
            series_id=sid,
            url=urljoin(BASE_URL + "/", link["href"].split("#", 1)[0]),
            started_at=_dt(when.get("data-datetime-source")) if when is not None else None,
            team1=names[0] if names else "",
            team2=names[1] if len(names) > 1 else "",
            event=_text(event),
        ))
    current = soup.select_one('ul.pagination li[aria-current="page"]')
    page = _int(_text(current)) if current is not None else None
    page = page or 1
    nxt = soup.select_one('ul.pagination a[rel="next"]')
    next_page = _page_number(nxt.get("href"), slug) if nxt is not None and slug else None
    if next_page is not None and next_page <= page:
        next_page = None  # never walk backwards or in a loop
    numbers = [_page_number(a.get("href"), slug) for a in soup.select('ul.pagination a[href*="matches?page="]')]
    numbers = [n for n in numbers if n is not None] + [page]
    return PlayerMatchesPage(slug=slug, page=page, rows=tuple(rows), next_page=next_page,
                             last_page=max(numbers))


# --------------------------------------------------------------------------- heroes


def parse_heroes(html: str) -> Heroes:
    """Hero names from whatever hero table the page embeds.

    The event page's ``event-formats`` module has DLTV id + steam id; the listing's ``matches``
    module is keyed by STEAM id (not DLTV id); match pages name the picked heroes by DLTV id.
    """
    soup = _soup(html)
    heroes = Heroes()
    mods = _modules(soup)
    for data in mods.get("event-formats", []):
        for h in (data or {}).get("heroes") or []:
            _add_hero(heroes, h.get("id"), h.get("steam_id"), h.get("title"))
    for data in mods.get("matches", []):
        table = (data or {}).get("heroes") or {}
        items = table.items() if isinstance(table, dict) else enumerate(table)
        for key, h in items:
            if isinstance(h, dict):
                _add_hero(heroes, h.get("id"), h.get("steam_id") or _int(key), h.get("title"))
    for data in mods.get("match-page", []):
        for m in ((data or {}).get("series_item") or {}).get("maps") or []:
            for r in m.get("map_results") or []:
                h = r.get("hero") or {}
                _add_hero(heroes, h.get("id"), h.get("steam_id"), h.get("title"))
    return heroes


def _add_hero(heroes: Heroes, dltv_id: Any, steam_id: Any, title: Any) -> None:
    if not title:
        return
    if _int(dltv_id) is not None:
        heroes.by_dltv_id.setdefault(int(_int(dltv_id)), str(title))
    if _int(steam_id) is not None:
        heroes.by_steam_id.setdefault(int(_int(steam_id)), str(title))


# --------------------------------------------------------------------------- series


def parse_series(html: str, url: str | None = None, heroes: Heroes | None = None) -> Series:
    """A /matches/<id> page. JSON (``match-page``) first, HTML for what the JSON lacks."""
    _check_gate(html)
    soup = _soup(html)
    mods = _modules(soup)
    page = (mods.get("match-page") or [None])[0]
    si = (page or {}).get("series_item") if isinstance(page, dict) else None
    canonical = _canonical(soup)
    if not si and not soup.select_one(".match__page-title"):
        raise ParseError("not a DLTV match page")
    meta = (mods.get("match-page-3") or [{}])[0] or {}
    if not si:
        return _series_from_html(soup, url or canonical, meta)

    sid = _int(si.get("id")) or series_id_from_url(url or canonical or "")
    slug = si.get("slug") or _slug_from_series_url(canonical or url)
    page_url = series_url(sid, slug) if slug else (canonical or url or series_url(sid))

    title_teams = soup.select(".match__page-title__content > .team")
    team1 = _team_json(si.get("first_team"), si.get("first_team_id"), title_teams[0] if title_teams else None)
    team2 = _team_json(
        si.get("second_team"), si.get("second_team_id"), title_teams[1] if len(title_teams) > 1 else None
    )

    status = _series_status(si, meta, soup)
    best_of = None
    m = re.search(r"Best of (\d+)", _text(soup.select_one(".match__page-title .score__format")))
    if m:
        best_of = int(m.group(1))
    elif _int(si.get("type")):
        best_of = _int(si.get("type"))

    hero_names = _hero_lookup(si, heroes)
    blocks = {b.get("id"): b for b in soup.select("div.map__finished-v2")}
    finished_charts = {_int(d.get("map_id")): d for d in mods.get("map-finished") or [] if isinstance(d, dict)}
    games: list[Game] = []
    played = [m for m in si.get("maps") or [] if _int(m.get("status")) == 1]
    for n, m in enumerate(played, 1):
        try:
            game = _game(m, n, team1.team_id, blocks.get(f"n_map_{m.get('id')}"), hero_names)
        except Exception as e:  # keep the rest of the series
            log.warning("series %s map %s: %s", sid, m.get("id"), e)
            continue
        try:
            early = early_game(m, finished_charts.get(game.map_id))
        except Exception as e:  # the early-game numbers are optional
            log.warning("series %s map %s early game: %s", sid, m.get("id"), e)
            early = (None, None, None)
        games.append(replace(game, radiant_gold_lead_10=early[0], radiant_kills_10=early[1],
                             dire_kills_10=early[2]))

    score1, score2 = _html_score(soup)
    if (score1 is None or (status == "finished" and score1 + (score2 or 0) == 0)) and games:
        score1 = sum(1 for g in games if g.winner_team_id is not None and g.winner_team_id == team1.team_id)
        score2 = sum(1 for g in games if g.winner_team_id is not None and g.winner_team_id == team2.team_id)

    return Series(
        series_id=sid,
        url=page_url,
        slug=slug or "",
        status=status,
        best_of=best_of,
        team1=team1,
        team2=team2,
        score1=score1,
        score2=score2,
        event=_event_ref(si),
        started_at=_dt(si.get("started_at")),
        ended_at=_dt(si.get("ended_at")),
        players=tuple(_series_players(si)),
        games=tuple(games),
        odds=tuple(_odds(si.get("bets") or [], meta.get("odds_types") or {})),
    )


def _series_status(si: dict, meta: dict, soup: BeautifulSoup) -> str:
    if meta.get("series_is_live"):
        return "live"
    if meta.get("series_is_finished"):
        return "finished"
    code = _int(si.get("status"))
    if code in _STATUS_CODES:
        return _STATUS_CODES[code]
    return _status_from_text(_text(soup.select_one(".match__page-title .score__finished")))


def _status_from_text(text: str) -> str:
    t = text.lower()
    if "finish" in t:
        return "finished"
    if "live" in t:
        return "live"
    return "upcoming"


def _html_score(soup: BeautifulSoup) -> tuple[int | None, int | None]:
    spans = soup.select(".match__page-title .score__scores > span")
    if len(spans) == 2:
        return _int(_text(spans[0])), _int(_text(spans[1]))
    return None, None


def _team_json(t: dict | None, team_id: Any, title: Tag | None) -> Team:
    t = t or {}
    a = title.select_one("a.team__stats-name") if title is not None else None
    tid = _int(t.get("id")) or _int(team_id) or None
    name = t.get("title") or _text(a) or "TBD"
    return Team(
        team_id=tid,
        name=name,
        slug=t.get("slug") or (_last_path_part(a.get("href")) if a else None),
        tag=t.get("tag") or None,
        country=((t.get("country") or {}).get("code") if isinstance(t.get("country"), dict) else None),
        logo=_image(t.get("image")) or (_logo(title.select_one("a.team__logo")) if title is not None else None),
    )


def _event_ref(si: dict) -> EventRef:
    ev = si.get("event") or {}
    ef = si.get("event_format") or {}
    stage = ((ef.get("format") or {}).get("title")) or None
    parts: list[str] = []
    for p in (ef.get("title"), (si.get("format_option") or {}).get("title")):
        if p and p not in parts and p != stage:
            parts.append(p)
    steam_ids = [i for i in (_int(x) for x in ev.get("steam_ids") or []) if i]
    return EventRef(
        event_id=_int(ev.get("id")) or _int(si.get("event_id")),
        name=ev.get("title") or "",
        slug=ev.get("slug"),
        tier=_int(ev.get("tier")),
        stage=stage,
        group=" / ".join(parts) or None,
        league_id=steam_ids[0] if steam_ids else None,
        league_ids=tuple(dict.fromkeys(steam_ids)),
    )


def _player_json(p: dict, team_id: Any, role: Any = None) -> Player:
    country = p.get("country")
    return Player(
        player_id=_int(p.get("id")),
        nickname=p.get("title") or "",
        slug=p.get("slug"),
        team_id=_int(team_id) if team_id is not None else _int(p.get("team_id")),
        role=_int(role) if role is not None else _int(p.get("role")),
        steam_id=_int(p.get("steam_id")) or None,
        full_name=p.get("full_name") or None,
        country=country.get("code") if isinstance(country, dict) else None,
        stand_in=bool(p.get("is_stand_in")),
    )


def _series_players(si: dict) -> list[Player]:
    """Who played the series; before it starts DLTV only has the teams' current rosters."""
    out: list[Player] = []
    for sp in si.get("series_players") or []:
        p = dict(sp.get("player") or {})
        p.setdefault("id", sp.get("player_id"))
        out.append(_player_json(p, sp.get("team_id"), sp.get("role")))
    if out:
        return out
    for key in ("first_team", "second_team"):
        team = si.get(key) or {}
        for p in team.get("players") or []:
            out.append(_player_json(p, team.get("id")))
    return out


def _hero_lookup(si: dict, heroes: Heroes | None) -> dict[int, str]:
    """DLTV hero id -> name: the caller's table, then hero objects in this page's own JSON."""
    names: dict[int, str] = dict(heroes.by_dltv_id) if heroes else {}

    def walk(o: Any) -> None:
        if isinstance(o, dict):
            if "facets" in o and "title" in o and _int(o.get("id")) is not None:
                names.setdefault(int(o["id"]), o["title"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    for m in si.get("maps") or []:
        walk(m.get("map_results") or [])
    return names


def _game(m: dict, number: int, first_team_id: int | None, block: Tag | None, hero_names: dict[int, str]) -> Game:
    rad, dire = _int(m.get("radiant_team_id")), _int(m.get("dire_team_id"))
    side_team = {"radiant": rad, "dire": dire}
    winner = side_team.get(m.get("winner") or "")
    players = tuple(_game_player(r) for r in m.get("map_results") or [])

    # ban names: the HTML ban groups are (first team, second team), each in draft order
    html_bans: dict[str, list[str | None]] = {}
    if block is not None:
        groups = block.select(".map__finished-v2__bans > .heroes")
        first_side = "radiant" if rad is not None and rad == first_team_id else "dire"
        second_side = "dire" if first_side == "radiant" else "radiant"
        for side, g in zip((first_side, second_side), groups):
            html_bans[side] = [b.get("data-tippy-content") or None for b in g.select(".ban")]
    pick_names = {
        _int(r.get("pick_order")): (r.get("hero") or {}).get("title") for r in m.get("map_results") or []
    }

    draft: list[DraftAction] = []
    for side in ("radiant", "dire"):
        for action in ("pick", "ban"):
            entries = sorted(m.get(f"{side}_{action}s") or [], key=lambda e: _int(e.get("order")) or 0)
            for i, e in enumerate(entries):
                hid = _int(e.get("hero_id"))
                order = _int(e.get("order")) or 0
                name = hero_names.get(hid) if hid is not None else None
                if name is None and action == "pick":
                    name = pick_names.get(order)
                if name is None and action == "ban":
                    side_names = html_bans.get(side) or []
                    name = side_names[i] if i < len(side_names) else None
                draft.append(DraftAction(order, side_team[side], side, action, name, hid))
    draft.sort(key=lambda d: d.order)

    return Game(
        number=number,
        map_id=int(m["id"]),
        steam_match_id=_int(m.get("steam_id")) or None,
        radiant_team_id=rad,
        dire_team_id=dire,
        winner_team_id=winner,
        radiant_kills=_int(m.get("radiant_score")),
        dire_kills=_int(m.get("dire_score")),
        duration_seconds=_int(m.get("duration")),
        started_at=_dt(m.get("started_at")),
        first_blood_team_id=side_team.get(m.get("fb") or ""),
        mvp_player_id=_int(m.get("mvp_player_id")) or None,
        players=players,
        draft=tuple(draft),
    )


# --------------------------------------------------------------------------- early game

EARLY_GAME_SECONDS = 600       # 10:00 of the game clock
EARLY_GAME_MIN_SECONDS = 540   # the last chart point at or before 10:00 must be at 9:00 or later


def _clock_seconds(label: Any) -> int | None:
    """A chart label of the game clock ("m:ss", "h:mm:ss", "-0:30") in seconds; None when odd."""
    if isinstance(label, bool):
        return None
    if isinstance(label, (int, float)):
        return int(label)
    text = str(label or "").strip()
    m = re.fullmatch(r"(-)?(\d+)(?::(\d{1,2}))?(?::(\d{1,2}))?", text)
    if not m:
        return None
    parts = [int(p) for p in m.group(2, 3, 4) if p is not None]
    seconds = 0
    for p in parts:
        seconds = seconds * 60 + p
    return -seconds if m.group(1) else seconds


def _chart_series(charts: Any, kind: str) -> list[tuple[Any, Any]] | None:
    """(label, value) pairs of one ``series_item.maps[].map_charts`` entry, or None."""
    if not isinstance(charts, list):
        return None
    for c in charts:
        if isinstance(c, dict) and c.get("type") == kind:
            data = c.get("data")
            if isinstance(data, dict) and data:
                return list(data.items())
            if isinstance(data, list) and data:
                return [tuple(x) for x in data if isinstance(x, (list, tuple)) and len(x) == 2]
    return None


def _module_series(finished: dict | None) -> tuple[list | None, list | None]:
    """(gold, kills) pairs from a ``map-finished`` module: gold_labels / gold_values and
    kills_radiant / kills_dire, all on the same labels."""
    if not isinstance(finished, dict):
        return None, None
    labels = finished.get("gold_labels")
    if not isinstance(labels, list) or not labels:
        return None, None
    gold = kills = None
    values = finished.get("gold_values")
    if isinstance(values, list) and len(values) == len(labels):
        gold = list(zip(labels, values))
    kr, kd = finished.get("kills_radiant"), finished.get("kills_dire")
    if isinstance(kr, list) and isinstance(kd, list) and len(kr) == len(kd) == len(labels):
        kills = [(t, {"r": r, "d": d}) for t, r, d in zip(labels, kr, kd)]
    return gold, kills


def _window(pairs: list[tuple[Any, Any]] | None) -> list[tuple[int, Any]] | None:
    """Points at or before 10:00, in clock order; None unless the last one is at 9:00 or later.
    Labels that are not a clock time make the chart unusable (None)."""
    if not pairs:
        return None
    points = []
    for label, value in pairs:
        t = _clock_seconds(label)
        if t is None:
            return None
        points.append((t, value))
    points = sorted((p for p in points if p[0] <= EARLY_GAME_SECONDS), key=lambda p: p[0])
    if not points or points[-1][0] < EARLY_GAME_MIN_SECONDS:
        return None
    return points


def early_game(m: dict, finished: dict | None = None) -> tuple[int | None, int | None, int | None]:
    """(radiant_gold_lead_10, radiant_kills_10, dire_kills_10) of one played map.

    DLTV's ``map_charts`` (fallback: the ``map-finished`` module) put game-clock labels on
    ``gold`` = radiant minus dire net worth (positive = radiant ahead) and ``kills`` =
    ``{"r": n, "d": n}`` kills in the interval since the previous point (the "0:00" point holds
    kills before the horn). The gold lead is the value at the last point at or before 10:00 and
    the kills are summed over the points at or before 10:00 - each only when that last point is at
    9:00 or later, so a chart with a gap (or a game shorter than 9 minutes) gives None. The kills
    are therefore kills by that point, not at 10:00 exactly: kills after it and DLTV's ~10-25 s
    lag on kill points make them 0-2 lower per side than OpenDota's count at 600 s."""
    mod_gold, mod_kills = _module_series(finished)
    charts = m.get("map_charts")
    gold = _window(_chart_series(charts, "gold")) or _window(mod_gold)
    kills = _window(_chart_series(charts, "kills")) or _window(mod_kills)

    lead = _int(gold[-1][1]) if gold else None
    radiant = dire = None
    if kills:
        r_values = [_int((v or {}).get("r")) if isinstance(v, dict) else None for _, v in kills]
        d_values = [_int((v or {}).get("d")) if isinstance(v, dict) else None for _, v in kills]
        if None not in r_values and None not in d_values:
            radiant, dire = sum(r_values), sum(d_values)
    return lead, radiant, dire


def _game_player(r: dict) -> GamePlayer:
    p = r.get("player") or {}
    hero = r.get("hero") or {}
    neutral = r.get("neutral_item") or {}
    return GamePlayer(
        player_id=_int(p.get("id")),
        nickname=p.get("title") or "",
        slug=p.get("slug"),
        team_id=_int(r.get("team_id")),
        hero=hero.get("title") or "",
        hero_id=_int(hero.get("id")),
        role=_int(r.get("role")),
        level=_int(r.get("level")),
        kills=_int(r.get("kills")),
        deaths=_int(r.get("deaths")),
        assists=_int(r.get("assists")),
        net_worth=_int(r.get("gold_total")),
        last_hits=_int(r.get("last_hits")),
        denies=_int(r.get("denied_hits")),
        gpm=_int(r.get("gpm")),
        xpm=_int(r.get("xpm")),
        damage=_int(r.get("damage_total")),
        heal=_int(r.get("heal_total")),
        kill_participation=_float(r.get("kill_rate")),
        items=tuple(i.get("title") for i in r.get("items") or [] if i and i.get("title")),
        backpack=tuple(i.get("title") for i in r.get("backpack") or [] if i and i.get("title")),
        neutral_item=neutral.get("title") if isinstance(neutral, dict) else None,
        scepter=bool(_int(r.get("aghanims_scepter"))),
        shard=bool(_int(r.get("aghanims_shard"))),
    )


def _odds(bets: Iterable[dict], types: dict) -> list[Odds]:
    """Bookmaker odds; drops DLTV's placeholder rows (decimal odds must be above 1.0)."""
    out: list[Odds] = []
    for b in bets:
        o1, o2 = _float(b.get("first_team_odds")), _float(b.get("second_team_odds"))
        o1 = o1 if o1 and o1 > 1.0 else None
        o2 = o2 if o2 and o2 > 1.0 else None
        if o1 is None and o2 is None:
            continue
        draw = _float(b.get("draw_odds"))
        code = _int(b.get("map"))
        platform = _int(b.get("betting_platform_id"))
        if code is None or platform is None:
            continue
        out.append(
            Odds(
                platform_id=platform,
                market_code=code,
                market=((types.get(str(code)) or {}).get("title")) or None,
                odds1=o1,
                odds2=o2,
                draw=draw if draw and draw > 1.0 else None,
            )
        )
    return out


def _series_from_html(soup: BeautifulSoup, url: str | None, meta: dict) -> Series:
    """Header-level fallback for a match page whose JSON is missing (no games or odds)."""
    sid = _int(meta.get("series_id")) or series_id_from_url(url or "")
    if sid is None:
        raise ParseError("match page without a series id")
    teams = soup.select(".match__page-title__content > .team")
    parsed = [_team_json(None, None, t) for t in teams[:2]]
    while len(parsed) < 2:
        parsed.append(Team(None, "TBD"))
    s1, s2 = _html_score(soup)
    m = re.search(r"Best of (\d+)", _text(soup.select_one(".match__page-title .score__format")))
    ev_a = soup.select_one("section.event__title > a")
    stamp = soup.select_one(".match__page-title .score__date [data-datetime-source]")
    if meta.get("series_is_live"):
        status = "live"
    elif meta.get("series_is_finished"):
        status = "finished"
    else:
        status = _status_from_text(_text(soup.select_one(".match__page-title .score__finished")))
    return Series(
        series_id=sid,
        url=url or series_url(sid),
        slug=_slug_from_series_url(url),
        status=status,
        best_of=int(m.group(1)) if m else None,
        team1=parsed[0],
        team2=parsed[1],
        score1=s1,
        score2=s2,
        event=EventRef(
            None,
            _text(ev_a),
            _last_path_part(ev_a.get("href")) if ev_a else None,
            stage=_text(soup.select_one("section.event__title .event__title-dates")) or None,
        ),
        started_at=_dt(stamp.get("data-datetime-source")) if stamp else None,
        ended_at=None,
    )


# --------------------------------------------------------------------------- event / team / ranking


def _tier_code(text: str) -> int | None:
    m = re.match(r"\s*([SABC])\b", text or "", re.I)
    if not m:
        return None
    code = _TIER_CODES[m.group(1).upper()]
    return code + 1 if "qual" in text.lower() else code


def _date(value: Any) -> date | None:
    d = _dt(value)
    return d.date() if d else None


def parse_event(html: str) -> EventPage:
    _check_gate(html)
    soup = _soup(html)
    title = soup.select_one("section.event__title h1")
    ld = _ld_json(soup, "SportsEvent") or {}
    event_id = None
    for name in ("event-formats", "event-streams", "event-polymarket"):
        data = _module(soup, name)
        if isinstance(data, dict) and _int(data.get("event_id")):
            event_id = _int(data.get("event_id"))
            break
    # Match pages carry a SportsEvent ld+json too, so it alone does not make an event page.
    if title is None and event_id is None:
        raise ParseError("not a DLTV event page")
    slug = _last_path_part(_canonical(soup) or ld.get("url")) or ""

    overview: dict[str, str] = {}
    for item in soup.select("section.event__overview .event__overview-block__details .item"):
        overview[_text(item.select_one(".item__title"))] = _text(item.select_one(".item__text"))

    teams: list[Team] = []
    seen_slugs: set[str] = set()
    for t in soup.select("section.event__participants div.event__participants-teams__team"):
        a = t.select_one("a.title")
        if a is None:
            continue
        slug_t = _last_path_part(a.get("href"))
        if slug_t in seen_slugs:
            continue
        seen_slugs.add(slug_t)
        teams.append(Team(None, _text(a), slug_t, logo=_logo(t.select_one(".logo"))))

    ids: list[int] = []
    for sel in (
        "section.matches__scores a.table__body-row",
        "section.group__stage .swiss__match",
        "section.playoffs .col__serie > a[data-match-popup]",
    ):
        for a in soup.select(sel):
            sid = _int(a.get("data-match-popup")) or series_id_from_url(a.get("href") or "")
            if sid and sid not in ids:
                ids.append(sid)

    prize = overview.get("Prize pool", "")
    return EventPage(
        event_id=event_id,
        name=ld.get("name") or _text(title),
        slug=slug,
        tier=_tier_code(overview.get("Event tier", "")),
        start_date=_date(ld.get("startDate")),
        end_date=_date(ld.get("endDate")),
        prize_pool_usd=_int(prize) if "$" in prize else None,
        location=overview.get("Country") or None,
        teams=tuple(teams),
        series_ids=tuple(ids),
    )


def parse_team(html: str) -> TeamPage:
    _check_gate(html)
    soup = _soup(html)
    meta = _module(soup, "team-page") or {}
    h1 = soup.select_one(".profile__v2-right__title h1")
    if h1 is None and not meta:
        raise ParseError("not a DLTV team page")
    team_id = _int(meta.get("id")) if isinstance(meta, dict) else None
    slug = (meta.get("slug") if isinstance(meta, dict) else None) or _last_path_part(_canonical(soup))
    country = soup.select_one(".profile__v2-right__title .country span[data-theme-light]")
    team = Team(
        team_id=team_id,
        name=_text(h1) or ((_ld_json(soup, "SportsTeam") or {}).get("name") or ""),
        slug=slug,
        country=_flag(country) or _text(soup.select_one(".profile__v2-right__title .country")) or None,
        logo=_logo(soup.select_one(".profile__v2-left__image span[data-theme-light]")),
    )

    # current members from the roster history JSON (the player object only rides on the
    # first entry per player id), joined to the visible squad by slug
    history = (_module(soup, "team-page-2") or {}).get("teams_players") or []
    by_id: dict[int, dict] = {}
    for e in history:
        if e.get("player") and _int(e.get("player_id")) is not None:
            by_id.setdefault(int(e["player_id"]), e["player"])
    by_slug = {p.get("slug"): p for p in by_id.values() if p.get("slug")}

    roster: list[Player] = []
    for a in soup.select("section.squad .squad__box.mobile-none a.squad__box-item"):
        if a.select_one(".coach") is not None:
            continue  # the model has no coach slot
        pslug = _last_path_part(a.get("href"))
        nick_el = a.select_one(".name span")
        names = a.select(".name > div")
        js = by_slug.get(pslug) or {}
        roster.append(
            Player(
                player_id=_int(js.get("id")),
                nickname=_text(nick_el) or js.get("title") or "",
                slug=pslug,
                team_id=team_id,
                role=_role(a.select_one(".role__item")) or _int(js.get("role")),
                steam_id=_int(js.get("steam_id")) or None,
                full_name=(_text(names[-1]) if len(names) > 1 else None) or js.get("full_name") or None,
                country=_flag(a.select_one(".name .flag")),
                stand_in=bool(js.get("is_stand_in")),
            )
        )

    recent: list[int] = []
    rows = soup.select("section.stats__overview .stats__overview-tables__maps a.table__body-row")
    actives = soup.select("section.active__players")
    if actives:
        rows += actives[0].select(".table__body > .table__body-row a.match")
    for a in rows:
        sid = series_id_from_url(a.get("href") or "")
        if sid and sid not in recent:
            recent.append(sid)
    return TeamPage(team=team, roster=tuple(roster), recent_series_ids=tuple(recent))


def parse_ranking(html: str) -> list[RankedTeam]:
    _check_gate(html)
    soup = _soup(html)
    section = soup.select_one("section.ranking__list")
    if section is None:
        raise ParseError("not a DLTV ranking page")
    out: list[RankedTeam] = []
    for item in section.select(".ranking__list-case > .ranking__list-case__item"):
        rank = _int(_text(item.select_one(".item__info-num")))
        a = item.select_one("a.item__info-team__name")
        if rank is None or a is None:
            continue
        out.append(
            RankedTeam(
                rank=rank,
                name=_text(a.select_one(".name")),
                slug=_last_path_part(a.get("href")),
                points=_int(_text(a.select_one(".points"))),
            )
        )
    return out
