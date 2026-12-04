-- DLTV (Dota 2) tables. Every object lives in the {schema} schema (default "dota"), never in
-- public: the HLTV tables share the database and must not be touched. dota/store.py replaces
-- {schema} with a validated schema name. Every statement is idempotent (IF NOT EXISTS).

CREATE SCHEMA IF NOT EXISTS {schema};

-- Append-only observations: a later roster/price correction preserves old evidence.
CREATE TABLE IF NOT EXISTS {schema}.prematch_snapshots (
    series_id bigint NOT NULL,
    content_hash text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT now(),
    payload jsonb NOT NULL,
    PRIMARY KEY (series_id, content_hash)
);
CREATE INDEX IF NOT EXISTS prematch_snapshots_time_idx
    ON {schema}.prematch_snapshots(series_id, observed_at);

-- Teams and players are keyed by DLTV's own ids (from the match page JSON). Rows without an id
-- (a ranking row, a listing name) are kept on the row that mentions them instead.
CREATE TABLE IF NOT EXISTS {schema}.teams (
    team_id     bigint PRIMARY KEY,
    name        text NOT NULL,
    slug        text,
    tag         text,
    country     text,
    logo        text,
    recent_series_ids bigint[],
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS teams_slug_idx ON {schema}.teams (slug);

CREATE TABLE IF NOT EXISTS {schema}.players (
    player_id   bigint PRIMARY KEY,
    nickname    text NOT NULL,
    slug        text,
    team_id     bigint,
    role        smallint,
    steam_id    bigint,
    full_name   text,
    country     text,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    identity_at timestamptz         -- when the page that set nickname / team / role was current
);
CREATE INDEX IF NOT EXISTS players_slug_idx ON {schema}.players (slug);

-- Events are keyed by slug: listings and series pages always link /events/<slug>, while the
-- numeric id only comes from JSON.
CREATE TABLE IF NOT EXISTS {schema}.events (
    slug        text PRIMARY KEY,
    event_id    bigint,
    name        text NOT NULL,
    tier        smallint,
    league_id   bigint,          -- DLTV's first listed Valve league id (may be an umbrella league)
    league_ids  bigint[],        -- every Valve league id DLTV lists for the event, in its order
    start_date  date,
    end_date    date,
    prize_pool_usd bigint,
    location    text,
    team_ids    bigint[],
    series_ids  bigint[],
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS events_event_id_idx ON {schema}.events (event_id);
-- Added after the first release: checked first, so a schema that has it takes no table lock.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{schema}'
                   AND table_name = 'events' AND column_name = 'league_ids') THEN
        ALTER TABLE {schema}.events ADD COLUMN league_ids bigint[];
    END IF;
END $$;

-- Rows of /matches and /results. scheduled_at is the planned start (matches page), ended_at
-- the series end (results page times are END times).
CREATE TABLE IF NOT EXISTS {schema}.listed_matches (
    series_id   bigint PRIMARY KEY,
    url         text NOT NULL,
    slug        text,
    team1       text,
    team2       text,
    event       text,
    event_slug  text,
    status      text NOT NULL,
    format      text,
    stage       text,
    scheduled_at timestamptz,
    ended_at    timestamptz,
    score1      smallint,
    score2      smallint,
    team1_logo  text,
    team2_logo  text,
    live_map    integer,
    first_seen  timestamptz NOT NULL DEFAULT now(),
    last_seen   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS listed_matches_status_idx ON {schema}.listed_matches (status);

CREATE TABLE IF NOT EXISTS {schema}.series (
    series_id   bigint PRIMARY KEY,
    url         text NOT NULL,
    slug        text,
    status      text NOT NULL,
    best_of     smallint,
    team1_id    bigint,
    team1_name  text,
    team2_id    bigint,
    team2_name  text,
    score1      smallint,
    score2      smallint,
    event_id    bigint,
    event_slug  text,
    event_name  text,
    tier        smallint,
    stage       text,
    group_name  text,
    started_at  timestamptz,
    ended_at    timestamptz,
    scraped_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS series_status_idx ON {schema}.series (status);

-- Child rows of a series are replaced as a whole on every save (delete + insert), so a
-- re-scraped page never leaves duplicates or stale rows behind.
CREATE TABLE IF NOT EXISTS {schema}.series_players (
    series_id   bigint NOT NULL REFERENCES {schema}.series ON DELETE CASCADE,
    slot        smallint NOT NULL,
    player_id   bigint,
    nickname    text NOT NULL,
    slug        text,
    team_id     bigint,
    role        smallint,
    stand_in    boolean NOT NULL DEFAULT false,
    PRIMARY KEY (series_id, slot)
);

CREATE TABLE IF NOT EXISTS {schema}.games (
    map_id      bigint PRIMARY KEY,
    series_id   bigint NOT NULL REFERENCES {schema}.series ON DELETE CASCADE,
    number      smallint NOT NULL,
    steam_match_id bigint,
    radiant_team_id bigint,
    dire_team_id bigint,
    winner_team_id bigint,
    radiant_kills smallint,
    dire_kills  smallint,
    duration_seconds integer,
    started_at  timestamptz,
    first_blood_team_id bigint,
    mvp_player_id bigint,
    UNIQUE (series_id, number)
);

-- Early game per game from DLTV's charts (added later; COLLECTOR.md, "Early game at 10:00"):
-- radiant minus dire net worth at the last chart point at or before 10:00 (positive = radiant
-- ahead) and each side's kills up to that same point (9:00-10:00, undercounts 0-2 vs exactly
-- 10:00: the feed lags). NULL when the chart has no point from 9:00 to 10:00;
-- rows stored before the columns stay NULL until `dota-collector early-refill`.
DO $$
DECLARE c text;
BEGIN
    FOREACH c IN ARRAY ARRAY['radiant_gold_lead_10', 'radiant_kills_10', 'dire_kills_10'] LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{schema}'
                       AND table_name = 'games' AND column_name = c) THEN
            EXECUTE format('ALTER TABLE {schema}.games ADD COLUMN %I int', c);
        END IF;
    END LOOP;
END $$;

CREATE TABLE IF NOT EXISTS {schema}.game_players (
    map_id      bigint NOT NULL REFERENCES {schema}.games ON DELETE CASCADE,
    slot        smallint NOT NULL,
    series_id   bigint NOT NULL,
    player_id   bigint,
    nickname    text NOT NULL,
    slug        text,
    team_id     bigint,
    hero        text,
    hero_id     integer,
    role        smallint,
    level       smallint,
    kills       smallint,
    deaths      smallint,
    assists     smallint,
    net_worth   integer,
    last_hits   integer,
    denies      integer,
    gpm         integer,
    xpm         integer,
    damage      integer,
    heal        integer,
    kill_participation real,
    items       text[],
    backpack    text[],
    neutral_item text,
    scepter     boolean NOT NULL DEFAULT false,
    shard       boolean NOT NULL DEFAULT false,
    PRIMARY KEY (map_id, slot)
);
CREATE INDEX IF NOT EXISTS game_players_player_idx ON {schema}.game_players (player_id);

CREATE TABLE IF NOT EXISTS {schema}.draft (
    map_id      bigint NOT NULL REFERENCES {schema}.games ON DELETE CASCADE,
    pick_order  smallint NOT NULL,
    series_id   bigint NOT NULL,
    team_id     bigint,
    side        text NOT NULL,
    action      text NOT NULL,
    hero        text,
    hero_id     integer,
    PRIMARY KEY (map_id, pick_order)
);

CREATE TABLE IF NOT EXISTS {schema}.odds (
    series_id   bigint NOT NULL REFERENCES {schema}.series ON DELETE CASCADE,
    platform_id integer NOT NULL,
    market_code integer NOT NULL,
    market      text,
    odds1       double precision,
    odds2       double precision,
    draw        double precision,
    PRIMARY KEY (series_id, platform_id, market_code)
);

CREATE TABLE IF NOT EXISTS {schema}.rankings (
    ranked_on   date NOT NULL,
    rank        smallint NOT NULL,
    name        text NOT NULL,
    slug        text,
    points      integer,
    team_id     bigint,
    country     text,
    scraped_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (ranked_on, rank)
);

-- Page scrape bookkeeping: failures count up until max_attempts, a success resets them.
CREATE TABLE IF NOT EXISTS {schema}.scrape_status (
    series_id   bigint PRIMARY KEY,
    attempts    integer NOT NULL DEFAULT 0,
    last_error  text,
    last_attempt_at timestamptz,
    succeeded_at timestamptz
);

-- Gzipped page HTML, so a parser fix can be re-run without fetching again.
CREATE TABLE IF NOT EXISTS {schema}.raw_pages (
    url         text PRIMARY KEY,
    series_id   bigint,
    fetched_at  timestamptz NOT NULL DEFAULT now(),
    html_gz     bytea NOT NULL
);
-- When `dota-collector early-refill` last parsed this page (dota/early.py). A page parsed after
-- its fetched_at is not parsed again (its games had no 10-minute chart data) until it is re-archived.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{schema}'
                   AND table_name = 'raw_pages' AND column_name = 'early_checked_at') THEN
        ALTER TABLE {schema}.raw_pages ADD COLUMN early_checked_at timestamptz;
    END IF;
