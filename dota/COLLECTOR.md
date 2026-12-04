# Dota 2 collector (dltv.org)

`dota-collector` collects Dota 2 data from [dltv.org](https://dltv.org): live and upcoming
series, results, full series pages (games, per-player stats, draft, odds), the world ranking,
event pages and team pages. It writes everything to PostgreSQL.

It sits next to the HLTV scraper but stays separate from it:

- The code lives in its own package, `dota/`. It imports the HLTV page fetchers
  (`hltv_scraper.browser`) read-only, through `dota/hltv_bridge.py`. Nothing in `hltv_scraper/`
  was changed.
- It connects with its own login, named by `DOTA_DB_DSN` (or `--config FILE`), and never with the
  HLTV scraper's database settings (`HLTV_DB_DSN`, `DB_HOST`, ...). The recommended setup is the
  HLTV database on Render with a separate `dota_writer` login that owns the `dota` schema and has
  no rights on any HLTV table (see "Sharing the HLTV database" below).
- Inside that database the tables live in their own Postgres schema, `dota` by default. Even
  when pointed at a shared server, the collector never creates, changes or drops anything in
  `public`, and it never runs HLTV's `init-db`.
- It runs unattended through its own GitHub workflows (`dota-*.yml`), alert kinds, data branch
  and backups, none of which touch the HLTV ones (see "Running unattended").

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

- `DOTA_DB_DSN="host=... dbname=... user=... password=..."`. If it is set, it wins.
- Otherwise `--config FILE`: an ini file with a `[postgresql]` section (same format as
  `database.ini.example`, but pointing at the Dota database).
- Nothing else. Without either, every database command stops with "set DOTA_DB_DSN (or pass
  --config) ..." (exit code 2). There is deliberately **no** fallback to `HLTV_DB_DSN`,
  `DB_HOST` / `DB_*` or HLTV's `database.ini`.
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

dota-collector enrich                           # OpenDota lanes / 10-minute numbers for stored games
dota-collector enrich --limit 20                # (at most N OpenDota requests; default 60)
dota-collector early-refill [--limit N]         # 10-minute gold lead / kills for older games, from raw_pages

dota-collector backfill-players                 # a year of series for every active player (resumable)
dota-collector backfill-players --shard 0/2 --max-minutes 300 --enrich 1400
dota-collector backfill-status                  # its progress

dota-collector check                            # health report (exit 1 if an error-level check fails)
dota-collector check --markdown health.md --stale-hours 6 --max-attempts 5
dota-collector export --out csv/                # the stored data as CSV files
```

Exit codes: 0 means OK. 1 means some pages failed (for `check`: an error-level check failed). 2 means blocked, a configuration error, or a
database error. The error message says what to do next.

### What `update` does

1. **Listings.** It reads `/matches` (live and upcoming) and `/results`. DLTV ignores `?page=N`
   and pages its results by date, so the collector follows the page's "Go to <day>" link. It
   reads up to `--pages` result pages and stops early on a page with nothing new (nothing that
   is not already stored as finished). Rows are upserted into `listed_matches`.
2. **Ranking.** It scrapes the ranking when the last one is more than `--ranking-every` hours
   old (default 24; `0` turns it off). The time of the last scrape is kept in
   `scraper_state`.
3. **History backfill** (`dota/history.py`, database store only). Each cycle walks a few more
   result date pages back in time, until six calendar months before its first run, and adds
   their rows to `listed_matches` so step 4 scrapes them. A DLTV date page shows the six days up
   to its date and its "Go to" link steps back three days, so pages overlap and leave no gaps.
   Per cycle it reads at most 10 pages or 90 seconds, and it fetches nothing while 100 or more
   series are already due (the check runs before each page, so one page can overshoot by a
   page's worth). Its cursor is saved in `scraper_state` (`history_backfill_v1`) after each
   page, and once the six-month floor is reached it stops for good (`index_complete`). Rows in
   an "Unknown Date" group (old pages have one: a finished series DLTV has no time for) are
   skipped, since they cannot be placed against the floor. Any error (bot check, odd page)
   leaves the cursor where it was and never fails the cycle: the summary gets
   `history: {"error": ...}`, `history_error_since` records when the failures began (cleared by
   the next clean step), and `check` warns (`history_stalled`) after 24 h of failures.
4. **Series pages.** It scrapes every series that is due:
   - listed as finished but not yet stored as finished with at least one game;
   - live, or started but not finished, so the page is refreshed every cycle until it ends.

   Finished series that ended in the last 7 days go first (newest first), then live ones, then
   older finished ones (the history backlog). On the first backfill cycles, recent results the
   history adds can therefore hold live series back for a cycle or two. `--limit N` caps the
   number of pages per cycle.
   `--workers N` runs N browsers in parallel; all database writes still happen on one
   connection.
5. **Retries and errors.**
   - Each page is retried `--retries` times (default 2), with a growing pause.
   - A failure is counted in `scrape_status`. After `--max-attempts` failures (default 5),
     the series is skipped, except for one more try a day while it is less than 14 days old
     (so a parser fix, or a page DLTV repairs later, is picked up without manual SQL). A
     success resets the count.
   - Being blocked by the bot check does not count as a failure. The cycle stops and the
     series stays due for the next run.

6. **OpenDota enrichment** (`--enrich N`, default 40; `0` turns it off). Last, the cycle fetches
   OpenDota data for up to N finished games, capped at 3 minutes; see
   [Model data](#model-data-opendota-lanes-first-seen-times-snapshots). Its errors never fail
   the cycle.

Saving a series replaces its games, player lines, draft and odds, so you can scrape it again
safely. The first-seen times and the snapshot tables survive that (see Model data).

At the end of every cycle (also each cycle of `watch`) the collector writes to `scraper_state`:
`update_finished_at`, `update_summary` (JSON) and, when the cycle went well, `update_succeeded_at`.
A cycle went well unless the bot check stopped it or every series page it tried failed. A bot
check on the listings themselves aborts the cycle before anything is recorded.
`listing_saved_at` is written as soon as the listings are stored.

### `check`: health report

`dota-collector check` reads the database only (no browser) and prints one line per check.

| Check | Severity | Fails when |
|---|---|---|
| `stale_update` | error | no successful cycle recorded, or the last one is older than `--stale-hours` (default 6) |
| `stale_listing` | error | /matches + /results not stored for `--stale-hours` |
| `failed_series` | error | listed finished series that reached `--max-attempts` failures (default 5) in the last 24 h; it clears by itself after a day, so one dead page raises one alert that closes again |
| `given_up_series` | warning | listed finished series that failed `--max-attempts` times or more (retried once a day) and are still not stored |
| `due_backlog` | warning | more than `--backlog` (default 50) series pages due |
| `game_player_count` | error | games stored with some player lines but not exactly 10 (a game with none is DLTV not having its stats; see the next row) |
| `games_without_stats` | warning | games still without any player line 3 days after the series ended (DLTV never published them; rechecked every 6 h until then) |
| `zero_game_series` | warning | finished series with no game that ended more than 2 days ago |
| `draft_null_hero` | warning | draft actions whose hero could not be named |
| `stale_ranking` | warning | no ranking, or the latest is more than 8 days old |
| `stuck_upcoming` | warning | listed series still "upcoming" 12 hours after their start time |
| `history_stalled` | warning | the six-month history backfill has failed on every cycle for more than 24 h (`history_error_since` in `scraper_state`) |
| `backfill_stalled` | warning | the one-year player backfill has queued series pending and none was done for 48 h (only once its queue has rows) |
| `early_game_missing` | warning | finished games of series started in the last 365 days with a `steam_match_id` and all three early-game columns NULL, except series whose early refetch is done (only listed when there are any; see "Early game at 10:00") |
| `opendota_stalled` | warning | games wait for OpenDota data and no OpenDota match was fetched for 24 h (`opendota_ok_at` in `scraper_state`; before the first fetch ever: games first stored more than 24 h ago still wait) |

The exit code is 1 when any error-level check fails; warnings alone exit 0. `--markdown FILE`
also writes the report (`# Dota collector health`, the table, a summary line and the latest
series past `--max-attempts`), which the workflow posts as the alert issue body. The same checks
are available from Python: `dota.health.health_check(store, stale_hours=6, max_attempts=5)`.

