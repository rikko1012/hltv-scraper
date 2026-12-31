# HLTV Scraper

Scrapes Counter-Strike 2 data from [hltv.org](https://www.hltv.org) into PostgreSQL:
Valve Regional Standings (VRS), results, and the full per-map, per-side player
statistics from every match page. It also builds HLTV Fantasy draft spreadsheets and
a weighted player performance ranking. HLTV has no public API and sits behind
Cloudflare, so pages are loaded through a real (stealth) browser.

It's a rebuild of [OldFella/hltv_scraper](https://github.com/OldFella/hltv_scraper)
(same pipeline and database design), with the anti-bot approaches of
[python-hltv-scraper](https://github.com/ClassicalClemi/python-hltv-scraper) (Camoufox,
proxy/UA/cookie rotation), [StrandedPond/hltv_scraper](https://github.com/StrandedPond/hltv_scraper)
(Scrapling), [researchersec/hltv-stats](https://github.com/researchersec/hltv-stats)
(FlareSolverr) and [jparedesDS/hltv-scraper](https://github.com/jparedesDS/hltv-scraper)
(undetected-chromedriver, weighted performance score). Selectors are cross-checked against
[gigobyte/HLTV](https://github.com/gigobyte/HLTV) and [SocksPls/hltv-api](https://github.com/SocksPls/hltv-api),
and tested against a real 2026 match page.

## Features

- **Pages scraped**: `valve-ranking/teams`, `results` (paginated), `matches` (live + upcoming), `matches/<id>/…`
- **Match data**: series score, per-map round score split by CT/T side, and for every
  player on every map and side: K-D, eco-adjusted K-D, round swing, ADR, eADR, KAST, eKAST and Rating 3.0
- **Incremental updates**: only matches not in the database yet, between top-N teams,
  forfeits skipped, stops paging once it catches up
- **Parallel**: one browser per worker thread; failed pages are reported, not fatal
- **Idempotent writes**: each match is one transaction; re-running never duplicates rows;
  new maps in the pool are registered automatically
- **Five browser backends** to get past Cloudflare (see below)
- **Fantasy**: parse a saved HLTV fantasy draft page, import it, and build an `.xlsx`/`.ods` with
  average rating, fantasy points, points per $, win/loss splits and head-to-heads
- **Performance ranking**: a 0–1 score per player (30% win rate, 30% K/D, 20% rating, 20% round swing)
- **CS2 pick'em lines** from PrizePicks and Underdog, with line bumps, an always-on receiver and grading
  against the HLTV stats
- Docker Compose stack (Postgres + FlareSolverr + scraper) and GitHub Actions for tests,
  scheduled scraping and a weekly live check

## Install

```bash
git clone https://github.com/rikko1012/hltv-scraper.git
cd hltv-scraper
python -m venv .venv && source .venv/bin/activate
pip install -e ".[spreadsheet]"

# plus at least one browser backend (auto picks whatever is installed), e.g.
pip install "scrapling[fetchers]" && scrapling install
```

### Browser backends

Choose one with `--browser`:

| Backend | Install | Notes |
|---|---|---|
| `auto` (default) | any of the below | Uses the first one that works (FlareSolverr if running, then Scrapling, Camoufox, uc) and **switches automatically** when one gets blocked |
| `camoufox` | `pip install "camoufox[geoip]"` then `python -m camoufox fetch` | Patched Firefox with fingerprint spoofing |
| `scrapling` | `pip install "scrapling[fetchers]"` then `scrapling install` | Solves the Cloudflare Turnstile itself; most reliable without FlareSolverr |
| `flaresolverr` | `docker run -d -p 8191:8191 ghcr.io/flaresolverr/flaresolverr` | Browser runs in a separate service, best for servers and CI. Set `FLARESOLVERR_URL` if it is not on localhost |
| `uc` | `pip install undetected-chromedriver` + Chrome | undetected-chromedriver |
| `firefox` | Firefox + geckodriver | Plain Selenium; often blocked |

Shared options: `--headful` (show the window), `--proxies proxies.txt` (`host:port[:user:pass]`
per line, one picked at random per browser), `--user-agents ua.json` (list of strings or
`[{"ua": …}]`), `--cookies cookies.json` (e.g. your HLTV autologin cookie), `--delay MIN MAX`
(random pause between page loads, default 1–2.5 s), `--timeout`.

If you get blocked, try another backend, add a residential proxy, or lower `--workers`.

## Always up to date: auto scans, self-repair and alerts

`hltv-scraper watch` follows HLTV continuously. Every `--interval` minutes (default 5) it:

1. refreshes the live + upcoming schedule (`upcoming_matches` table);
2. queues a match **the moment it drops off the live list**, and any new result;
3. scrapes everything due. HLTV publishes statistics a few minutes after a match ends:
   a finished match without stats is marked `waiting` and re-checked every `--stats-wait` minutes
   (no attempts used up) until they appear;
4. refreshes the rankings every `--rankings-every` hours.

It is self-repairing:

- **Validation on every match**: halves vs. map totals, map winners vs. series score, 5 players per
  team and side, stats in sane ranges, no missing values. Problems are stored in `data_issues`;
  incomplete pages are retried rather than stored half-empty.
- **Re-saves replace a match wholesale**, so HLTV corrections picked up on a re-scrape overwrite old values.
- **Scrape queue**: nothing found is ever dropped. Crashes, blocks and killed runs resume on the next
  cycle; failing pages are retried with a fresh browser (`--retries`) and on later runs (`--max-attempts`).
- **Raw page archive + parser versioning**: every match page is archived (gzipped, scripts stripped).
  When the parser improves (`PARSER_VERSION` bump), stored matches are re-extracted automatically on
  the next run; `hltv-scraper reparse` does it on demand, all without touching HLTV.

`hltv-scraper check` scans the whole database for anything out of place: stale results, stale rankings,
matches without stats or series score, stats still unpublished after 6 hours, outliers, validation
errors, matches that gave up, outdated parses. It exits 1 on errors (`--fail-on warn` to be stricter).

### Running it

| Where | Cadence | Setup |
|---|---|---|
| **docker compose** (any small VPS) | every 5 min, 24/7 | `docker compose up -d` - the `watcher` service restarts itself |
| **GitHub Actions** (`watch.yml`) | every 2 h (fits a private repo's free minutes) | nothing - uses the `HLTV_DB_DSN` secret if set, otherwise keeps the database on the `data` branch |
| anywhere else | your choice | `hltv-scraper watch` (or `watch --once` from cron) |

Alerts: the GitHub workflows open an issue labelled **`scraper-alert`** (GitHub emails you) when a
scan crashes, the health check finds errors, or the daily live check fails for a backend, and close it
automatically once things are healthy again.

The `data` branch (Actions mode without a database) holds `hltv.dump` (restore with
`pg_restore -d <db> hltv.dump`), `upcoming.csv`, every table as CSV and the latest `health.md`. The
raw page archive is left out there to keep the branch small. First run: trigger **watch** manually
with `backfill_pages` set (e.g. `5`).

## Pages HLTV refuses while the rest opens

Since 2026-12-21 HLTV answers its map-stats pages (headshots per map, round history, economy) with a check the
scans do not pass; match pages still open. Headshot counts stand on no page that opens: a match page has kills,
deaths, ADR, KAST, swing and rating only. Such pages are asked for once and then left alone: after two refusals
in a row for 2 hours, then 4, 8 and at most 12. That one try is made with the browser the scan already uses, the
way it loads every other page (it works on the check for up to 30 seconds); nothing was added to get past the check,
and no other browser asks for the page again. An answer that never comes counts as a refusal. The rest of the scan
goes on. The first page that opens ends the pause and every waiting map is read. Player weapon pages follow the same rule. `hltv-scraper check` shows the maps without a headshot count as
`mapstats_refused`, and the scan log says since when and when it asks next.

## MCP server for the prop grader (`hltv-mcp`)

An MCP server around the Scrapling reader, for an assistant that works on the prop grader:

```bash
pip install ".[mcp]" "scrapling[fetchers]" && scrapling install
HLTV_DB_DSN=... hltv-mcp          # stdio; e.g. `claude mcp add hltv -e HLTV_DB_DSN=... -- hltv-mcp`
```

Tools: `headshot_status` (maps without a headshot count), `fill_missing_headshots` (reads their map-stats
pages on the machine the server runs on and stores each one whose kills match the match page for all ten
players), `read_map_headshots`, `read_match`, `upcoming_matches` (these three store nothing). Pages are loaded
exactly as the scans load them and nothing is added to get past a check: where HLTV refuses a page the answer
says `"refused": true`, and `fill_missing_headshots` stops after two refusals in a row. On a cloud machine it is
refused like the scans are; it fills the gap from a machine HLTV serves. Without `HLTV_DB_DSN` only the three
reading tools work.

## Failsafe: backup data source

When HLTV cannot be scraped at all (every browser backend blocked, or a layout change breaks
parsing), the scraper falls back to the [Cito CS2 API](https://cs2-api.org), if you give it a key:

```bash
export CITO_API_KEY=cito_...        # free key: 500 requests/month, 10/minute
hltv-scraper cito quota             # requests left this month
hltv-scraper cito upcoming          # schedule, results, rankings or one match straight from the backup
```

For GitHub Actions add it as the repository secret `CITO_API_KEY`.

- Cito ids are HLTV ids (`cs2-match-2398326` is HLTV match 2398326), so backup data lands in the same rows.
- **HLTV stays the source of truth.** Matches stored from the backup are tagged `source = 'cito'`, stay in
  the queue, and are replaced by the full HLTV scrape as soon as HLTV is reachable again
  (`check` reports them as `fallback_data`).
- The backup is less complete: per-map stats only (series totals are derived, weighted by rounds), no
  eco-adjusted stats or round swing, and totals occasionally differ slightly from HLTV's.
- It is paced for the free quota: listings at most every `--failsafe-every` minutes (240), at most
  `--failsafe-matches` backfills per run (5), and `--failsafe-reserve` requests (25) are never used.
  `--no-failsafe` turns it off.
- A weekly job in `live-check.yml` makes sure the backup still answers and still maps onto the data model.

## Database

Easiest is the compose stack:

```bash
cp .env.example .env                  # set the three passwords
docker compose up -d db flaresolverr  # Postgres on 127.0.0.1:5432, FlareSolverr
docker compose run --rm scraper       # one incremental update (hltv-scraper update --browser flaresolverr)
```

This creates `hltv_writer` (used by the scraper) and `hltv_reader` (read-only, for
dashboards and APIs).

For an existing Postgres, point the scraper at it and create the tables:

```bash
export DB_HOST=localhost DB_NAME=hltv DB_USER=hltv_writer DB_PASSWORD=...
# or: export HLTV_DB_DSN="host=... dbname=hltv user=... password=..."
# or: --config database.ini   (see database.ini.example)
hltv-scraper init-db
```

Schema (`hltv_scraper/schema.sql`):

| Table | Contents |
|---|---|
| `teams`, `players` | HLTV ids and names |
| `maps`, `sides` | `mapid 0 = All`, `sideid 0 = total, 1 = ct, 2 = t` |
| `team_rankings` | VRS snapshot per scrape date: rank, points |
| `match_overview` | match id, event, date |
| `matches` | rounds won per match × team × map × side (map `All` = series score) |
| `player_stats` | k, d, ek, ed, roundswing, adr, eadr, kast, ekast, rating per match × player × map × side |
| `fantasy_overview`, `fantasies` | fantasy leagues and player prices (in $K) |
| `scrape_queue` | every match found, with status (`pending`/`failed`/`done`), attempts and last error |
| `raw_pages` | gzipped HTML of every scraped match page |
| `data_issues` | validation findings per match (severity, code, message) |
| `upcoming_matches` | latest snapshot of live and upcoming matches |

## Usage

```bash
# Current Valve rankings (print, write CSV, and/or store)
hltv-scraper rankings -d data/team_rankings --save

# Latest results between the top 30 teams, 3 pages deep
hltv-scraper results --top 30 --max-pages 3 -o data/results.csv

# Follow HLTV continuously (Ctrl+C to stop); or once, e.g. from cron
hltv-scraper watch
hltv-scraper watch --once --check

# Scan the database for anything out of place
hltv-scraper check

# Live and upcoming matches (e.g. tomorrow's, in your time zone, top-30 teams only)
hltv-scraper upcoming --date tomorrow --tz Europe/Berlin --top 30

# One or more match pages (print, or --save to the database)
hltv-scraper match https://www.hltv.org/matches/2394892/tyloo-vs-9z-iem-cologne-major-2026-stage-2

# Full incremental update: rankings -> new results -> match stats -> database.
# Run this on a schedule (cron / GitHub Actions / compose).
hltv-scraper update --top 200 --max-pages 1 --workers 2

# Backfill: every match of every team (not just the top 200) in a date range,
# 500 match pages per run - re-run until `hltv-scraper queue` shows nothing pending
hltv-scraper update --top 0 --start-date 2025-01-01 --end-date 2025-12-31 --max-pages 0 --limit 500

# Re-extract everything from the archived pages (no network), e.g. after a parser fix
hltv-scraper reparse

# Inspect / reset the scrape queue
hltv-scraper queue --show-failed
hltv-scraper queue --reset-failed

# Fantasy: save the draft page from your logged-in browser (Ctrl+S), then
hltv-scraper fantasy parse fantasy.html -o fantasy.csv   # inspect
hltv-scraper fantasy import fantasy.html                 # or the CSV
hltv-scraper spreadsheet 612 -o cologne.xlsx             # fantasy id from the URL

# Player performance ranking over the last 3 months, current top-20 teams
hltv-scraper performance --top 20 --min-maps 10 -o performance.csv

# Dump every table to CSV
hltv-scraper export -d data/export
```

`python -m hltv_scraper …` works too. Add `-v` for debug logging.

### Bundled SQL

`hltv_scraper/queries/` holds parameterised queries you can run with `Database.query(name, **params)`:
`match_history`, `winrate` (optionally head-to-head), `player_rating`, `fantasy_ratings`
(filters by opponent, fantasy teams only, and won or lost series) and `player_performance`.

```python
from hltv_scraper.db import Database
db = Database.from_config()
db.query("winrate", teamid=9565, mapid=None, opponentid=None, months=6)
```

## Player roles and AWP kills

Every scan also fills these extras (they never fail a scan):

- **`map_player_stats`**: per player and side (total / CT / T) from the map-stats scoreboard:
  kills, headshots, assists, flash assists, deaths, traded deaths, opening kills / deaths,
  multi-kill rounds, clutches, KAST, ADR, round swing, rating, and HLTV's eco-adjusted numbers.
- **`map_rounds`**: every round: half, winner, winner's side, how it was won (elimination,
  bomb, defuse, time). **`map_round_economy`**: each team's round start equipment value, buy
  type (pistol / eco / half_buy / full_buy) and whether it won the round (economy page).
- **`map_vetoes`** and `match_maps.start_ct` / `picked_by`: the veto in order, who picked each
  map and who started it on CT (match page; re-extracted from the archive for every stored match).
- **`map_headshots`**: kills and headshot kills per player and map from the map-stats pages,
  for every stored match, newest first; up to 400 pages and 10 minutes per scan. Failed pages are retried (1 h, then doubling up to daily), never dropped; each scan logs the coverage.
- **`player_roles`**: IGL / AWPer / ... for every player seen in the last 90 days, from
  [Liquipedia](https://liquipedia.net/counterstrike/) (HLTV has no roles), refreshed daily through
  its API within its terms (identifying User-Agent, one request per 2 s; content CC-BY-SA 3.0).
  Use rows with `team_match = true`: the Liquipedia page's team is the team the player last played for.
- **`player_weapon_kills`**: kills per weapon over the last 90 days from each player's HLTV weapon
  stats page; up to 300 players and 15 minutes per scan, each refreshed weekly.
- **`map_chances`**: HLTV's veto simulation for upcoming matches (the "Map chances" box: how likely each
  map is to be played at all, out of 1000 simulated vetoes), for every match with both teams known that
  starts within 48 h; read from its match page every scan when it starts within 6 h, every 3 h before that,
  until it starts (so the rows kept are the last projection before the match). **`map_chances_history`**:
  every value each map had (one row each time it moved). **`simulated_vetoes`** / **`simulated_veto_steps`**:
  the 3 likeliest simulated vetoes - maps played with the share of simulations that play exactly them, and
  each step with how often it happens just as shown. Up to 3 minutes per scan.
- **`player_series`** (view): one row per player and series - Map 1 / 2 / 3 kills and headshots in veto order, series score, maps in the series, Maps 1-2 and Maps 1-3 totals as played - for CS2 Scout.
- **`player_awp`** (view): one row per player with `kills`, `awp_kills`, `awp_share` and the roles.

`hltv-scraper roles`, `hltv-scraper weapons` and `hltv-scraper map-chances` run each step on demand
(`hltv-scraper map-chances URL` prints one match page's simulation without a database).

## CS2 pick'em lines (PrizePicks + Underdog)

`hltv-scraper props` reads the CS2 player props of both books, kills and headshots on Maps 1-2 by
default (`--market` and `--maps` change that; `--book prizepicks` or `underdog` reads one). No login,
browser or paid service:

- **PrizePicks**: league 265 of its projections API, from the first source that answers:
  1. `partner-api.prizepicks.com`: not behind the bot wall, answers cloud and GitHub Actions IPs
     (the host [enkday/prizepicks-data-mirror](https://github.com/enkday/prizepicks-data-mirror) and
     [ASuperior/esports-lines-dashboard](https://github.com/ASuperior/esports-lines-dashboard) use)
  2. `api.prizepicks.com`: the app's own host; DataDome answers datacenter IPs with a 403 captcha
  3. a relay, if you set one (`--pp-relay URL` or `PRIZEPICKS_RELAY_URL`, plus `PRIZEPICKS_RELAY_SECRET`):
     e.g. [hsudidhsu/prizepicks-relay](https://github.com/hsudidhsu/prizepicks-relay) deployed on
     Render, Railway or Fly, answering `GET <relay>/prizepicks/projections`

  If PrizePicks renumbers the CS2 league, the new id is looked up in `/leagues`. If the board has lines
  but none can be read (the format changed), that is an error, not an empty board. `--pp-file` reads a
  projections JSON saved from a browser.
- **Underdog**: its public API (`api.underdogfantasy.com/v1/over_under_lines?sport_id=CS`, ~50 KB).

Columns: `book, sport, league, player, team, opponent, matchup, stat, market, maps, line, odds_type,
higher, lower, start_time, line_id, updated_at`. `market` (kills / headshots) and `maps` (`1-2`, `1`,
`2`, `1-3`, ...) are read from the stat name. `odds_type` is `standard`, PrizePicks `goblin` / `demon`
(more only: `lower` is empty) / `promo`, or Underdog `alt` (`higher`/`lower` payout multipliers other
than `1.0`); `--standard-only` keeps standard lines. A side the book does not offer is empty: Underdog's
inactive options, PrizePicks goblins / demons and lines it marks More only.

```bash
hltv-scraper props --tz America/New_York -o data/cs2_props.csv
hltv-scraper props --book prizepicks --maps 1 2 1-2 --market kills
hltv-scraper props --history data/props --watch 1    # the receiver: see below
```

### The receiver: lines as soon as the board drops

`props --history DIR --watch 1` reads both books every minute until stopped and keeps these files
current:

| File | Contents |
|---|---|
| `scout.csv` | the board now, one row per line, with its bumps: `open_line` (first line seen), `prev_line`, `move` and `moved_at` (the latest bump), `moves` (how many), `first_seen` (when it went up, UTC), and `other_line` (the other book's standard line for the same player, market and maps) |
| `latest.csv` | the board now |
| `history.csv` | every line when first seen, plus a row each time its line or payouts move (`seen_at`, UTC) |
| `status.json` | per book: last read ok or not, lines, source used, last good read, last error |

A moved line replaces the old one everywhere. Bumps are followed per prop, not per `line_id`:
Underdog re-posts a moved line under a new id, sometimes with skewed payouts or with the start pushed
back a few minutes, so a prop is a book, player, market and maps in one match (same opponent, starts
within 3 hours); PrizePicks goblins, demons and promos (several can be up at once) are followed line
by line. Nothing stops it: one book failing never affects the other, a book that cannot be read keeps
its last board in `latest.csv` / `scout.csv` (matches that have not started) and is retried every
minute, and with no source answering it backs off to at most 5 minutes. Run it on any always-on machine:

```bash
docker compose up -d props                        # writes data/props/ (after cp .env.example .env)
# or without Docker (cron @reboot, systemd, tmux, Windows Task Scheduler ...)
hltv-scraper props --history data/props --watch 1 --tz America/New_York --maps 1-2 1-3 1 2
```

Exit status of a single read: 0 both books read, 3 one read and the other failed (its error is logged
as `ERROR <book>: ...`), 4 none read (1 and 2 mean the command itself failed).

### Grading

`hltv-scraper grade history.csv -o graded.csv` settles each prop at its closing number (the last line
seen before the match started; lines it replaced are not graded) against the HLTV stats in the
database: kills and headshot kills from the map-stats pages for Map 1, Map 2 and Map 3 in veto order
(kills fall back to the match page while a map-stats page is not scraped yet). Each line gets a
`status`:

- `graded`: `result` is higher, lower or push; `actual` is the total, `map_values` the per-map split
- `void`: the match had fewer maps than the line covers, or the player sat a map out
- `pending`: not played yet, or its stats are not scraped yet
- `no_match`: no HLTV match for the player within a day of the start, 2+ days later (most often
  neither team is in the tracked top 200)

The `props` workflow runs every few minutes: each run starts the next one about 2.5 minutes after it
ends, so a new board or a bumped line is saved within ~4 minutes (GitHub fired only 3 of 48 hourly cron
slots on 2026-12-03/04; the cron, the run after every scan, the status workflow and the heartbeat now
only restart the loop if it stops; the repository variable `PROPS_LOOP=off` stops it). Quick reads
save the board only; the run after every HLTV scan and the first one in each half hour also grade
(`props-db --no-grades` keeps the stored grades on a quick read). A full run reads both books, grades, and saves
`scout.csv`, `latest.csv`, `history.csv`, `graded.csv` and `status.json` to the `props-data` branch.
Each run also gives them to CS2 Scout through the shared database (`hltv-scraper props-db DIR`):
`prop_lines` (both books' boards with their moves and the other book's line; start times in UTC),
`prop_grades` (each prop's closing line settled against HLTV) and `prop_status` (per book: read ok,
source, last good read). A failure there opens its own alert; the branch is saved either way.
GitHub skips many scheduled runs, so the status workflow starts one whenever the last is over 70
minutes old. A book that cannot be read opens its own `scraper-alert` issue (closed again when it
answers) and fails the run after the other book is saved, so the status report and the auto-repair
routine see it; a failed grade opens one too. A crash, or a `props-data` branch that cannot be
fetched, saves nothing (a new history is started only when the branch does not exist). Optional repository secrets: `PRIZEPICKS_RELAY_URL`,
`PRIZEPICKS_RELAY_SECRET`. Hourly is what a private repository's Actions minutes allow; for
minute-by-minute lines run the receiver above.

## GitHub Actions

- `watch.yml`: scheduled scan + health check + alerts (see above). Optional secret `HLTV_DB_DSN`
  (e.g. `host=… port=5432 dbname=hltv user=hltv_writer password=… sslmode=require`) to write to your
  own Postgres (Neon, Supabase, a VPS…).
- `live-check.yml`: daily live scrape of rankings, results, a match page and the schedule with the
  `flaresolverr`, `camoufox` and `scrapling` backends, so layout or Cloudflare changes are caught early. A push to the default
  branch that changes page loading or parsing checks the `auto` backend only, to keep traffic to HLTV low.
- `tests.yml`: the test suite (offline fixtures + PostgreSQL) on every push.

## Development

```bash
pip install -e ".[dev,spreadsheet]"
pytest                                   # parser + pipeline tests (offline fixtures)
HLTV_TEST_DSN="host=localhost dbname=hltv_test user=postgres" pytest   # + database tests
```

Parsers are pure functions from HTML to dataclasses (`hltv_scraper/parsers/`), so a layout
change means saving the page into `tests/fixtures/`, adjusting a selector and running the tests.
`tests/fixtures/match_tyloo_9z.html` is trimmed from a real HLTV match page.

## Disclaimer

For personal and statistical use. Respect HLTV's terms of service and keep request rates
low (the defaults are deliberately gentle).

## License

GPL-3.0, as a derivative of OldFella/hltv_scraper.

## Backups

The `backup` workflow copies the database to GitHub every day (a release named
`backup-YYYY-MM-DD`: everything but the page archives; the archives too on Sundays). The last
10 are kept. `restore` (Actions -> restore -> Run) puts the newest one, or a chosen one, into the
database named by the `HLTV_DB_DSN` secret - a fresh database on a new host included.

