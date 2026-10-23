from .events import parse_events
from .fantasy import parse_fantasy

# Bump whenever a parser change alters extracted data: stored matches with an
# older version are re-extracted from the raw page archive on the next update.
PARSER_VERSION = 7  # 3: forfeited maps recorded; 4: map order + map-stats ids; 5: team countries; 6: LAN / online; 7: vetoes + starting sides

from .economy import ECONOMY_VERSION, parse_economy
from .mapstats import MAPSTATS_VERSION, parse_mapstats, parse_mapstats_detail, parse_rounds
from .match import MatchParseError, parse_match
from .rankings import parse_rankings
from .results import parse_results
from .upcoming import parse_upcoming

__all__ = ["ECONOMY_VERSION", "MAPSTATS_VERSION", "PARSER_VERSION", "MatchParseError", "parse_economy", "parse_events", "parse_fantasy", "parse_mapstats", "parse_mapstats_detail", "parse_match", "parse_rounds", "parse_rankings", "parse_results", "parse_upcoming"]


def mapstats_version(kind: str) -> int:
    """The parser version of one kind of map-stats page (overview: MAPSTATS_VERSION, economy:
    ECONOMY_VERSION), read when called so a bump (or a test's monkeypatch) takes effect at once."""
    import sys

    module = sys.modules[__name__]
    return module.MAPSTATS_VERSION if kind == "overview" else module.ECONOMY_VERSION