END $$;

-- Small key/value state for the collector (e.g. when the ranking was last scraped).
CREATE TABLE IF NOT EXISTS {schema}.scraper_state (
    key         text PRIMARY KEY,
    value       text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------------------------
-- Model data (see COLLECTOR.md, "Model data: OpenDota lanes, first-seen times, snapshots").

-- When a row was first stored: set on the first insert, never changed afterwards (save_series
-- carries it over when it replaces games and player lines). Rows stored before the column
-- existed keep NULL (unknown): the column is added without a default, so nothing is back-filled,
-- and only then gets its default for new rows.
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['series', 'games', 'game_players'] LOOP
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{schema}'
                       AND table_name = t AND column_name = 'first_seen_at') THEN
            EXECUTE format('ALTER TABLE {schema}.%I ADD COLUMN first_seen_at timestamptz', t);
            EXECUTE format('ALTER TABLE {schema}.%I ALTER COLUMN first_seen_at SET DEFAULT now()', t);
        END IF;
    END LOOP;
END $$;

-- OpenDota match data per DLTV game (by games.map_id; not a foreign key, so re-saving a series,
-- which replaces its games, never drops it). Written by `dota-collector enrich`.
CREATE TABLE IF NOT EXISTS {schema}.game_meta (
    map_id          bigint PRIMARY KEY,
    steam_match_id  bigint,
    patch           int,           -- OpenDota patch id
    patch_name      text,          -- e.g. '7.42' (OpenDota /constants/patch)
    od_start_time   timestamptz,
    radiant_win     boolean,
    od_parsed       boolean,       -- OpenDota had parsed the replay: lane fields are filled
    fetched_at      timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS game_meta_steam_idx ON {schema}.game_meta (steam_match_id);

-- One row per player of an OpenDota match. Lane fields and the 10-minute numbers are NULL
-- until OpenDota parsed the replay (game_meta.od_parsed).
CREATE TABLE IF NOT EXISTS {schema}.game_player_lanes (
    map_id          bigint NOT NULL,
    account_id      bigint NOT NULL,   -- Steam 32-bit account id
    player_id       bigint,            -- DLTV player id (NULL when it could not be matched)
    steam_match_id  bigint,
    is_radiant      boolean,
    lane            smallint,          -- OpenDota lane: 1 bot, 2 mid, 3 top, 4/5 jungle
    lane_role       smallint,          -- 1 safe, 2 mid, 3 off, 4 jungle
    is_roaming      boolean,
    lane_efficiency_pct real,          -- 0-100
    gold_10         int,
    xp_10           int,
    lh_10           int,
    dn_10           int,
    kills_10        int,
    deaths_10       int,
    assists_10      int,
    hero_id_valve   int,
    fetched_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (map_id, account_id)
);
CREATE INDEX IF NOT EXISTS game_player_lanes_player_idx ON {schema}.game_player_lanes (player_id);

-- OpenDota fetch bookkeeping per Valve match id: state parsed | unparsed | missing | error.
CREATE TABLE IF NOT EXISTS {schema}.opendota_status (
    steam_match_id  bigint PRIMARY KEY,
    state           text NOT NULL,
    attempts        integer NOT NULL DEFAULT 0,
    first_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_attempt_at timestamptz NOT NULL DEFAULT now(),
    last_error      text
);

-- Every distinct lineup a series page showed (players, roles, stand-ins), first time seen.
CREATE TABLE IF NOT EXISTS {schema}.series_lineup_snapshots (
    series_id       bigint NOT NULL,
    observed_at     timestamptz NOT NULL DEFAULT now(),
    lineup          jsonb NOT NULL,
    lineup_hash     text NOT NULL,
    PRIMARY KEY (series_id, lineup_hash)
);

-- PrizePicks Dota lines over time (dota/props.py): a row when a projection first appears and
-- whenever its line, odds type, status or start time changes.
CREATE TABLE IF NOT EXISTS {schema}.prop_line_snapshots (
    projection_id   text NOT NULL,
    observed_at     timestamptz NOT NULL,
    pp_player_id    text,
    player_name     text,
    stat_type       text,
    period          text,
    line            numeric,
    odds_type       text,
    start_time      timestamptz,
    game_id         text,
    status          text,
    raw             jsonb,
    PRIMARY KEY (projection_id, observed_at)
);

-- Series odds over time: a row per market when it first appears and whenever it changes.
CREATE TABLE IF NOT EXISTS {schema}.odds_snapshots (
    series_id       bigint NOT NULL,
    observed_at     timestamptz NOT NULL,
    platform_id     int NOT NULL,
    market_code     int NOT NULL,
    market          text,
    odds1           numeric,
    odds2           numeric,
    draw            numeric,
    PRIMARY KEY (series_id, platform_id, market_code, observed_at)
);

-- ---------------------------------------------------------------------------------------------
-- One-year player backfill (dota/backfill.py, `dota-collector backfill-players`; COLLECTOR.md,
-- "One-year player backfill"). Resumable: a run stops anywhere and the next one goes on.

-- How far each active player's match history (dltv.org/players/<slug>/matches) has been walked.
CREATE TABLE IF NOT EXISTS {schema}.player_backfill (
    player_id    bigint PRIMARY KEY,
    slug         text,
    cutoff       date,              -- walk back to series that started on or after this day
    next_page    integer NOT NULL DEFAULT 1,
    pages        integer NOT NULL DEFAULT 0,
    complete     boolean NOT NULL DEFAULT false,
    series_found integer NOT NULL DEFAULT 0,
    last_error   text,
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Series found in those histories, drained through the normal series page path.
CREATE TABLE IF NOT EXISTS {schema}.backfill_queue (
    series_id   bigint PRIMARY KEY,
    url         text NOT NULL,
    started_at  timestamptz,
    found_via   bigint,             -- player_id whose history listed it first
    added_at    timestamptz NOT NULL DEFAULT now(),
    attempts    integer NOT NULL DEFAULT 0,
    last_error  text,
    done_at     timestamptz
);
CREATE INDEX IF NOT EXISTS backfill_queue_pending_idx
    ON {schema}.backfill_queue (started_at DESC) WHERE done_at IS NULL;

-- Early-game refetch (dota/backfill.py, after the queue drain; COLLECTOR.md, "Early-game refetch"):
-- finished series of the last --days whose games were stored before the early-game columns
-- (games.radiant_gold_lead_10, radiant_kills_10, dire_kills_10 all NULL) and have no archived page.
-- Their DLTV page is fetched again and only those three columns are filled. result: 'filled N',
-- 'no data', 'no matching games' or 'already filled'; given up after 4 attempts.
CREATE TABLE IF NOT EXISTS {schema}.early_refetch (
    series_id       bigint PRIMARY KEY,
    queued_at       timestamptz NOT NULL DEFAULT now(),
    attempts        integer NOT NULL DEFAULT 0,
    last_attempt_at timestamptz,
    done_at         timestamptz,
    result          text,
    last_error      text
);

-- players.identity_at (added with the backfill): nickname, team and role are only changed by a
-- page at least as new as the one that set them, so year-old backfilled series never overwrite
-- a player's current identity. Players stored before the column get the start of their newest
-- stored series (else their last update) once, when the column is added.
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = '{schema}'
                   AND table_name = 'players' AND column_name = 'identity_at') THEN
        ALTER TABLE {schema}.players ADD COLUMN identity_at timestamptz;
    END IF;
    IF EXISTS (SELECT 1 FROM {schema}.players WHERE identity_at IS NULL LIMIT 1) THEN
        UPDATE {schema}.players p SET identity_at = LEAST(COALESCE((
            SELECT max(COALESCE(s.started_at, s.ended_at)) FROM {schema}.series s
            WHERE s.series_id IN (SELECT series_id FROM {schema}.series_players sp WHERE sp.player_id = p.player_id
                                  UNION SELECT series_id FROM {schema}.game_players gp WHERE gp.player_id = p.player_id)
        ), p.updated_at), now())
        WHERE p.identity_at IS NULL;
    END IF;
END $$;

-- DLTV sometimes credits one player in two slots of a game (series 428702, 2026-11-10). Which line
-- is really his cannot be told, so neither keeps the player link (store.save_series does the same
-- for new pages); this repairs rows stored before that rule. Cheap when nothing matches.
UPDATE {schema}.game_players p SET player_id = NULL
WHERE p.player_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM {schema}.game_players o
    WHERE o.map_id = p.map_id AND o.player_id = p.player_id AND o.slot <> p.slot);
