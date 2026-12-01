# Dota 2 collector (dltv.org)

`dota-collector` collects Dota 2 data from [dltv.org](https://dltv.org): live and upcoming
series, results, full series pages (games, per-player stats, draft, odds), the world ranking,
event pages and team pages. It writes everything to PostgreSQL.

It sits next to the HLTV scraper but stays separate from it:

- The code lives in its own package, `dota/`. It imports the HLTV page fetchers
  (`hltv_scraper.browser`) read-only, through `dota/hltv_bridge.py`. Nothing in `hltv_scraper/`
  was changed.
- The tables live in their own Postgres schema, `dota` by default. It is the same database as
  HLTV, so the same settings work. The collector never creates, changes or drops anything in
  `public` or in the HLTV tables, and it never runs HLTV's `init-db`.

## Install

```bash
pip install -e .                                    # adds the dota-collector command
pip install "scrapling[fetchers]" && scrapling install   # recommended browser backend
```

`python -m dota <command>` does the same as `dota-collector <command>`.

### Browser backend

DLTV does not use Cloudflare. It has its own bot check: a page titled "Checking your browser..."
or "Please confirm you are human", with a click check. **The collector never solves this
check.** When a backend gets the check page back, the collector treats it as blocked:

- `--browser auto` (the default) moves on to the next backend, in this order: `scrapling`,
  `flaresolverr`, `camoufox`, `uc`.
- A named backend tries once more, then stops with an error.

| Backend | Notes |
|---|---|
| `scrapling` | **Recommended.** It got through DLTV in testing. |
| `flaresolverr` | Needs a FlareSolverr server (`--flaresolverr-url` or `$FLARESOLVERR_URL`). |
| `camoufox`, `uc`, `selenium`, ... | Same setup as for HLTV (see README, "Browser backends"). |

If you are blocked, try these:

1. Use `--cookies FILE`. Open dltv.org in your own browser and pass the check. Then export the
   dltv.org cookies as a JSON list (the same format hltv-scraper uses) and pass that file.
2. Use a proxy, with `--proxies FILE` (one `host:port[:user:pass]` per line).
3. Use another backend (`--browser camoufox`, ...), or `--headful`.
4. Slow down with `--delay MIN MAX` (default `1.0 2.5` seconds).

Every command that fetches pages accepts the same browser flags as hltv-scraper:
`--browser`, `--headful`, `--proxies`, `--user-agents`, `--cookies`, `--delay MIN MAX`,
`--timeout` (default 45) and `--flaresolverr-url`.

### Database settings

These are the same as hltv-scraper, with one extra option:

- `DOTA_DB_DSN="host=... dbname=... user=... password=..."`. If it is set, it wins.
- Otherwise the collector uses hltv-scraper's settings: `--config database.ini`, `HLTV_DB_DSN`,
  or `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD`.
- `--schema NAME` picks the schema. The default is `dota`. It must match `^[a-z_][a-z0-9_]*$`, and `public`, `information_schema` and `pg_*` are refused, so Dota tables never land next to HLTV's.

`--config`, `--schema` and `-v` can go before or after the command.

## Commands

```bash
dota-collector init-db                          # create schema "dota" and its tables (idempotent)

dota-collector upcoming                         # print live + upcoming series (times in UTC)
dota-collector upcoming --tz Europe/Berlin --no-tbd --event dreamleague-season-30
dota-collector upcoming --output upcoming.csv --save   # CSV (with URLs) + store the listing

dota-collector results                          # newest results page
dota-collector results --pages 3 --output results.csv --save
                                                # "ended" is the series END time (DLTV shows it)

dota-collector series 429156                     # summary of one series page
dota-collector series https://dltv.org/matches/429135/zero-tenacity-vs-potn9ki-esports-pro-circuit-season-4 --json
dota-collector series 429156 429135 --save --archive   # store (+ gzipped HTML in raw_pages)

dota-collector ranking                          # DLTV world ranking (50 teams)
dota-collector ranking --output ranking.csv --save

dota-collector event dreamleague-season-30 [--json] [--save]
dota-collector team aurora [--json] [--save]

dota-collector fetch https://dltv.org/matches /matches/429156 --out pages/   # raw HTML (fixtures)

dota-collector update                           # one collection cycle (see below)
dota-collector update --pages 5 --workers 2 --limit 100 --ranking-every 12

dota-collector watch                            # update every 5 minutes until Ctrl+C / SIGTERM
dota-collector watch --interval 10 --duration 600
dota-collector watch --once
```

Exit codes: 0 means OK. 1 means some pages failed. 2 means blocked, a configuration error, or a
database error. The error message says what to do next.

### What `update` does

1. **Listings.** It reads `/matches` (live and upcoming) and `/results`. DLTV ignores `?page=N`
   and pages its results by date, so the collector follows the page's "Go to <day>" link. It
   reads up to `--pages` result pages and stops early on a page with nothing new (nothing that
   is not already stored as finished). Rows are upserted into `listed_matches`.
2. **Ranking.** It scrapes the ranking when the last one is more than `--ranking-every` hours
   old (default 24; `0` turns it off). The time of the last scrape is kept in
   `scraper_state`.
3. **Series pages.** It scrapes every series that is due:
   - listed as finished but not yet stored as finished with at least one game;
   - live, or started but not finished, so the page is refreshed every cycle until it ends.

   Finished series go first, newest first. `--limit N` caps the number of pages per cycle.
   `--workers N` runs N browsers in parallel; all database writes still happen on one
   connection.
4. **Retries and errors.**
   - Each page is retried `--retries` times (default 2), with a growing pause.
   - A failure is counted in `scrape_status`. After `--max-attempts` failures (default 5),
     the series is skipped. A success resets the count.
   - Being blocked by the bot check does not count as a failure. The cycle stops and the
     series stays due for the next run.

Saving a series replaces its games, player lines, draft and odds, so you can scrape it again
safely.

### Scheduling

- Long-running: `dota-collector watch --interval 5` (for example in `tmux`, a systemd service,
  or a container). The first SIGINT/SIGTERM starts no new series page and exits after the current cycle; a fetch that fails after it (Ctrl+C also kills the browser) is not counted as a failed attempt. A second signal exits at once.
- Cron: `*/10 * * * * cd /path/to/hltv-scraper && dota-collector update --pages 2 >> dota.log 2>&1`
- A failed or blocked cycle in `watch` is logged, and the loop keeps going.

## Database layout (schema `dota`)

| Table | Key | What |
|---|---|---|
| `listed_matches` | series_id | Every row seen on /matches and /results. Columns: status (`upcoming`/`live`/`finished`, never goes backwards), `scheduled_at` (planned start), `ended_at` (end time from results), score, format, stage, `live_map`. |
| `series` | series_id | Series page: status, best_of, teams, score, event (id, slug, name, tier, stage, group), `started_at`, `ended_at`. |
| `series_players` | series_id, slot | Series lineups (role 1-5, stand-in). |
| `games` | map_id | One row per finished game. Aborted or remade games are left out. Columns: number, Valve `steam_match_id`, radiant/dire/winner team ids, kills, duration, first blood, MVP. |
| `game_players` | map_id, slot | Per-player line: hero, K/D/A, net worth, LH/DN, GPM/XPM, damage, heal, KP%, items, backpack, neutral item, scepter, shard. |
| `draft` | map_id, pick_order | Picks and bans in order: side, team, hero. |
| `odds` | series_id, platform_id, market_code | Bookmaker odds DLTV shows. |
| `teams`, `players`, `events` | DLTV ids (event: slug) | Upserted from every page. |
| `rankings` | ranked_on, rank | Weekly DLTV ranking. |
| `scrape_status` | series_id | Attempts, last error, last success. |
| `raw_pages` | url | Gzipped HTML (`series --save --archive`), for re-parsing without fetching again. |
| `scraper_state` | key | Collector state (`ranking_scraped_at`). |

All times are `timestamptz` in UTC.

## Example queries

```sql
SET search_path TO dota;

-- Recent results with map count
SELECT s.ended_at, s.team1_name, s.score1, s.score2, s.team2_name, s.event_name,
       count(g.*) AS games
FROM series s LEFT JOIN games g USING (series_id)
WHERE s.status = 'finished'
GROUP BY s.series_id ORDER BY s.ended_at DESC LIMIT 20;

-- Upcoming in the next 24 h
SELECT scheduled_at, team1, team2, format, event
FROM listed_matches
WHERE status = 'upcoming' AND scheduled_at < now() + interval '1 day'
ORDER BY scheduled_at;

-- Most picked heroes and their win rate over the last 30 days
SELECT d.hero, count(*) AS picks,
       round(avg((g.winner_team_id = d.team_id)::int) * 100, 1) AS win_pct
FROM draft d JOIN games g USING (map_id) JOIN series s ON s.series_id = g.series_id
WHERE d.action = 'pick' AND s.ended_at > now() - interval '30 days'
GROUP BY d.hero ORDER BY picks DESC LIMIT 20;

-- A player's average line
SELECT nickname, count(*) AS games, round(avg(kills), 1) AS k, round(avg(deaths), 1) AS d,
       round(avg(assists), 1) AS a, round(avg(gpm)) AS gpm
FROM game_players WHERE slug = 'ark' GROUP BY nickname;

-- Series that keep failing
SELECT series_id, attempts, last_error, last_attempt_at FROM scrape_status
WHERE attempts > 0 ORDER BY attempts DESC;
```

From Python:

```python
from dota.store import DotaStore
with DotaStore.from_config() as store:
    df = store.frame("SELECT * FROM rankings WHERE ranked_on = (SELECT max(ranked_on) FROM rankings)")
```

## Tests

```bash
pytest tests/test_dota_*.py                      # parsers, bridge, store, collector
HLTV_TEST_DSN="host=localhost user=postgres password=postgres dbname=hltv_test" pytest -q
```

The collector tests serve the fixture pages in `tests/fixtures/dota/` through a fake fetcher.
The Postgres tests create a throwaway `dota_test_*` schema and drop it afterwards.