### `export`: CSV files

`dota-collector export --out DIR` writes `upcoming.csv` (live and upcoming listed series, live
first), `results.csv` (finished listed series, newest first), `series.csv`, `games.csv`,
`game_players.csv` (items and backpack as `a|b|c`), `draft.csv` and `ranking.csv` (the latest
ranking only). Times are UTC.

### Scheduling

- Long-running: `dota-collector watch --interval 5` (for example in `tmux`, a systemd service,
  or a container). The first SIGINT/SIGTERM starts no new series page and exits after the current cycle; a fetch that fails after it (Ctrl+C also kills the browser) is not counted as a failed attempt. A second signal exits at once.
- Cron: `*/10 * * * * cd /path/to/hltv-scraper && dota-collector update --pages 2 >> dota.log 2>&1`
- A failed or blocked cycle in `watch` is logged, and the loop keeps going.

## Running unattended

The Dota side runs on its own, like the HLTV scraper, through its own GitHub workflows. They share
nothing with the HLTV ones: their own concurrency group (`dota-watch`), data branch
(`dota-data`), release tags (`dota-backup-*`), alert label and kinds, and database secret. They never read
`HLTV_DB_DSN`, never push to `data` or `status`, and never list or delete HLTV's `backup-*`
releases.

| Workflow | When | What |
|---|---|---|
| `dota-watch.yml` | every 2 hours at :23 on odd hours (`23 1-23/2 * * *`), manual, or a push that changes it | `init-db`, one `watch --once --browser auto --workers 1 --limit 90 --enrich 40` cycle (tried twice, the second try with `--enrich 0`; a cycle in which every series page fails counts as failed), `check --markdown health.md`; in repo mode also saves the database to `dota-data`. Manual runs take a `pages` input to read that many older result pages first (rarely needed: each cycle also walks the six-month history). |
| `dota-live-check.yml` | daily, manual, or a push that changes `dota/` | Fetches the real /matches, /results, /ranking and a finished series and checks the parsed numbers (`python -m dota.live_check`). No database. Pages and JSON are uploaded as an artifact. |
| `dota-backup.yml` | daily | With `DOTA_DB_DSN` set: `pg_dump` of the `dota` schema (without `raw_pages`) to a release `dota-backup-YYYY-MM-DD`, keeping the last 10. In repo mode there is nothing to dump: the `dota-data` branch is the backup. Both modes also check that a scan succeeded in the last 8 hours and open `dotascan` if not, so a schedule that silently stops is noticed. |
| `dota-backfill.yml` | every 6 hours at :41 (`41 */6 * * *`), manual (`days`, `shards`, `max_minutes`), or a push to a `claude/dota-backfill*` branch | Needs `DOTA_DB_DSN`. `init-db`, then two shards of `backfill-players --shard i/2 --max-minutes 300` side by side (shard 0 with `--enrich 1400`), then `backfill-status`. See "One-year player backfill". |
| `dota-restore.yml` | manual | Puts a `dota-backup-*` release (default: the newest) back into the `DOTA_DB_DSN` database: drops the `dota` schema and restores it in one transaction (a failed restore leaves the old schema); the next scan's `init-db` adds tables newer than the backup. Waits for a running scan (same concurrency group). |

