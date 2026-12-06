# backfill

- result: failure
- started: 2026-10-13T04:09:33Z
- trigger: workflow_dispatch
- commit: d83c3c8241303ae5435e673873dded2f22afbf12
- run: https://github.com/rikko1012/hltv-scraper/actions/runs/38345094241

## Jobs
- list: success
- scrape (0/3): success
- scrape (2/3): success
- scrape (1/3): success
- check: failure (failed step: Health check)

## Failed step log (last 250 lines)

```
check	Health check	﻿2026-10-13T04:20:37.9309084Z ##[group]Run hltv-scraper check --markdown health.md
^[[36;1mhltv-scraper check --markdown health.md^[[0m
shell: /usr/bin/bash -e {0}
env:
  HLTV_DB_DSN: ***
  CITO_API_KEY: ***
  FLARESOLVERR_URL: http://localhost:8191/v1
  GH_TOKEN: ***
  pythonLocation: /opt/hostedtoolcache/Python/3.12.15/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.15/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.15/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.15/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.15/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.15/x64/lib
##[endgroup]
04:20:44 INFO ok    stale_results                     0  newest stored match is more than 3 days old - is the scheduled update running?
04:20:44 INFO ok    stale_rankings                    0  newest rankings snapshot is more than 8 days old
04:20:44 INFO ok    matches_without_stats             0  stored matches with map scores but no player statistics
04:20:44 INFO ok    matches_without_series_score      0  stored matches without a series score for both teams
04:20:44 INFO ok    gave_up                           0  matches that failed on every attempt (see `hltv-scraper queue --show-failed`)
04:20:44 INFO ok    retrying                          0  matches failing and waiting for another attempt
04:20:44 WARNING warn  stats_overdue                     2  finished matches whose statistics are still not published after 6 hours
04:20:44 ERROR error rating_outliers                   1  player rows with an impossible rating (below 0 or above 10)
04:20:44 INFO ok    kast_outliers                     0  player rows with KAST outside 0-100 % (eKAST: 0-150 %)
04:20:44 ERROR error data_errors                       1  stored matches with open error-level data issues (see data_issues)
04:20:44 WARNING warn  data_warnings                    92  stored matches with warnings (see data_issues)
04:20:44 INFO ok    outdated_parse                    0  matches extracted with an older parser version (fixed by `reparse`)
04:20:44 INFO ok    fallback_data                     0  matches stored from the failsafe API, waiting to be replaced by HLTV data
04:20:44 INFO ok    database_size                     0  database above the archive limit (12 GB): new map pages are no longer archived - raise the disk size on Render, then HLTV_ARCHIVE_LIMIT_GB
04:20:44 INFO ok    stale_upcoming                    0  upcoming schedule is more than a day old
##[error]Process completed with exit code 1.
```
