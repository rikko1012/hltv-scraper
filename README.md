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
- Docker Compose stack (Postgres + FlareSolverr + scraper) and GitHub Actions for tests,
  scheduled scraping and a weekly live check

## Install

```bash
git clone https://github.com/rikko1012/hltv-scraper.git
cd hltv-scraper
python -m venv .venv && source .venv/bin/activate
pip install -e ".[spreadsheet]"

# plus one browser backend, e.g. the default:
pip install "camoufox[geoip]" && python -m camoufox fetch
```

### Browser backends

Choose one with `--browser`:

| Backend | Install | Notes |
|---|---|---|
| `camoufox` (default) | `pip install "camoufox[geoip]"` then `python -m camoufox fetch` | Patched Firefox with fingerprint spoofing |
| `scrapling` | `pip install "scrapling[fetchers]"` then `scrapling install` | Solves the Cloudflare Turnstile itself |
| `flaresolverr` | `docker run -d -p 8191:8191 ghcr.io/flaresolverr/flaresolverr` | Browser runs in a separate service, best for servers and CI. Set `FLARESOLVERR_URL` if it is not on localhost |
| `uc` | `pip install undetected-chromedriver` + Chrome | undetected-chromedriver |
| `firefox` | Firefox + geckodriver | Plain Selenium; often blocked |

Shared options: `--headful` (show the window), `--proxies proxies.txt` (`host:port[:user:pass]`
per line, one picked at random per browser), `--user-agents ua.json` (list of strings or
`[{"ua": …}]`), `--cookies cookies.json` (e.g. your HLTV autologin cookie), `--delay MIN MAX`
(random pause between page loads, default 1–2.5 s), `--timeout`.

If you get blocked, try another backend, add a residential proxy, or lower `--workers`.

## Recovery: nothing gets lost

- **Scrape queue**: every match found on the results pages is written to `scrape_queue`
  before anything is scraped. A match leaves the queue only once its data is stored, so a
  crash, a Cloudflare block or a killed run just means the next `update` continues where it
  stopped. Failing matches are retried on up to `--max-attempts` runs (default 5).
- **Retries within a run**: each match page is retried `--retries` times (default 3) with a
  fresh browser and a growing pause.
- **Raw page archive**: the HTML of every match page (scripts and styles stripped, gzipped)
  is kept in `raw_pages`. If HLTV changes its layout or the parser learns new fields,
  `hltv-scraper reparse` rebuilds all data from the archive without touching HLTV.
- **Transactions**: each match is written in one transaction, so there are no half-stored matches.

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

## Usage

```bash
# Current Valve rankings (print, write CSV, and/or store)
hltv-scraper rankings -d data/team_rankings --save

# Latest results between the top 30 teams, 3 pages deep
hltv-scraper results --top 30 --max-pages 3 -o data/results.csv

# Live and upcoming matches (e.g. tomorrow's, in your time zone, top-30 teams only)
hltv-scraper upcoming --date tomorrow --tz Europe/Berlin --top 30

# One or more match pages (print, or --save to the database)
hltv-scraper match https://www.hltv.org/matches/2394892/tyloo-vs-9z-iem-cologne-major-2026-stage-2

# Full incremental update: rankings -> new results -> match stats -> database.
# Run this on a schedule (cron / GitHub Actions / compose).
hltv-scraper update --top 100 --max-pages 1 --workers 2

# Backfill: every match of every team (not just the top 100) in a date range,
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

## Scheduled scraping with GitHub Actions

`.github/workflows/scrape.yml` runs `update` every 6 hours with a FlareSolverr service.
Add a repository secret `HLTV_DB_DSN` (e.g. `host=… port=5432 dbname=hltv user=hltv_writer password=… sslmode=require`)
pointing at a Postgres that GitHub can reach, such as Neon, Supabase or your own VPS.

`.github/workflows/live-check.yml` scrapes live pages with the `flaresolverr`,
`camoufox` and `scrapling` backends each week (and on demand), so layout or Cloudflare
changes show up before they break your data.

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