The scan schedule never overlaps HLTV's watch (`7 */2 * * *`, even hours). The jobs are kept
lean because private repositories have limited Actions minutes: no FlareSolverr service
container (DLTV is not behind Cloudflare; `--browser auto` tries Scrapling, then Camoufox) and
step timeouts (scan 35 min, backfill 20, save 10). The job timeout (60 min, 80 with a backfill)
is above their sum, so a slow run fails a step and alerts rather than being cancelled.

**Catch-up.** In this private repository GitHub drops most `schedule:` runs (`dota-watch.yml`
had no scheduled run at all in its first day on the default branch, and `dota-backup.yml`'s daily
cron never fired). HLTV copes the same way through `status.yml` and `scripts/catch_up.py`; the Dota
side has `dota-catch-up.yml`, which runs after workflows that do run (`watch`, `status`, `props`,
`live-check`, `tests`, `dota-live-check`, `dota-props`, `dota-watch`), hourly at :47 and by hand.
It runs `python3 dota/catch_up.py` (standard library only, no pip install): for `dota-watch.yml`
(newest run on the default branch older than 2.5 hours) and `dota-backup.yml` (older than 26
hours) it dispatches one run, unless a run of that workflow is already queued or running. Runs on
other branches do not count. A failed GitHub request fails the job with `::error::` and
dispatches nothing; a failed dispatch is not retried until the next invocation re-reads the runs.
It never dispatches HLTV workflows, holds only `actions: write` and `contents: read`, and is not
triggered by `dota-status` (which runs after it), so the two cannot chain.

**Schedules only run from the default branch.** GitHub starts `schedule:` triggers from the
workflow files on the default branch only, so the Dota workflows run on their own only once
they are merged there. A push-triggered run (a change to `dota-watch.yml`, or to `dota/` for the
live check) runs on whatever branch was pushed, so a fix can be tried before merging.

### Where the data lives

