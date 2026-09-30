from .fantasy import parse_fantasy

# Bump whenever a parser change alters extracted data: stored matches with an
# older version are re-extracted from the raw page archive on the next update.
PARSER_VERSION = 3  # 3: forfeited maps recorded

from .match import MatchParseError, parse_match
from .rankings import parse_rankings
from .results import parse_results
from .upcoming import parse_upcoming

__all__ = ["PARSER_VERSION", "MatchParseError", "parse_fantasy", "parse_match", "parse_rankings", "parse_results", "parse_upcoming"]
