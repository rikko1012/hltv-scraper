# dota-backfill

- result: failure
- started: 2026-12-19T12:46:01Z
- trigger: schedule
- commit: 4d5d2d0233b39d448805d5c408880ceaf403e1b8
- run: https://github.com/rikko1012/hltv-scraper/actions/runs/50489073390

## Jobs
- backfill (2): failure (failed step: Backfill)
- backfill (3): failure (failed step: Backfill)
- backfill (0): failure (failed step: Backfill)
- backfill (1): failure (failed step: Backfill)
- report: failure (failed step: Backfill status)

## Failed step log (last 250 lines)

```
[2026-12-19 12:47:33] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:33 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:33 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (1/2)
[2026-12-19 12:47:44] INFO: No Cloudflare challenge found.
12:47:44 INFO No Cloudflare challenge found.
[2026-12-19 12:47:44] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:44 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:44 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (2/2)
[2026-12-19 12:47:59] INFO: No Cloudflare challenge found.
12:47:59 INFO No Cloudflare challenge found.
[2026-12-19 12:47:59] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:59 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:47:59 WARNING scrapling blocked on https://dltv.org/players/mellojul/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/mellojul/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/camoucore/camoufox/__init__.py:6: FutureWarning: Camoufox is now Camoucat. Install the `camoucat` package and use `camoucat` where you used `camoufox`: `import camoucat`, the `camoucat` command and CAMOUCAT_* environment variables. The `camoufox` name still works for now.
  alias(globals(), "camoucore.camoucat")
12:48:05 INFO using the camoufox backend
12:48:06 WARNING camoufox blocked on https://dltv.org/players/mellojul/matches (DLTV bot check on https://dltv.org/players/mellojul/matches) - switching backend
12:48:07 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:48:07 WARNING DLTV bot check on https://dltv.org/players/mellojul/matches - closing the browser, a fresh one in 90 s
12:49:37 INFO using the scrapling backend
[2026-12-19 12:49:43] INFO: No Cloudflare challenge found.
12:49:43 INFO No Cloudflare challenge found.
[2026-12-19 12:49:43] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:49:43 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:49:43 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (1/2)
[2026-12-19 12:49:53] INFO: No Cloudflare challenge found.
12:49:53 INFO No Cloudflare challenge found.
[2026-12-19 12:49:53] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:49:53 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:49:53 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (2/2)
[2026-12-19 12:50:09] INFO: No Cloudflare challenge found.
12:50:09 INFO No Cloudflare challenge found.
[2026-12-19 12:50:09] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:50:09 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:50:09 WARNING scrapling blocked on https://dltv.org/players/mellojul/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/mellojul/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
12:50:11 INFO using the camoufox backend
12:50:12 WARNING camoufox blocked on https://dltv.org/players/mellojul/matches (DLTV bot check on https://dltv.org/players/mellojul/matches) - switching backend
12:50:12 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:50:12 WARNING DLTV bot check on https://dltv.org/players/mellojul/matches - closing the browser, a fresh one in 180 s
12:53:13 INFO using the scrapling backend
[2026-12-19 12:53:19] INFO: No Cloudflare challenge found.
12:53:19 INFO No Cloudflare challenge found.
[2026-12-19 12:53:19] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:19 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:19 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (1/2)
[2026-12-19 12:53:29] INFO: No Cloudflare challenge found.
12:53:29 INFO No Cloudflare challenge found.
[2026-12-19 12:53:29] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:29 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:29 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (2/2)
[2026-12-19 12:53:44] INFO: No Cloudflare challenge found.
12:53:44 INFO No Cloudflare challenge found.
[2026-12-19 12:53:44] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:44 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:53:44 WARNING scrapling blocked on https://dltv.org/players/mellojul/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/mellojul/matches) - switching backend
12:53:46 INFO using the camoufox backend
12:53:48 WARNING camoufox blocked on https://dltv.org/players/mellojul/matches (DLTV bot check on https://dltv.org/players/mellojul/matches) - switching backend
12:53:48 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:53:48 WARNING DLTV bot check on https://dltv.org/players/mellojul/matches - closing the browser, a fresh one in 360 s
12:59:49 INFO using the scrapling backend
[2026-12-19 12:59:54] INFO: No Cloudflare challenge found.
12:59:54 INFO No Cloudflare challenge found.
[2026-12-19 12:59:54] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:59:54 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
12:59:54 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (1/2)
[2026-12-19 13:00:05] INFO: No Cloudflare challenge found.
13:00:05 INFO No Cloudflare challenge found.
[2026-12-19 13:00:05] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
13:00:05 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
13:00:05 INFO blocked on https://dltv.org/players/mellojul/matches - retrying (2/2)
[2026-12-19 13:00:20] INFO: No Cloudflare challenge found.
13:00:20 INFO No Cloudflare challenge found.
[2026-12-19 13:00:20] INFO: Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
13:00:20 INFO Fetched (503) <GET https://dltv.org/players/mellojul/matches> (referer: None)
13:00:20 WARNING scrapling blocked on https://dltv.org/players/mellojul/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/mellojul/matches) - switching backend
13:00:22 INFO using the camoufox backend
13:00:23 WARNING camoufox blocked on https://dltv.org/players/mellojul/matches (DLTV bot check on https://dltv.org/players/mellojul/matches) - switching backend
13:00:23 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:00:23 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
13:00:23 INFO OpenDota: requests with the API key
13:00:24 INFO OpenDota: 0 of 0 due games fetched (0 parsed, 0 not parsed yet), 0 unknown, 0 errors, players matched 0/0, 0 requests
13:00:25 INFO PrizePicks board: 10 names, 8 matched to one DLTV player with a slug
13:00:26 INFO backfill status:
players: 605 active (8 on the PrizePicks board), 549 of them complete; 700 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4758 series, oldest started 2025-12-03 (finished: 2025-12-03)
13:00:26 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 0/4: 1 of 143 players walked (0 reached the cutoff 2025-12-19), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 13.0 min, OpenDota 0 games / 0 requests, stopped: blocked
##[error]Process completed with exit code 2.
backfill (1)	Backfill	﻿2026-12-19T12:47:35.7979847Z ##[group]Run set -euo pipefail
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
  RUN_TAG: 50489073390-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
  SHARD: 1
  OPENDOTA_API_KEY: ***
  DAYS: 
  MAX_MINUTES: 
##[endgroup]
12:47:37 INFO PrizePicks board: 10 names, 8 matched to one DLTV player with a slug
12:47:38 INFO backfill shard 1/4: 160 active players, cutoff 2025-12-19, budget 300 min (0 for OpenDota)
12:47:40 INFO using the scrapling backend
[2026-12-19 12:47:45] INFO: No Cloudflare challenge found.
12:47:45 INFO No Cloudflare challenge found.
[2026-12-19 12:47:45] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:47:45 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:47:45 INFO blocked on https://dltv.org/players/woe/matches - retrying (1/2)
[2026-12-19 12:47:56] INFO: No Cloudflare challenge found.
12:47:56 INFO No Cloudflare challenge found.
[2026-12-19 12:47:56] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:47:56 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:47:56 INFO blocked on https://dltv.org/players/woe/matches - retrying (2/2)
[2026-12-19 12:48:11] INFO: No Cloudflare challenge found.
12:48:11 INFO No Cloudflare challenge found.
[2026-12-19 12:48:11] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:48:11 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:48:11 WARNING scrapling blocked on https://dltv.org/players/woe/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/woe/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/camoucore/camoufox/__init__.py:6: FutureWarning: Camoufox is now Camoucat. Install the `camoucat` package and use `camoucat` where you used `camoufox`: `import camoucat`, the `camoucat` command and CAMOUCAT_* environment variables. The `camoufox` name still works for now.
  alias(globals(), "camoucore.camoucat")
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
12:48:15 INFO using the camoufox backend
12:48:15 WARNING camoufox blocked on https://dltv.org/players/woe/matches (DLTV bot check on https://dltv.org/players/woe/matches) - switching backend
12:48:16 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:48:16 WARNING DLTV bot check on https://dltv.org/players/woe/matches - closing the browser, a fresh one in 90 s
12:49:46 INFO using the scrapling backend
[2026-12-19 12:49:52] INFO: No Cloudflare challenge found.
12:49:52 INFO No Cloudflare challenge found.
[2026-12-19 12:49:52] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:49:52 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:49:52 INFO blocked on https://dltv.org/players/woe/matches - retrying (1/2)
[2026-12-19 12:50:02] INFO: No Cloudflare challenge found.
12:50:02 INFO No Cloudflare challenge found.
[2026-12-19 12:50:02] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:50:02 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:50:02 INFO blocked on https://dltv.org/players/woe/matches - retrying (2/2)
[2026-12-19 12:50:18] INFO: No Cloudflare challenge found.
12:50:18 INFO No Cloudflare challenge found.
[2026-12-19 12:50:18] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:50:18 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:50:18 WARNING scrapling blocked on https://dltv.org/players/woe/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/woe/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
12:50:20 INFO using the camoufox backend
12:50:21 WARNING camoufox blocked on https://dltv.org/players/woe/matches (DLTV bot check on https://dltv.org/players/woe/matches) - switching backend
12:50:22 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:50:22 WARNING DLTV bot check on https://dltv.org/players/woe/matches - closing the browser, a fresh one in 180 s
12:53:22 INFO using the scrapling backend
[2026-12-19 12:53:28] INFO: No Cloudflare challenge found.
12:53:28 INFO No Cloudflare challenge found.
[2026-12-19 12:53:28] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:28 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:28 INFO blocked on https://dltv.org/players/woe/matches - retrying (1/2)
[2026-12-19 12:53:39] INFO: No Cloudflare challenge found.
12:53:39 INFO No Cloudflare challenge found.
[2026-12-19 12:53:39] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:39 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:39 INFO blocked on https://dltv.org/players/woe/matches - retrying (2/2)
[2026-12-19 12:53:54] INFO: No Cloudflare challenge found.
12:53:54 INFO No Cloudflare challenge found.
[2026-12-19 12:53:54] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:54 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
12:53:54 WARNING scrapling blocked on https://dltv.org/players/woe/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/woe/matches) - switching backend
12:53:58 INFO using the camoufox backend
12:53:59 WARNING camoufox blocked on https://dltv.org/players/woe/matches (DLTV bot check on https://dltv.org/players/woe/matches) - switching backend
12:53:59 INFO backend uc unavailable (No module named 'undetected_chromedriver')
12:53:59 WARNING DLTV bot check on https://dltv.org/players/woe/matches - closing the browser, a fresh one in 360 s
12:59:59 INFO using the scrapling backend
[2026-12-19 13:00:05] INFO: No Cloudflare challenge found.
13:00:05 INFO No Cloudflare challenge found.
[2026-12-19 13:00:05] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:05 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:05 INFO blocked on https://dltv.org/players/woe/matches - retrying (1/2)
[2026-12-19 13:00:16] INFO: No Cloudflare challenge found.
13:00:16 INFO No Cloudflare challenge found.
[2026-12-19 13:00:16] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:16 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:16 INFO blocked on https://dltv.org/players/woe/matches - retrying (2/2)
[2026-12-19 13:00:31] INFO: No Cloudflare challenge found.
13:00:31 INFO No Cloudflare challenge found.
[2026-12-19 13:00:31] INFO: Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:31 INFO Fetched (503) <GET https://dltv.org/players/woe/matches> (referer: None)
13:00:31 WARNING scrapling blocked on https://dltv.org/players/woe/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/woe/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:186: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:00:33 INFO using the camoufox backend
13:00:34 WARNING camoufox blocked on https://dltv.org/players/woe/matches (DLTV bot check on https://dltv.org/players/woe/matches) - switching backend
13:00:35 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:00:35 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
13:00:36 INFO PrizePicks board: 10 names, 8 matched to one DLTV player with a slug
13:00:36 INFO backfill status:
players: 605 active (8 on the PrizePicks board), 549 of them complete; 700 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4758 series, oldest started 2025-12-03 (finished: 2025-12-03)
13:00:36 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 1/4: 1 of 160 players walked (0 reached the cutoff 2025-12-19), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 13.0 min, stopped: blocked
##[error]Process completed with exit code 2.
report	Backfill status	﻿2026-12-19T13:01:11.8926405Z ##[group]Run dota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"
^[[36;1mdota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"^[[0m
shell: /usr/bin/bash -e {0}
env:
  DOTA_DB_DSN: ***
  GH_TOKEN: ***
  SHARDS: 4
  RUN_TAG: 50489073390-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
##[endgroup]
13:01:13 INFO PrizePicks board: 10 names, 8 matched to one DLTV player with a slug
players: 605 active (8 on the PrizePicks board), 549 of them complete; 700 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4758 series, oldest started 2025-12-03 (finished: 2025-12-03)
run 50489073390-1: shard 0/4 failed, shard 1/4 failed, shard 2/4 failed, shard 3/4 failed
##[error]Process completed with exit code 1.
```