- **`DOTA_DB_DSN` repository secret set** (recommended): that PostgreSQL holds the `dota` schema,
  normally the HLTV database on Render with its own `dota_writer` login (see "Sharing the HLTV
  database"). `dota-backup.yml` makes the daily backups of the `dota` schema.
- **No secret (repo mode)**: each scan starts the runner's own PostgreSQL
  (`bash scripts/local-postgres.sh dota`, `host=localhost dbname=dota user=postgres`), restores
  `dota.dump` from the `dota-data` branch (`pg_restore --no-owner --clean --if-exists`), runs the
  scan, and saves the result back as a fresh single commit force-pushed to `dota-data`:
  `dota.dump` (`pg_dump -Fc --no-owner -n dota`, without the `raw_pages` HTML), a README,
  `health.md`, `last_success.txt` (end of the last successful scan, read by `dota-backup`) and
  `csv/` (from `dota-collector export`). The run starts empty only when `git ls-remote` says the
  branch does not exist; if GitHub cannot be reached (after retries) the restore step fails, the
  scan and the save are skipped and `dotascan` is opened, so a network error never overwrites the
  branch with an empty database. The branch has no history, so it does not
  grow. To use the data locally: `git fetch origin dota-data && git show FETCH_HEAD:dota.dump >
  dota.dump && pg_restore --no-owner -d <your db> dota.dump`, or just read the CSVs.

### Alerts

Problems open a GitHub issue labelled `dota-alert` through `dota/alert.sh`, comment on it while
they last, and close it automatically once the same step succeeds again (each kind on its own:
a health error does not keep a scan alert open). `dota/alert.sh` is a Dota-only copy of
`scripts/alert.sh` with its own label: HLTV's `status` workflow lists every open
`scraper-alert` issue into `status/alerts.md` for its auto-repair routine, and a Dota problem
must never show up there.

| Kind | Opened by | When |
|---|---|---|
| `dotascan` | `dota-watch`, `dota-backup` | the scan failed twice (bot check on every backend, every series page failing after a layout change), ran out of time or could not start (including the `dota-data` branch being unreachable); or `dota-backup` found no successful scan for 8 hours |
| `dotahealth` | `dota-watch` | `dota-collector check` found an error-level problem; the issue body is `health.md` |
| `dotalive` | `dota-live-check` | a scheduled or manual live check failed (a push only fails the run) |
| `dotabackfill` | `dota-backfill` | no shard of a backfill run succeeded (blocked by the bot check for the whole run, a setup step failed, or the database was unreachable) |
| `dotabackup` | `dota-backup`, `dota-watch` | the daily backup could not be made or saved; in repo mode, the scan's database could not be saved to `dota-data` |

The label and the kinds never match HLTV's (`scraper-alert`; `scan`, `health`, `live`, ...), so a
Dota alert never closes or comments on an HLTV one, and the other way round. Turn on notifications for issues in
the repository to get them by e-mail.

### Always-on server

Instead of (or next to) the workflows, `docker-compose.dota.yml` runs the collector on a server
of your own: its own Postgres (`dota-db`, port 5433 on 127.0.0.1) and `dota-watcher`, which runs
`watch --interval 5`. It is a separate compose project (own name, volume and network) built from
`Dockerfile.dota`, so starting or removing it never touches the HLTV stack in
`docker-compose.yml`.

```bash
docker compose -f docker-compose.dota.yml up -d
docker compose -f docker-compose.dota.yml logs -f dota-watcher
docker compose -f docker-compose.dota.yml run --rm dota-check          # health report
docker compose -f docker-compose.dota.yml run --rm dota-check export --out /app/data/dota
```

Do not run the server and the repo-mode workflow against two different databases at once
unless you mean to: each keeps its own copy. To have both, point the `DOTA_DB_DSN` secret at the
server's database (reachable from GitHub) and let the workflows only check and back it up, or
disable `dota-watch.yml`.

### Sharing the HLTV database

Dota lives in the same Render PostgreSQL as the HLTV data, in its own `dota` schema, under its
own login. To turn it on, add one repository secret:

```
DOTA_DB_DSN = postgresql://dota_writer:<a new password>@<the HLTV Render host>:5432/<the HLTV database name>
```

Use the host, port and database name of the existing `HLTV_DB_DSN`, a new user name (such as
`dota_writer`) and a new password. Nothing has to be created by hand: the next `dota-watch` run
finds that the login cannot open its schema, runs `python -m dota.db_setup` once through the HLTV
connection (in that one step only) and goes on. The setup:

- creates the login, or resets its password to the one in the secret;
- makes it the owner of the `dota` schema, and of nothing else. It has no rights on any HLTV
  table and cannot create anything in `public`. The setup warns if `PUBLIC` grants would still
  let it reach a table outside `dota`;
- caps it at 8 connections, a 2-minute statement timeout and a 1-minute idle-in-transaction
  timeout, so a stuck Dota run can never hold locks or connections the HLTV scraper needs;
- makes the HLTV user a member of the Dota role. That is what keeps HLTV's workflows working
  unchanged: its daily backup `pg_dump`s the whole database and its restore `pg_restore`s the
  whole database, both as the HLTV user, and both need to read and replace the `dota` schema.

What sharing means for HLTV, all checked against a rehearsal with non-superuser roles:

- **Backups.** HLTV's daily backup now also contains the `dota` schema. Its
  `--exclude-table-data=raw_pages` only matches HLTV's own table, so Dota's page archive is in
  the dump too. That is why Dota keeps only the last 30 days of pages (`RAW_PAGES_KEEP_DAYS`,
  pruned every cycle): around 100 MB at most.
- **Archive limit.** HLTV stops archiving its own pages once `pg_database_size()` of the whole
  database passes `HLTV_ARCHIVE_LIMIT_GB` (12 GB by default). Dota's data counts toward that, but
  at its size (a few MB per day of parsed data plus the bounded page archive) it moves the
  database from 3.8 GB toward the limit only slowly; `dota-collector check` and the Render
  dashboard show the growth.
- **An HLTV restore** puts the `dota` schema back as it was in that HLTV backup, owned by the
  HLTV user. The next `dota-watch` run notices the login lost access, runs the setup again
  (which hands the schema back) and carries on; series scraped since that backup are fetched
  again as they come up.
- **Load.** The scan: one connection, one series page at a time, at most 100 series pages per
  run, every 2 hours. While the one-year player backfill runs (`dota-backfill.yml`), two more
  connections, each writing one series page about every 8 seconds; it stores no page HTML.

`dota-backup.yml` and `dota-restore.yml` dump and restore only the `dota` schema, as the Dota
login, so they never touch HLTV data.

To run the setup by hand (for example from your own computer):

```
ADMIN_DSN="<the HLTV connection>" DOTA_DB_DSN="<the Dota connection>" python -m dota.db_setup
```

## One-year player backfill

**What.** `dota-collector backfill-players` stores every series of the last `--days` (365) for
every active player, so the grader has a year of per-game lines (kills, deaths, assists, heroes,
and OpenDota lanes) for each player on the board. The scan only stores what /results shows from
now on, and its own history walk (`dota/history.py`) only indexes six months of result dates.

- **Active players:** a DLTV slug, and a stored series that started or ended in the last
  `--active-days` (60), or a name on the latest PrizePicks Dota board (`prizepicks_board_v1`)
  that matches exactly one stored player's nickname (NFKC + casefold, as the grader matches).
  A board name without a stored player, or with two, is skipped: slugs are never guessed.
  Board players are walked first, then the most recently active.
- **Walk:** each player's DLTV match history (`dltv.org/players/<slug>/matches?page=N`, 30
  series a page, newest first) from its checkpoint until a series older than the cutoff or the
  last page. Upcoming rows are skipped. After every page its series go into `backfill_queue`
  and only then does `player_backfill.next_page` move, so a run can stop anywhere. A player
  completed more than `--refresh-after` (7) days ago is topped up from page 1 and stops at the
  first series it already has that is older than 2 days. A longer `--days` reopens a completed
  player where it stopped.
- **Drain:** after each player, the queued series of this shard, newest first, through the same
  path as `update` (series page, `parse_series`, `save_series`, `scrape_status`), without
  keeping the page HTML (a year of pages would bloat a database shared with HLTV). A series
  already stored finished with a game is marked done without a request; one that is not
  finished yet (live) is retried by a later run; each is tried once per run and given up after
  4 attempts (`last_error` kept).
- **Early-game refetch:** once this shard's drain has gone through its whole queue (every pending
  series tried this run), in what is left of the DLTV budget (the OpenDota reserve stays
  untouched). See "Early-game refetch" below.
- **Bot check:** the browser is closed and a fresh one starts after 90 s, then 180 s, ... up to
  10 minutes, for as long as the time budget allows. The check is never solved. A run blocked
  from start to end exits 2.
