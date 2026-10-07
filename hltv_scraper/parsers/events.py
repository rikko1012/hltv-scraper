"""Parser for https://www.hltv.org/events (ongoing and upcoming events, LAN or online).

HLTV labels each event:

- ongoing events (``a.ongoing-event``): a ``.lan-marker`` reading "LAN"; no marker = online;
- upcoming big events (``a.big-event``): a ``.big-event-location`` ("Bucharest, Romania" = LAN,
  "... (Online)" = online);
- upcoming small events (``a.small-event``): a type cell "Local LAN" / "Intl. LAN" / "Online" and a
  location like "Europe (Online)".
"""

from __future__ import annotations

import re

from ..models import Event
from .common import make_soup, text

_ID = re.compile(r"/events/(\d+)/")
_TYPE_CELL = re.compile(r"^(local lan|intl\. lan|lan|online)$")


def _event_id(href: str | None) -> int | None:
    m = _ID.search(href or "")
    return int(m.group(1)) if m else None


def parse_events(html: str) -> list[Event]:
    soup = make_soup(html)
    events: dict[int, Event] = {}

    for a in soup.select("a.ongoing-event"):
        eid = _event_id(a.get("href"))
        name = text(a.select_one(".event-name-small .text-ellipsis")) or text(a.select_one(".text-ellipsis"))
        if eid is None or not name:
            continue
        events.setdefault(eid, Event(eid, name, a.select_one(".lan-marker") is not None, ""))

    for a in soup.select("a.big-event"):
        eid = _event_id(a.get("href"))
        name = text(a.select_one(".big-event-name"))
        if eid is None or not name:
            continue
        loc = text(a.select_one(".big-event-location"))
        lan = None if not loc else "online" not in loc.lower()
        events.setdefault(eid, Event(eid, name, lan, loc))

    for a in soup.select("a.small-event"):
        eid = _event_id(a.get("href"))
        name = text(a.select_one(".text-ellipsis"))
        if eid is None or not name:
            continue
        kinds = [text(td).lower() for td in a.select("td") if _TYPE_CELL.match(text(td).lower())]
        lan = None if not kinds else "lan" in kinds[0]
        loc = text(a.select_one(".smallCountry, .col-desc"))
        events.setdefault(eid, Event(eid, name, lan, loc))

    return list(events.values())
