# dota-backfill

- result: failure
- started: 2026-12-26T13:44:49Z
- trigger: schedule
- commit: 991edb29ab3a28864786a9592723f80324d806ba
- run: https://github.com/rikko1012/hltv-scraper/actions/runs/51956263323

## Jobs
- backfill (1): failure (failed step: Backfill)
- backfill (2): failure (failed step: Backfill)
- backfill (3): failure (failed step: Backfill)
- backfill (0): failure (failed step: Backfill)
- report: failure (failed step: Backfill status)

## Failed step log (last 250 lines)

```
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:46:47 INFO using the camoufox backend
13:46:49 WARNING camoufox blocked on https://dltv.org/players/noob/matches (DLTV bot check on https://dltv.org/players/noob/matches) - switching backend
13:46:50 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:46:50 WARNING DLTV bot check on https://dltv.org/players/noob/matches - closing the browser, a fresh one in 90 s
13:48:20 INFO using the scrapling backend
[2026-12-26 13:48:26] INFO: No Cloudflare challenge found.
13:48:26 INFO No Cloudflare challenge found.
[2026-12-26 13:48:26] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:26 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:26 INFO blocked on https://dltv.org/players/noob/matches - retrying (1/2)
[2026-12-26 13:48:36] INFO: No Cloudflare challenge found.
13:48:36 INFO No Cloudflare challenge found.
[2026-12-26 13:48:36] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:36 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:36 INFO blocked on https://dltv.org/players/noob/matches - retrying (2/2)
[2026-12-26 13:48:52] INFO: No Cloudflare challenge found.
13:48:52 INFO No Cloudflare challenge found.
[2026-12-26 13:48:52] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:52 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:48:52 WARNING scrapling blocked on https://dltv.org/players/noob/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/noob/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:48:53 INFO using the camoufox backend
13:48:54 WARNING camoufox blocked on https://dltv.org/players/noob/matches (DLTV bot check on https://dltv.org/players/noob/matches) - switching backend
13:48:55 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:48:55 WARNING DLTV bot check on https://dltv.org/players/noob/matches - closing the browser, a fresh one in 180 s
13:51:55 INFO using the scrapling backend
[2026-12-26 13:52:01] INFO: No Cloudflare challenge found.
13:52:01 INFO No Cloudflare challenge found.
[2026-12-26 13:52:01] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:01 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:01 INFO blocked on https://dltv.org/players/noob/matches - retrying (1/2)
[2026-12-26 13:52:11] INFO: No Cloudflare challenge found.
13:52:11 INFO No Cloudflare challenge found.
[2026-12-26 13:52:11] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:11 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:11 INFO blocked on https://dltv.org/players/noob/matches - retrying (2/2)
[2026-12-26 13:52:27] INFO: No Cloudflare challenge found.
13:52:27 INFO No Cloudflare challenge found.
[2026-12-26 13:52:27] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:27 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:52:27 WARNING scrapling blocked on https://dltv.org/players/noob/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/noob/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:52:28 INFO using the camoufox backend
13:52:29 WARNING camoufox blocked on https://dltv.org/players/noob/matches (DLTV bot check on https://dltv.org/players/noob/matches) - switching backend
13:52:30 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:52:30 WARNING DLTV bot check on https://dltv.org/players/noob/matches - closing the browser, a fresh one in 360 s
13:58:30 INFO using the scrapling backend
[2026-12-26 13:58:36] INFO: No Cloudflare challenge found.
13:58:36 INFO No Cloudflare challenge found.
[2026-12-26 13:58:36] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:58:36 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:58:36 INFO blocked on https://dltv.org/players/noob/matches - retrying (1/2)
[2026-12-26 13:58:46] INFO: No Cloudflare challenge found.
13:58:46 INFO No Cloudflare challenge found.
[2026-12-26 13:58:46] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:58:46 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:58:46 INFO blocked on https://dltv.org/players/noob/matches - retrying (2/2)
[2026-12-26 13:59:02] INFO: No Cloudflare challenge found.
13:59:02 INFO No Cloudflare challenge found.
[2026-12-26 13:59:02] INFO: Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:59:02 INFO Fetched (503) <GET https://dltv.org/players/noob/matches> (referer: None)
13:59:02 WARNING scrapling blocked on https://dltv.org/players/noob/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/noob/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:59:03 INFO using the camoufox backend
13:59:05 WARNING camoufox blocked on https://dltv.org/players/noob/matches (DLTV bot check on https://dltv.org/players/noob/matches) - switching backend
13:59:06 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:59:06 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
13:59:06 INFO PrizePicks board: 20 names, 17 matched to one DLTV player with a slug
13:59:06 INFO backfill status:
players: 623 active (17 on the PrizePicks board), 533 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4874 series, oldest started 2025-12-03 (finished: 2025-12-03)
13:59:06 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 3/4: 1 of 157 players walked (0 reached the cutoff 2025-12-26), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 12.9 min, stopped: blocked
##[error]Process completed with exit code 2.
backfill (0)	Backfill	﻿2026-12-26T13:45:46.3847533Z ##[group]Run set -euo pipefail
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
  RUN_TAG: 51956263323-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
  SHARD: 0
  OPENDOTA_API_KEY: ***
  DAYS: 
  MAX_MINUTES: 
##[endgroup]
13:45:47 INFO PrizePicks board: 20 names, 17 matched to one DLTV player with a slug
13:45:47 INFO backfill shard 0/4: 148 active players, cutoff 2025-12-26, budget 300 min (90 for OpenDota)
13:45:48 INFO using the scrapling backend
[2026-12-26 13:45:55] INFO: No Cloudflare challenge found.
13:45:55 INFO No Cloudflare challenge found.
[2026-12-26 13:45:55] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:45:55 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:45:55 INFO blocked on https://dltv.org/players/gh/matches - retrying (1/2)
[2026-12-26 13:46:05] INFO: No Cloudflare challenge found.
13:46:05 INFO No Cloudflare challenge found.
[2026-12-26 13:46:05] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:46:05 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:46:05 INFO blocked on https://dltv.org/players/gh/matches - retrying (2/2)
[2026-12-26 13:46:20] INFO: No Cloudflare challenge found.
13:46:20 INFO No Cloudflare challenge found.
[2026-12-26 13:46:20] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:46:20 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:46:20 WARNING scrapling blocked on https://dltv.org/players/gh/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/gh/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/camoucore/camoufox/__init__.py:6: FutureWarning: Camoufox is now Camoucat. Install the `camoucat` package and use `camoucat` where you used `camoufox`: `import camoucat`, the `camoucat` command and CAMOUCAT_* environment variables. The `camoufox` name still works for now.
  alias(globals(), "camoucore.camoucat")
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:46:22 INFO using the camoufox backend
13:46:23 WARNING camoufox blocked on https://dltv.org/players/gh/matches (DLTV bot check on https://dltv.org/players/gh/matches) - switching backend
13:46:23 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:46:23 WARNING DLTV bot check on https://dltv.org/players/gh/matches - closing the browser, a fresh one in 90 s
13:47:54 INFO using the scrapling backend
[2026-12-26 13:47:59] INFO: No Cloudflare challenge found.
13:47:59 INFO No Cloudflare challenge found.
[2026-12-26 13:47:59] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:47:59 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:47:59 INFO blocked on https://dltv.org/players/gh/matches - retrying (1/2)
[2026-12-26 13:48:10] INFO: No Cloudflare challenge found.
13:48:10 INFO No Cloudflare challenge found.
[2026-12-26 13:48:10] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:48:10 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:48:10 INFO blocked on https://dltv.org/players/gh/matches - retrying (2/2)
[2026-12-26 13:48:25] INFO: No Cloudflare challenge found.
13:48:25 INFO No Cloudflare challenge found.
[2026-12-26 13:48:25] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:48:25 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:48:25 WARNING scrapling blocked on https://dltv.org/players/gh/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/gh/matches) - switching backend
13:48:28 INFO using the camoufox backend
13:48:28 WARNING camoufox blocked on https://dltv.org/players/gh/matches (DLTV bot check on https://dltv.org/players/gh/matches) - switching backend
13:48:29 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:48:29 WARNING DLTV bot check on https://dltv.org/players/gh/matches - closing the browser, a fresh one in 180 s
13:51:29 INFO using the scrapling backend
[2026-12-26 13:51:35] INFO: No Cloudflare challenge found.
13:51:35 INFO No Cloudflare challenge found.
[2026-12-26 13:51:35] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:51:35 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:51:35 INFO blocked on https://dltv.org/players/gh/matches - retrying (1/2)
[2026-12-26 13:51:45] INFO: No Cloudflare challenge found.
13:51:45 INFO No Cloudflare challenge found.
[2026-12-26 13:51:45] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:51:45 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:51:45 INFO blocked on https://dltv.org/players/gh/matches - retrying (2/2)
[2026-12-26 13:52:00] INFO: No Cloudflare challenge found.
13:52:00 INFO No Cloudflare challenge found.
[2026-12-26 13:52:00] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:52:00 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:52:00 WARNING scrapling blocked on https://dltv.org/players/gh/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/gh/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:52:02 INFO using the camoufox backend
13:52:02 WARNING camoufox blocked on https://dltv.org/players/gh/matches (DLTV bot check on https://dltv.org/players/gh/matches) - switching backend
13:52:02 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:52:02 WARNING DLTV bot check on https://dltv.org/players/gh/matches - closing the browser, a fresh one in 360 s
13:58:03 INFO using the scrapling backend
[2026-12-26 13:58:09] INFO: No Cloudflare challenge found.
13:58:09 INFO No Cloudflare challenge found.
[2026-12-26 13:58:09] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:09 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:09 INFO blocked on https://dltv.org/players/gh/matches - retrying (1/2)
[2026-12-26 13:58:19] INFO: No Cloudflare challenge found.
13:58:19 INFO No Cloudflare challenge found.
[2026-12-26 13:58:19] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:19 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:19 INFO blocked on https://dltv.org/players/gh/matches - retrying (2/2)
[2026-12-26 13:58:34] INFO: No Cloudflare challenge found.
13:58:34 INFO No Cloudflare challenge found.
[2026-12-26 13:58:34] INFO: Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:34 INFO Fetched (503) <GET https://dltv.org/players/gh/matches> (referer: None)
13:58:34 WARNING scrapling blocked on https://dltv.org/players/gh/matches (HTTP 503 / Cloudflare challenge for https://dltv.org/players/gh/matches) - switching backend
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: This Linux host has no system FFmpeg (libavcodec), so the browser cannot encode H.264 and WebCodecs reports avc1 encoding unsupported, which Windows Firefox never does. Install it (Debian/Ubuntu: `apt install libavcodec60` or the release's libavcodecNN; Fedora: ffmpeg-libs from RPM Fusion, which includes libx264).
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
/opt/hostedtoolcache/Python/3.12.16/x64/lib/python3.12/site-packages/hltv_scraper/browser.py:207: LeakWarning: Canvas and WebGL readback return random data, as privacy.resistFingerprinting does in LibreWolf, Tor Browser and Mullvad Browser. Stock Firefox does not do this, so the browser reads as a privacy-hardened Firefox. It is on because the identity claims another OS or GPU than this machine's, whose canvas would show the real one. Pass `canvas_noise=False` to keep stock canvas behaviour.
If this is intentional, pass `i_know_what_im_doing=True`.
  browser = self._cm.__enter__()
13:58:35 INFO using the camoufox backend
13:58:37 WARNING camoufox blocked on https://dltv.org/players/gh/matches (DLTV bot check on https://dltv.org/players/gh/matches) - switching backend
13:58:37 INFO backend uc unavailable (No module named 'undetected_chromedriver')
13:58:37 ERROR backfill stopped by DLTV's bot check: no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again)
13:58:37 INFO OpenDota: requests with the API key
13:58:37 INFO OpenDota: 0 of 0 due games fetched (0 parsed, 0 not parsed yet), 0 unknown, 0 errors, players matched 0/0, 0 requests
13:58:38 INFO PrizePicks board: 20 names, 17 matched to one DLTV player with a slug
13:58:38 INFO backfill status:
players: 623 active (17 on the PrizePicks board), 533 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4874 series, oldest started 2025-12-03 (finished: 2025-12-03)
13:58:38 ERROR DLTV's bot check ('Checking your browser...') was not passed. The collector never solves it: try --browser scrapling, --cookies FILE with dltv.org cookies exported from your own browser after passing the check, a proxy (--proxies FILE), --headful, or another --browser backend (no browser backend could get through: uc: ModuleNotFoundError: No module named 'undetected_chromedriver' - 4 bot checks in a row; giving up this run (the next one tries again))
shard 0/4: 1 of 148 players walked (0 reached the cutoff 2025-12-26), 0 history pages, 0 series queued, 0 scraped, 0 already stored, 0 not finished, 0 failed, 0 player errors, 12.8 min, OpenDota 0 games / 0 requests, stopped: blocked
##[error]Process completed with exit code 2.
report	Backfill status	﻿2026-12-26T13:59:53.1989731Z ##[group]Run dota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"
^[[36;1mdota-collector backfill-status --run-tag "$RUN_TAG" --shards "$SHARDS"^[[0m
shell: /usr/bin/bash -e {0}
env:
  DOTA_DB_DSN: ***
  GH_TOKEN: ***
  SHARDS: 4
  RUN_TAG: 51956263323-1
  pythonLocation: /opt/hostedtoolcache/Python/3.12.16/x64
  PKG_CONFIG_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib/pkgconfig
  Python_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python2_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  Python3_ROOT_DIR: /opt/hostedtoolcache/Python/3.12.16/x64
  LD_LIBRARY_PATH: /opt/hostedtoolcache/Python/3.12.16/x64/lib
##[endgroup]
13:59:55 INFO PrizePicks board: 20 names, 17 matched to one DLTV player with a slug
players: 623 active (17 on the PrizePicks board), 533 of them complete; 704 tracked, 690 complete, 0 with an error; 2232 history pages read
queue: 4314 series (0 pending, 4314 done, 0 given up after 4 attempts); last done 2026-12-13
stored: 4874 series, oldest started 2025-12-03 (finished: 2025-12-03)
run 51956263323-1: shard 0/4 failed, shard 1/4 failed, shard 2/4 failed, shard 3/4 failed
##[error]Process completed with exit code 1.
```