- **Shards and budget:** `--shard i/n` splits players and queued series by a stable hash of the
  id; each shard uses one browser and one database connection. `--max-minutes` (300) is the
  budget of the whole command; `--max-players` / `--max-series` cap a (test) run.
- **OpenDota:** `--enrich N` (default 0) then fetches OpenDota data for the stored games, at most
  N requests per UTC day for all backfill runs together (`backfill_opendota_day`), paced like
  `enrich` and stopped by a long Retry-After. The free tier allows about 2000 requests a day and
  each `dota-watch` scan uses up to 40 (480 a day), so the workflow passes 1400, in shard 0 only.
  Expect the OpenDota part to take more days than the DLTV part: a year is roughly 2-3 games per
  series.

### Early-game refetch

Games stored before the early-game columns existed have `games.radiant_gold_lead_10`,
`radiant_kills_10` and `dire_kills_10` all NULL, and most no longer have an archived page
(`raw_pages` keeps 30 days), so `early-refill` cannot help them. Each backfill run therefore goes
**walk -> main drain -> early refetch -> OpenDota**:

1. **Archived pages first:** this shard's finished series of the last `--days` (365, by
   `series.started_at`) with a game whose three columns are all NULL and that still have a page in
   `raw_pages` go through `early.refill` (no network). A series whose archived page is the one its
   row was stored from (`raw_pages.fetched_at >= series.scraped_at`) and that still has such a game
   after the parse is marked done `no data` in `early_refetch` right away, so it is never fetched
   once its page is pruned. Likewise the main drain marks a finished series it just stored that
   still has such a game (its page was parsed with the charts): no second request for that page.
2. **Queue:** the rest (no archived page) go into `early_refetch` (`INSERT ... ON CONFLICT DO
   NOTHING`, so a series is queued once; a done or given-up one is never queued again). Live or
   upcoming series are not queued.
3. **Fetch:** this shard's not-done rows, newest series first, through the same browser session as
   the drain (same bot-check cool-downs of 90 s doubling to 10 minutes, same time budget, same 2
   retries a page). Right before its request a series whose games got their numbers meanwhile (the
   scan, `early-refill`) is marked done `already filled` without a request. The page is parsed with
   `dltv.parse_series` and **only the three columns** are written, only for games already stored
   and only where all three are still NULL
   (`UPDATE games SET ... WHERE series_id = .. AND map_id = .. AND <all three NULL>`): no
   `save_series`, nothing in `series`, `players`, `series_players`, `game_players`, `draft`, `odds`,
   `raw_pages` or `scrape_status` changes.
4. **Result** (`early_refetch.result`, with `done_at`): `filled N` (games filled), `no data` (the
   page has no 10-minute chart point for any of the missing games: DLTV never had it),
   `no matching games` (none of the stored map ids is on the page) or `already filled`. A failed
   page (or one that is no longer finished) adds 1 to `attempts` with `last_error`; at 4 it is
   given up.

It is resumable like the rest: a run stops at its time budget (`early.stopped: time`) and the next
one goes on with the rows that are not done. `--max-early N` caps the page requests a run makes,
each request counted once whatever its outcome (0 turns it off). DLTV load: one series page per queued series, about 8.5 s each per shard (4 shards: about
1,700 pages an hour together), once; after that only series stored later without numbers are
queued. `check`'s `early_game_missing` counts the same games the refetch queues (all three
columns NULL, series started in the window) and leaves out series whose refetch is done (filled or no data
on DLTV); pending and given-up ones still count. The run summary (logged and stored per shard in
`backfill_run_shard_<i>`) has `early`: queued, refilled from archived pages, fetched, done, filled
games, no data, no matching games, already filled, failed, given up; `backfill-status` prints an
`early-game refetch:` line with the totals.

**How long.** Measured 2026-12-03 (local run, Scrapling): about 7.5 s per history page and 8 s
per series page; one year was 3-4 history pages per player (one tier-1 player: 115 series,
another 70). Players of one team share their series. For 100 active players (about 20 teams)
expect roughly 350 history pages and 1,100-1,500 series pages, about 3-4 hours of browser
time; 500 players (100 teams) about 1,750 pages and 5,000-6,000 series, about 15 hours, i.e.
two shards for two to three 5-hour runs, more when DLTV's bot check forces cool-downs. Once
complete, a run only tops players up and takes a few minutes plus its OpenDota share.

**Start and watch it.**

```bash
dota-collector backfill-players --max-players 2 --max-series 10 --max-minutes 10   # a small try
dota-collector backfill-players --shard 0/2 & dota-collector backfill-players --shard 1/2
dota-collector backfill-status
```

On GitHub, `dota-backfill.yml` runs it: manually (Actions, dota-backfill, Run workflow), every
6 hours, restarted by `dota-catch-up` when its newest run is older than 6 hours, and on a push
to a `claude/dota-backfill*` branch. Each shard logs one line per page and series and a summary;
the final job prints `backfill-status` and opens the `dotabackfill` alert only when no shard
succeeded. `check` warns (`backfill_stalled`) when queued series wait and none was done for
48 hours. `python -m dota.db_setup` allows the Dota login 8 connections: the two shards, the
scan, the props snapshot, the projections, a backup, a restore and a manual run.

A run fails (and counts toward the alert) when DLTV's bot check stopped it before any progress,
or when the history pages of all (or most) walked players failed to parse. A player whose
history page is DLTV's empty match list (a debutant) is complete, not an error. `dota-restore`
holds an advisory lock while it replaces the schema; a backfill run checks it before every page
and series and stops cleanly (`stopped: restore`), the next run goes on. Backfilled series never
overwrite a player's current nickname, team or role: `players.identity_at` keeps the time of
the series (or roster) that set them, and only a newer one changes them.

