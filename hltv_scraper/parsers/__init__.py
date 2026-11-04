from .events import parse_events
from .fantasy import parse_fantasy

# Bump whenever a parser change alters extracted data: stored matches with an
# older version are re-extracted from the raw page archive on the next update.
PARSER_VERSION = 7  # 3: forfeited maps recorded; 4: map order + map-stats ids; 5: team countries; 6: LAN / online; 7: vetoes + starting sides

from .economy import parse_economy
from .mapstats import MAPSTATS_VERSIONS, parse_mapstats, parse_mapstats_detail
from .mapchances import MapChancesParseError, parse_map_chances
from .match import MatchParseError, parse_match
from .rankings import parse_rankings
from .results import parse_results
from .upcoming import parse_upcoming

__all__ = ["MAPSTATS_VERSIONS", "PARSER_VERSION", "MapChancesParseError", "MatchParseError", "parse_economy", "parse_events", "parse_fantasy", "parse_map_chances", "parse_mapstats", "parse_mapstats_detail", "parse_match", "parse_rankings", "parse_results", "parse_upcoming"]
