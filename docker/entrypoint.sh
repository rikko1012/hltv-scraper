#!/bin/sh
# `docker run image watch ...` runs the scraper; a full command (Railway's start command,
# `sh -c ...`) runs as given.
case "$1" in
  ""|-*) exec hltv-scraper "$@" ;;
  *) if hltv-scraper "$1" --help >/dev/null 2>&1; then exec hltv-scraper "$@"; else exec "$@"; fi ;;
esac