## Database layout (schema `dota`)

| Table | Key | What |
|---|---|---|
| `listed_matches` | series_id | Every row seen on /matches and /results. Columns: status (`upcoming`/`live`/`finished`, never goes backwards), `scheduled_at` (planned start), `ended_at` (end time from results), score, format, stage, `live_map`. |
| `series` | series_id | Series page: status, best_of, teams, score, event (id, slug, name, tier, stage, group), `started_at`, `ended_at`. |
| `series_players` | series_id, slot | Series lineups (role 1-5, stand-in). |
| `games` | map_id | One row per finished game. Aborted or remade games are left out. Columns: number, Valve `steam_match_id`, radiant/dire/winner team ids, kills, duration, first blood, MVP, and the 10-minute `radiant_gold_lead_10` / `radiant_kills_10` / `dire_kills_10` (see "Early game at 10:00"). |
| `game_players` | map_id, slot | Per-player line: hero, K/D/A, net worth, LH/DN, GPM/XPM, damage, heal, KP%, items, backpack, neutral item, scepter, shard. |
| `draft` | map_id, pick_order | Picks and bans in order: side, team, hero. |
| `odds` | series_id, platform_id, market_code | Bookmaker odds DLTV shows. |
| `teams`, `players`, `events` | DLTV ids (event: slug) | Upserted from every page. `events.league_ids` holds every Valve league id DLTV lists for the event; `league_id` is only the first of them, which can be an umbrella league rather than the one the games are played in (EPL Season 41: 18866, games in 20276). `players.steam_id` is the 32-bit account id of the DLTV profile; a player on another account (or an unflagged stand-in) does not match it. |
| `rankings` | ranked_on, rank | Weekly DLTV ranking. |
| `scrape_status` | series_id | Attempts, last error, last success. |
| `raw_pages` | url | Gzipped HTML (`series --save --archive`), for re-parsing without fetching again. |
| `scraper_state` | key | Collector state: `ranking_scraped_at`, `listing_saved_at`, `update_finished_at`, `update_succeeded_at`, `update_summary`, `history_backfill_v1`, `history_error_since`, `opendota_ok_at`, `opendota_summary`, `backfill_summary`, `backfill_run_shard_<i>`, `backfill_opendota_day`, and `prizepicks_board_v1` (the latest complete PrizePicks board, from `dota/props.py`). |
| `player_backfill`, `backfill_queue` | player_id; series_id | The one-year player backfill: each player's history cursor, and the series it found (see "One-year player backfill"). |
| `early_refetch` | series_id | The backfill's early-game refetch: series whose page is fetched again for the three early-game columns, with attempts, result and `done_at` (see "Early-game refetch"). |
| `game_meta`, `game_player_lanes`, `opendota_status` | map_id; map_id, account_id; steam_match_id | OpenDota data per game, see Model data. |
| `series_lineup_snapshots`, `odds_snapshots`, `prop_line_snapshots` | see Model data | Append-only history of lineups, odds and PrizePicks lines. |

`series`, `games` and `game_players` also have `first_seen_at` (see Model data).

All times are `timestamptz` in UTC.

## Model data: OpenDota lanes, first-seen times, snapshots

Data for a grading / modelling engine (the grader reads it with its read-only login; `db_setup`
grants SELECT on every Dota table, new ones included). Everything here is additive: `init-db`
(and every `update` / `watch` / `check`) adds the tables and columns to an older schema, without
touching existing rows.

### OpenDota: `game_meta`, `game_player_lanes`, `opendota_status`

