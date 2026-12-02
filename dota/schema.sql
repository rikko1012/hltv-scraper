-- DLTV (Dota 2) tables. Every object lives in the {schema} schema (default "dota"), never in
-- public: the HLTV tables share the database and must not be touched. dota/store.py replaces
-- {schema} with a validated schema name. Every statement is idempotent (IF NOT EXISTS).

CREATE SCHEMA IF NOT EXISTS {schema};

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
    updated_at  timestamptz NOT NULL DEFAULT now()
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

-- Small key/value state for the collector (e.g. when the ranking was last scraped).
CREATE TABLE IF NOT EXISTS {schema}.scraper_state (
    key         text PRIMARY KEY,
    value       text,
    updated_at  timestamptz NOT NULL DEFAULT now()
);
