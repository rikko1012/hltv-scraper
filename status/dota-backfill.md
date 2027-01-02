# dota-backfill

- result: failure
- started: 2027-01-02T07:07:15Z
- trigger: schedule
- commit: 94b2c1c7d287718a065a63f54ae4d0effbbd2b41
- run: https://github.com/rikko1012/hltv-scraper/actions/runs/53264136503

## Jobs
- backfill (0): failure (failed step: Backfill)
- backfill (1): failure (failed step: Backfill)
- backfill (2): failure (failed step: Backfill)
- backfill (3): failure (failed step: Backfill)
- report: failure (failed step: Backfill status)

## Failed step log (last 250 lines)

```
^[[36;1mcase "$minutes" in ''|*[!0-9]*) echo "::error::max_minutes must be a whole number"; exit 1 ;; esac^[[0m
^[[36;1m[ "$minutes" -le 300 ] || minutes=300  # the step's own timeout is 305^[[0m
^[[36;1m# OpenDota in shard 0 only: a per-day cap for all backfill runs together^[[0m
^[[36;1menrich=0; [ "$SHARD" = 0 ] && enrich=1400^[[0m
^[[36;1mdota-collector backfill-players --browser auto --shard "$SHARD/$SHARDS" --days "$days" \^[[0m
^[[36;1m  --max-minutes "$minutes" --enrich "$enrich" --run-tag "$RUN_TAG"^[[0m
shell: /usr/bin/bash -e {0}
env:
  DOTA_DB_DSN: ***
  GH_TOKEN: ***
  SHARDS: 4
  RUN_TAG: 53264136503-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
  SHARD: 2
  OPENDOTA_API_KEY: ***
  DAYS: 
  MAX_MINUTES: 
##[endgroup]
07:08:46 INFO backfill shard 2/4: 141 active players, cutoff 2026-01-02, budget 300 min (0 for OpenDota)
07:08:47 INFO using the scrapling backend
[2027-01-02 07:08:53] INFO: No Cloudflare challenge found.
07:08:53 INFO No Cloudflare challenge found.
[2027-01-02 07:08:53] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:08:53 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:08:53 INFO blocked on https://dltv.org/players/niche/matches - retrying (1/2)
[2027-01-02 07:09:03] INFO: No Cloudflare challenge found.
07:09:03 INFO No Cloudflare challenge found.
[2027-01-02 07:09:03] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:09:03 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:09:03 INFO blocked on https://dltv.org/players/niche/matches - retrying (2/2)
[2027-01-02 07:09:19] INFO: No Cloudflare challenge found.
07:09:19 INFO No Cloudflare challenge found.
[2027-01-02 07:09:19] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:09:19 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:09:19 WARNING scrapling blocked on https://dltv.org/players/niche/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/niche/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/camoucore/camoufox/__init__.py:6: FutureWarning: Camoufox is now Camoucat. Install the `camoucat` package and use `camoucat` where you used `camoufox`: `import camoucat`, the `camoucat` command and CAMOUCAT_* environment variables. The `camoufox` name still works for now.
  alias(globals(), "camoucore.camoucat")
07:09:22 INFO using the camoufox backend
07:09:24 WARNING camoufox blocked on https://dltv.org/players/niche/matches (DLTV bot check on https://dltv.org/players/niche/matches) - switching backend
07:09:24 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:09:24 WARNING DLTV bot check on https://dltv.org/players/niche/matches - closing the browser, a fresh one in 90 s
07:10:55 INFO using the scrapling backend
[2027-01-02 07:11:00] INFO: No Cloudflare challenge found.
07:11:00 INFO No Cloudflare challenge found.
[2027-01-02 07:11:00] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:00 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:00 INFO blocked on https://dltv.org/players/niche/matches - retrying (1/2)
[2027-01-02 07:11:11] INFO: No Cloudflare challenge found.
07:11:11 INFO No Cloudflare challenge found.
[2027-01-02 07:11:11] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:11 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:11 INFO blocked on https://dltv.org/players/niche/matches - retrying (2/2)
[2027-01-02 07:11:26] INFO: No Cloudflare challenge found.
07:11:26 INFO No Cloudflare challenge found.
[2027-01-02 07:11:26] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:26 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:11:26 WARNING scrapling blocked on https://dltv.org/players/niche/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/niche/matches) - switching backend
07:11:27 INFO using the camoufox backend
07:11:29 WARNING camoufox blocked on https://dltv.org/players/niche/matches (DLTV bot check on https://dltv.org/players/niche/matches) - switching backend
07:11:29 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:11:29 WARNING DLTV bot check on https://dltv.org/players/niche/matches - closing the browser, a fresh one in 180 s
07:14:30 INFO using the scrapling backend
[2027-01-02 07:14:36] INFO: No Cloudflare challenge found.
07:14:36 INFO No Cloudflare challenge found.
[2027-01-02 07:14:36] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:14:36 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:14:36 INFO blocked on https://dltv.org/players/niche/matches - retrying (1/2)
[2027-01-02 07:14:46] INFO: No Cloudflare challenge found.
07:14:46 INFO No Cloudflare challenge found.
[2027-01-02 07:14:46] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:14:46 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:14:46 INFO blocked on https://dltv.org/players/niche/matches - retrying (2/2)
[2027-01-02 07:15:01] INFO: No Cloudflare challenge found.
07:15:01 INFO No Cloudflare challenge found.
[2027-01-02 07:15:01] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:15:01 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:15:01 WARNING scrapling blocked on https://dltv.org/players/niche/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/niche/matches) - switching backend
07:15:03 INFO using the camoufox backend
07:15:03 WARNING camoufox blocked on https://dltv.org/players/niche/matches (DLTV bot check on https://dltv.org/players/niche/matches) - switching backend
07:15:04 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:15:04 WARNING DLTV bot check on https://dltv.org/players/niche/matches - closing the browser, a fresh one in 360 s
07:21:04 INFO using the scrapling backend
[2027-01-02 07:21:10] INFO: No Cloudflare challenge found.
07:21:10 INFO No Cloudflare challenge found.
[2027-01-02 07:21:10] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:10 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:10 INFO blocked on https://dltv.org/players/niche/matches - retrying (1/2)
[2027-01-02 07:21:20] INFO: No Cloudflare challenge found.
07:21:20 INFO No Cloudflare challenge found.
[2027-01-02 07:21:20] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:20 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:20 INFO blocked on https://dltv.org/players/niche/matches - retrying (2/2)
[2027-01-02 07:21:36] INFO: No Cloudflare challenge found.
07:21:36 INFO No Cloudflare challenge found.
[2027-01-02 07:21:36] INFO: Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:36 INFO Fetched (503) <GET https://dltv.org/players/niche/matches> (referer: None)
07:21:36 WARNING scrapling blocked on https://dltv.org/players/niche/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/niche/matches) - switching backend
07:21:37 INFO using the camoufox backend
07:21:39 WARNING camoufox blocked on https://dltv.org/players/niche/matches (DLTV bot check on https://dltv.org/players/niche/matches) - switching backend
07:21:39 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:21:39 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
07:21:41 INFO backfill status:
players: 574 active (0 on the PrizePicks board), 479 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4894 series, oldest started 2025-12-03 (finished: 2025-12-03)
07:21:41 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 2/4: 1 of 141 players walked (0 reached the cutoff 2026-01-02), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 12.9 min, stopped: blocked
##[error]Process completed with exit code 2.
backfill (3)	Backfill	﻿2027-01-02T07:08:36.6187853Z ##[group]Run set -euo pipefail
^[[36;1mset -euo pipefail^[[0m
^[[36;1mdays="${DAYS:-365}"; minutes="${MAX_MINUTES:-300}"^[[0m
^[[36;1mcase "$days" in ''|*[!0-9]*) echo "::error::days must be a whole number"; exit 1 ;; esac^[[0m
^[[36;1mcase "$minutes" in ''|*[!0-9]*) echo "::error::max_minutes must be a whole number"; exit 1 ;; esac^[[0m
^[[36;1m[ "$minutes" -le 300 ] || minutes=300  # the step's own timeout is 305^[[0m
^[[36;1m# OpenDota in shard 0 only: a per-day cap for all backfill runs together^[[0m
^[[36;1menrich=0; [ "$SHARD" = 0 ] && enrich=1400^[[0m
^[[36;1mdota-collector backfill-players --browser auto --shard "$SHARD/$SHARDS" --days "$days" \^[[0m
^[[36;1m  --max-minutes "$minutes" --enrich "$enrich" --run-tag "$RUN_TAG"^[[0m
shell: /usr/bin/bash -e {0}
env:
  DOTA_DB_DSN: ***
  GH_TOKEN: ***
  SHARDS: 4
  RUN_TAG: 53264136503-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
  SHARD: 3
  OPENDOTA_API_KEY: ***
  DAYS: 
  MAX_MINUTES: 
##[endgroup]
07:08:37 INFO backfill shard 3/4: 145 active players, cutoff 2026-01-02, budget 300 min (0 for OpenDota)
07:08:38 INFO using the scrapling backend
[2027-01-02 07:08:44] INFO: No Cloudflare challenge found.
07:08:44 INFO No Cloudflare challenge found.
[2027-01-02 07:08:44] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:08:44 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:08:44 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (1/2)
[2027-01-02 07:08:54] INFO: No Cloudflare challenge found.
07:08:54 INFO No Cloudflare challenge found.
[2027-01-02 07:08:54] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:08:54 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:08:54 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (2/2)
[2027-01-02 07:09:10] INFO: No Cloudflare challenge found.
07:09:10 INFO No Cloudflare challenge found.
[2027-01-02 07:09:10] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:09:10 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:09:10 WARNING scrapling blocked on https://dltv.org/players/selfhate/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/selfhate/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/camoucore/camoufox/__init__.py:6: FutureWarning: Camoufox is now Camoucat. Install the `camoucat` package and use `camoucat` where you used `camoufox`: `import camoucat`, the `camoucat` command and CAMOUCAT_* environment variables. The `camoufox` name still works for now.
  alias(globals(), "camoucore.camoucat")
07:09:13 INFO using the camoufox backend
07:09:14 WARNING camoufox blocked on https://dltv.org/players/selfhate/matches (DLTV bot check on https://dltv.org/players/selfhate/matches) - switching backend
07:09:14 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:09:14 WARNING DLTV bot check on https://dltv.org/players/selfhate/matches - closing the browser, a fresh one in 90 s
07:10:45 INFO using the scrapling backend
[2027-01-02 07:10:51] INFO: No Cloudflare challenge found.
07:10:51 INFO No Cloudflare challenge found.
[2027-01-02 07:10:51] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:10:51 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:10:51 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (1/2)
[2027-01-02 07:11:01] INFO: No Cloudflare challenge found.
07:11:01 INFO No Cloudflare challenge found.
[2027-01-02 07:11:01] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:11:01 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:11:01 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (2/2)
[2027-01-02 07:11:16] INFO: No Cloudflare challenge found.
07:11:16 INFO No Cloudflare challenge found.
[2027-01-02 07:11:16] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:11:16 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:11:16 WARNING scrapling blocked on https://dltv.org/players/selfhate/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/selfhate/matches) - switching backend
07:11:18 INFO using the camoufox backend
07:11:19 WARNING camoufox blocked on https://dltv.org/players/selfhate/matches (DLTV bot check on https://dltv.org/players/selfhate/matches) - switching backend
07:11:19 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:11:19 WARNING DLTV bot check on https://dltv.org/players/selfhate/matches - closing the browser, a fresh one in 180 s
07:14:19 INFO using the scrapling backend
[2027-01-02 07:14:25] INFO: No Cloudflare challenge found.
07:14:25 INFO No Cloudflare challenge found.
[2027-01-02 07:14:25] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:25 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:25 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (1/2)
[2027-01-02 07:14:35] INFO: No Cloudflare challenge found.
07:14:35 INFO No Cloudflare challenge found.
[2027-01-02 07:14:35] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:35 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:35 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (2/2)
[2027-01-02 07:14:51] INFO: No Cloudflare challenge found.
07:14:51 INFO No Cloudflare challenge found.
[2027-01-02 07:14:51] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:51 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:14:51 WARNING scrapling blocked on https://dltv.org/players/selfhate/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/selfhate/matches) - switching backend
07:14:52 INFO using the camoufox backend
07:14:53 WARNING camoufox blocked on https://dltv.org/players/selfhate/matches (DLTV bot check on https://dltv.org/players/selfhate/matches) - switching backend
07:14:53 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:14:53 WARNING DLTV bot check on https://dltv.org/players/selfhate/matches - closing the browser, a fresh one in 360 s
07:20:54 INFO using the scrapling backend
[2027-01-02 07:20:59] INFO: No Cloudflare challenge found.
07:20:59 INFO No Cloudflare challenge found.
[2027-01-02 07:20:59] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:20:59 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:20:59 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (1/2)
[2027-01-02 07:21:10] INFO: No Cloudflare challenge found.
07:21:10 INFO No Cloudflare challenge found.
[2027-01-02 07:21:10] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:21:10 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:21:10 INFO blocked on https://dltv.org/players/selfhate/matches - retrying (2/2)
[2027-01-02 07:21:25] INFO: No Cloudflare challenge found.
07:21:25 INFO No Cloudflare challenge found.
[2027-01-02 07:21:25] INFO: Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:21:25 INFO Fetched (503) <GET https://dltv.org/players/selfhate/matches> (referer: None)
07:21:25 WARNING scrapling blocked on https://dltv.org/players/selfhate/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/selfhate/matches) - switching backend
07:21:26 INFO using the camoufox backend
07:21:27 WARNING camoufox blocked on https://dltv.org/players/selfhate/matches (DLTV bot check on https://dltv.org/players/selfhate/matches) - switching backend
07:21:28 INFO backend uc unavailable (No module named 'undetected_chromedriver')
07:21:28 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
07:21:28 INFO backfill status:
players: 574 active (0 on the PrizePicks board), 479 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4894 series, oldest started 2025-12-03 (finished: 2025-12-03)
07:21:28 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 3/4: 1 of 145 players walked (0 reached the cutoff 2026-01-02), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 12.8 min, stopped: blocked
##[error]Process completed with exit code 2.
report	Backfill status	﻿2027-01-02T07:22:18.4660098Z ##[group]Run dota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"
^[[36;1mdota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"^[[0m
shell: /usr/bin/bash -e {0}
env:
  DOTA_DB_DSN: ***
  GH_TOKEN: ***
  SHARDS: 4
  RUN_TAG: 53264136503-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
##[endgroup]
players: 574 active (0 on the PrizePicks board), 479 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4894 series, oldest started 2025-12-03 (finished: 2025-12-03)
run 53264136503-1: shard 0/4 failed, shard 1/4 failed, shard 2/4 failed, shard 3/4 failed
##[error]Process completed with exit code 1.
```