`dota-collector enrich [--limit N]` (and step 6 of every `update` / `watch` cycle) asks
`https://api.opendota.com/api/matches/<steam_match_id>` (no key) about finished games
(`games.winner_team_id` set, or the series finished) that have a Valve match id, newest first.
The free tier allows about 60 requests a minute and has a daily cap, so requests are paced
1.1 s apart, `--limit` counts every request (default 60 for `enrich`, 40 per cycle), and a 429
waits once (`Retry-After`, else 30 s; a `Retry-After` over 60 s, e.g. at the daily cap, ends the
run at once) and then ends the run: the games stay due. A cycle's enrichment also stops after
3 minutes. `/constants/patch` is fetched before the first match (when the limit leaves room for
a match too); a game that needs `/constants/heroes` after the limit is spent is not stored but
stays due, so no game is stored half-matched (except a run's first, so a tiny limit progresses). A parse is never requested (no `POST /request`).

- `game_meta` (one row per `map_id`): `steam_match_id`, OpenDota `patch` id and `patch_name`
  (from `/constants/patch`, fetched once per run), `od_start_time`, `radiant_win`, and
  `od_parsed` - whether OpenDota had parsed the replay.
- `game_player_lanes` (`map_id`, `account_id`): `player_id` (DLTV), `is_radiant`,
  `hero_id_valve`, and, **only when `od_parsed`**: `lane` (1 bot, 2 mid, 3 top, 4/5 jungle),
  `lane_role` (1 safe, 2 mid, 3 off, 4 jungle), `is_roaming`, `lane_efficiency_pct` (OpenDota's
  0-1 value times 100), `gold_10`, `xp_10`, `lh_10`, `dn_10` (index 10 of OpenDota's per-minute
  `gold_t` / `xp_t` / `lh_t` / `dn_t`; NULL in a game shorter than 10 minutes) and
  `kills_10`, `deaths_10`, `assists_10` (entries before 600 s in the player's `kills_log`,
  `deaths_log` and `assists_log`; a log OpenDota does not send leaves the column NULL). An
  unparsed match still gives every player's account, side and hero: its lane columns are NULL
  until a later fetch finds it parsed, and then the rows are replaced.
- `player_id`: the DLTV player whose `players.steam_id` is the account id (true for ~96% of
  DLTV players; when several share it, the one in this game wins); else the DLTV player on the
  same side (radiant/dire team id of the game -> `game_players.team_id`) with the same hero
  (Valve hero names from `/constants/heroes`, fetched only when needed, once per run); else NULL.
- `opendota_status` (per `steam_match_id`): `state` `parsed` | `unparsed` | `missing` (404) |
  `error`, `attempts` (tries in the current state), `first_attempt_at`, `last_attempt_at`,
  `last_error`. Retries: unparsed every 12 h for 7 days after the first try; missing every 24 h,
  3 tries in all; other errors (5xx, timeouts, odd JSON) every hour for 7 days. Parsed is final.
- `scraper_state`: `opendota_ok_at` (last match fetched) and `opendota_summary` (last run, JSON).
  `check` warns (`opendota_stalled`) when games wait and nothing was fetched for 24 h.

The rows are keyed by `map_id` but are not foreign keys: re-scraping a series (which replaces its
games) keeps them.

```sql
-- 10-minute gold: safe-lane core against the opposing offlane core. OpenDota gives every player
-- in a lane that lane's role (supports too), so the core is the one with the most last hits.
WITH core AS (
    SELECT DISTINCT ON (map_id, is_radiant, lane) *
    FROM game_player_lanes WHERE lane_role IN (1, 3)
    ORDER BY map_id, is_radiant, lane, lh_10 DESC NULLS LAST)
SELECT sl.map_id, sl.is_radiant AS safe_is_radiant, sl.player_id AS safe_core,
       ol.player_id AS off_core, sl.gold_10 - ol.gold_10 AS gold_10_diff
FROM core sl JOIN core ol ON ol.map_id = sl.map_id AND ol.lane = sl.lane
     AND ol.is_radiant <> sl.is_radiant AND ol.lane_role = 3
JOIN game_meta m ON m.map_id = sl.map_id
WHERE sl.lane_role = 1 AND m.od_parsed;
```

### Early game at 10:00 (from DLTV, no OpenDota): `games.radiant_gold_lead_10`, `radiant_kills_10`, `dire_kills_10`

Every game gets an early-game signal from the DLTV match page itself, so it does not wait for
OpenDota (or for OpenDota to parse the replay). The page's `series_item.maps[].map_charts` holds
two charts keyed by the **game clock** (`"m:ss"`, keys not in order; the `map-finished` module has
the same points as `gold_labels` / `gold_values` / `kills_radiant` / `kills_dire` and is the
fallback). `dltv.early_game` turns them into:

- `radiant_gold_lead_10` (int, gold): radiant net worth minus dire net worth at the **last chart
  point at or before 10:00**. **Positive = radiant ahead**, negative = dire ahead; same scale as
  OpenDota's `radiant_gold_adv` (not normalized). To get a team's lead, flip the sign when the team
  is `dire_team_id`.
- `radiant_kills_10`, `dire_kills_10` (int): kills by each side **up to the last chart point
  between 9:00 and 10:00** (the same point as the gold lead), not an exact 10:00 count. The
  `kills` chart values `{"r": n, "d": n}` are **kills in the interval since the previous point**
  (not running totals: they go back to 0, and all of them add up to the final score), so these are
  the sums over the points at or before 10:00. The `0:00` point holds kills before the horn.
  Two things make them **undercount, never overcount**, against OpenDota's kills at or before
  600 s: kills after that last point (e.g. 9:11) up to 10:00 are not in it, and DLTV's kill
  points lag the game by about 10-25 s (a kill at 9:40-9:58 shows up in the point at 10:09-10:24).
  Expect 0-2 fewer per side; graders should read them as "kills by about 9-10 minutes".
- All three are NULL unless the last point at or before 10:00 is at **9:00 or later** (a game
  shorter than 9 minutes, a chart with a gap such as 8:25 -> 10:03, a chart DLTV never filled, or
  labels that are not clock times). The same rule for kills keeps them "up to 10:00": with a gap,
  the kills of the gap would only show up in the point after 10:00.

The points are about a minute apart and do not fall on 10:00 exactly, so the value is the lead at
9:00-10:00, not at 10:00 to the second.

**Checked against OpenDota (2026-12-03)**, 12 games: the 6 of the two fixture pages
(`tests/fixtures/dota/match_finished*.html`) and 6 of four series finished that day
(429133, 429172, 429173, 429175), each against `https://api.opendota.com/api/matches/<steam_match_id>`:

- Sign: of the chart points where OpenDota's interpolated `radiant_gold_adv` is beyond +-1000,
  503 of 521 have the same sign; the best time shift between the two curves is 0 s (mean absolute
  difference over the first 25 minutes 574 gold, against 590 / 592 shifted by -15 / +15 s and
  770 / 784 by -60 / +60 s), so the labels are the game clock.
- `radiant_gold_lead_10` vs OpenDota `radiant_gold_adv[10]` (11 games with a value): same sign in
  10 of 11, median absolute difference 431 gold, Pearson r 0.95 (e.g. 9113504055: -3894 vs -3332;
  9114793831: 3391 vs 4062). The one sign miss (9113302630: +974 at 9:33 vs -305) is a spike in
  DLTV's live feed: its points at 9:10 and 10:33 are -442 and -257.
- Kills: the values go back to 0 between points, so they are not running totals; summed over the
  whole game they give the final score (16 games of the six series: exact in 8, one side off by 1
  in 7, by 3 in one - DLTV's feed sometimes counts a kill twice). Summed to 10:00 they match
  OpenDota's `kills_log` (kills at or before 600 s) exactly for both sides in 5 of 11 games and
  are within 1 per side in 5 more (one game: radiant +2, dire -1).
- A second check on 5 more games (series 429174, 429170, 429164), stored value vs OpenDota kills
  at or before 600 s: 9114865220 6/7 = 6/7, 9114529527 0/1 = 0/1, 9114793790 4/3 vs 5/4,
  9114258304 6/7 vs 6/9 (dire -2), 9114444607 4/3 vs 6/3 (radiant -2: last point 9:11, two kills
  at 9:11-10:00). In 9114793790 and 9114258304 the point at 9:58 / 9:54 adds 0 kills while
  OpenDota has kills at 9:40-9:58 that DLTV only records at 10:09-10:24, so the shortfall comes
  from both the window ending before 10:00 and the feed's lag. Gold on the same games: sign agrees
  (9114444607 +1788 at 9:11 vs `radiant_gold_adv[9]` +2181 / `[10]` +2556; 9114865220 -2169 vs
  -1974).
- One fixture game (9113404637) has no point between 8:25 and 10:03, so all three are NULL.

New pages store the three columns with the series. Games stored before the columns were added are
NULL until `dota-collector early-refill [--limit N]` re-parses their archived page from `raw_pages`
(no network; `--limit` counts pages, newest first). A page it has parsed (or failed to parse) is
marked in `raw_pages.early_checked_at` and not parsed again until it is re-archived, so pages whose
games have no 10-minute data are reported as `skipped` instead of using up `--limit` on every run.
Its summary also says how many games **could
not be refilled because no archived page is left** (`raw_pages` keeps 30 days); getting those pages
again is the player backfill's early-game refetch (see "Early-game refetch"). `check` warns
(`early_game_missing`) while finished games of the last 365 days that have a `steam_match_id` lack
all three early-game columns (a game with only part of them is what DLTV has), except series
whose early refetch is done.

```sql
-- 10-minute gold lead and kills from each team's point of view
SELECT g.map_id, t.team_id,
       CASE WHEN t.team_id = g.radiant_team_id THEN g.radiant_gold_lead_10 ELSE -g.radiant_gold_lead_10 END AS gold_lead_10,
       CASE WHEN t.team_id = g.radiant_team_id THEN g.radiant_kills_10 ELSE g.dire_kills_10 END AS kills_10,
       CASE WHEN t.team_id = g.radiant_team_id THEN g.dire_kills_10 ELSE g.radiant_kills_10 END AS deaths_10
FROM games g CROSS JOIN LATERAL (VALUES (g.radiant_team_id), (g.dire_team_id)) t(team_id)
WHERE g.radiant_gold_lead_10 IS NOT NULL;
```

### First-seen times

`series.first_seen_at`, `games.first_seen_at` and `game_players.first_seen_at` are set when the
row is first stored and never change: `save_series` replaces games and player lines on every
re-scrape, so it carries the time over (games by `map_id`, player lines by `(map_id, player_id)`,
or the slot for a line without a player id). Rows stored before these columns existed keep
NULL (unknown); nothing is back-filled with a made-up time.

### Snapshots (append-only)

- `series_lineup_snapshots` (`series_id`, `lineup_hash`): every distinct lineup a series page
  showed - `lineup` is a JSON list of `{player_id, nickname, team_id, role, stand_in}` in page
  order, `lineup_hash` its SHA-256, `observed_at` when it was first seen. Written on every
  `save_series`; a lineup the series already showed adds nothing.
- `odds_snapshots` (`series_id`, `platform_id`, `market_code`, `observed_at`): on every
  `save_series`, a row per market that is new or whose `odds1` / `odds2` / `draw` differ from
  its latest snapshot. (`odds` still holds only the current prices.)
- `prop_line_snapshots` (`projection_id`, `observed_at`): `python -m dota.props`
  (dota-props.yml, every 20 minutes) first writes the complete board to
  `scraper_state.prizepicks_board_v1` exactly as before, then, in a separate transaction, appends
  a row per projection that is new or whose `line`, `odds_type`, `status` or `start_time`
  changed: `pp_player_id`, `player_name`, `stat_type`, `period` (PrizePicks' duration, e.g.
  "Maps 1-2"), `game_id` and the projection's `raw` JSON. A failure there (or a table `init-db`
  has not created yet) is printed and never fails the board snapshot.


**OpenDota API key (optional).** With the repository secret `OPENDOTA_API_KEY` set, the scan's and
the backfill's enrichment steps send it as `api_key` on requests to `https://api.opendota.com`
only (never to another host or over plain HTTP); it is scrubbed from every logged and stored
error, and each run's summary records `authenticated: true/false`. With the key (owner's go,
2026-12-03): requests are paced 0.1 s apart (at most ~600 a minute, a fifth of the paid tier's
3000), a scan enriches up to 300 games (`ENRICH_LIMIT_KEYED`) instead of 40, and the backfill's
daily share is 20000 (`DAILY_KEYED`) instead of 1400. Every keyed request is paid, so
`opendota.enrich` keeps a hard ceiling of 100000 requests per UTC month for all runs together
(`MONTHLY_CAP_KEYED`, counted in `scraper_state` key `opendota_month`; about $10 a month at most):
at the ceiling enrichment stops until the next month. Without the key nothing changes.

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

From Python (with `DOTA_DB_DSN` set, or `DotaStore.from_config("dota.ini")`):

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
