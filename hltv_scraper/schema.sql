-- A database seeded from a plain export (2026-10-11: Render, from CS2 Scout's copy) has the
-- tables but no keys. Every upsert here relies on them, so the missing primary keys and unique
-- names are added first; a table whose rows are not unique is reported and left alone.
DO $$
DECLARE
    spec TEXT[][] := ARRAY[
        ['players', 'playerid'], ['teams', 'teamid'], ['maps', 'mapid'], ['sides', 'sideid'],
        ['team_rankings', 'date, teamid'], ['match_overview', 'matchid'],
        ['matches', 'matchid, teamid, mapid, sideid'],
        ['player_stats', 'matchid, playerid, teamid, mapid, sideid'],
        ['fantasy_overview', 'fantasyid'], ['fantasies', 'fantasyid, teamid, playerid'],
        ['scrape_queue', 'matchid'], ['raw_pages', 'matchid'], ['events', 'eventid'],
        ['upcoming_matches', 'matchid'], ['scraper_state', 'key'], ['match_maps', 'matchid, number'],
        ['map_headshots', 'mapstatsid, playerid'], ['mapstats_status', 'mapstatsid'],
        ['player_roles', 'playerid'], ['player_weapon_kills', 'playerid, weapon'], ['weapons_status', 'playerid'],
        ['prop_lines', 'book, line_id'], ['prop_grades', 'book, line_id'], ['prop_status', 'book'],
        ['map_vetoes', 'matchid, step'], ['map_player_stats', 'mapstatsid, playerid, sideid'],
        ['map_rounds', 'mapstatsid, round'], ['map_round_economy', 'mapstatsid, round, teamid'],
        ['mapstats_pages', 'mapstatsid, kind'], ['mapstats_page_status', 'mapstatsid, kind']];
    t TEXT; cols TEXT; i INT;
BEGIN
    FOR i IN 1 .. array_length(spec, 1) LOOP
        t := spec[i][1]; cols := spec[i][2];
        IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = current_schema() AND tablename = t)
           AND NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid
                           JOIN pg_namespace n ON n.oid = r.relnamespace
                           WHERE n.nspname = current_schema() AND r.relname = t AND c.contype = 'p') THEN
            BEGIN
                EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY (%s)', t, cols);
                RAISE NOTICE 'added the primary key of % (%)', t, cols;
            EXCEPTION WHEN unique_violation THEN
                -- rows that are exact copies of another row (every column equal) lose nothing when collapsed
                EXECUTE format('DELETE FROM %I a USING %I b WHERE a.ctid < b.ctid AND a IS NOT DISTINCT FROM b', t, t);
                BEGIN
                    EXECUTE format('ALTER TABLE %I ADD PRIMARY KEY (%s)', t, cols);
                    RAISE NOTICE 'added the primary key of % (%) after removing duplicate rows', t, cols;
                EXCEPTION WHEN unique_violation THEN
                    RAISE WARNING 'table % has conflicting rows: no primary key (%) could be added', t, cols;
                END;
            END;
        END IF;
    END LOOP;
    FOREACH t IN ARRAY ARRAY['maps', 'sides'] LOOP
        IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = current_schema() AND tablename = t)
           AND NOT EXISTS (SELECT 1 FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid
                           JOIN pg_namespace n ON n.oid = r.relnamespace
                           WHERE n.nspname = current_schema() AND r.relname = t AND c.contype = 'u') THEN
            BEGIN
                EXECUTE format('ALTER TABLE %I ADD UNIQUE (name)', t);
            EXCEPTION WHEN unique_violation THEN
                RAISE WARNING 'table % has duplicate names: no unique constraint could be added', t;
            END;
        END IF;
    END LOOP;
END $$;

-- Schema for the HLTV scraper. Safe to run repeatedly.

CREATE TABLE IF NOT EXISTS players (
    playerid INT PRIMARY KEY,
    name     VARCHAR(255) NOT NULL
);

CREATE TABLE IF NOT EXISTS teams (
    teamid INT PRIMARY KEY,
    name   VARCHAR(255) NOT NULL
);
-- the team's country (flag shown on HLTV match pages, ISO code); filled on save and by reparse
ALTER TABLE teams ADD COLUMN IF NOT EXISTS country VARCHAR(3);
ALTER TABLE teams ADD COLUMN IF NOT EXISTS country_name VARCHAR(64);

CREATE TABLE IF NOT EXISTS maps (
    mapid INT PRIMARY KEY,
    name  VARCHAR(255) NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS sides (
    sideid INT PRIMARY KEY,
    name   VARCHAR(255) NOT NULL UNIQUE
);

-- Valve Regional Standings snapshot, one row per team per scrape date.
CREATE TABLE IF NOT EXISTS team_rankings (
    date   DATE NOT NULL,
    rank   INT  NOT NULL,
    teamid INT  NOT NULL REFERENCES teams (teamid),
    points INT,
    PRIMARY KEY (date, teamid)
);

CREATE TABLE IF NOT EXISTS match_overview (
    matchid INT PRIMARY KEY,
    event   VARCHAR(255),
    date    DATE NOT NULL
);

-- Rounds won per team, map and side. mapid 0 ("All") holds the series score.
CREATE TABLE IF NOT EXISTS matches (
    matchid INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    teamid  INT NOT NULL REFERENCES teams (teamid),
    mapid   INT NOT NULL REFERENCES maps (mapid),
    sideid  INT NOT NULL REFERENCES sides (sideid),
    score   INT,
    PRIMARY KEY (matchid, teamid, mapid, sideid)
);

CREATE TABLE IF NOT EXISTS player_stats (
    matchid    INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    playerid   INT NOT NULL REFERENCES players (playerid),
    teamid     INT NOT NULL REFERENCES teams (teamid),
    mapid      INT NOT NULL REFERENCES maps (mapid),
    sideid     INT NOT NULL REFERENCES sides (sideid),
    k          INT,
    d          INT,
    ek         INT,
    ed         INT,
    roundswing FLOAT,
    adr        FLOAT,
    eadr       FLOAT,
    kast       FLOAT,
    ekast      FLOAT,
    rating     FLOAT,
    PRIMARY KEY (matchid, playerid, teamid, mapid, sideid)
);

CREATE TABLE IF NOT EXISTS fantasy_overview (
    fantasyid INT PRIMARY KEY,
    name      VARCHAR(255)
);

CREATE TABLE IF NOT EXISTS fantasies (
    fantasyid INT NOT NULL REFERENCES fantasy_overview (fantasyid) ON DELETE CASCADE,
    teamid    INT NOT NULL REFERENCES teams (teamid),
    playerid  INT NOT NULL REFERENCES players (playerid),
    cost      INT,
    PRIMARY KEY (fantasyid, teamid, playerid)
);

CREATE INDEX IF NOT EXISTS match_overview_date_idx ON match_overview (date);
CREATE INDEX IF NOT EXISTS player_stats_player_idx ON player_stats (playerid, mapid, sideid);

INSERT INTO maps (mapid, name) VALUES
    (0, 'All'), (1, 'Anubis'), (2, 'Overpass'), (3, 'Ancient'), (4, 'Dust 2'),
    (5, 'Nuke'), (6, 'Mirage'), (7, 'Inferno'), (8, 'Train'), (9, 'Tuscan'),
    (10, 'Cobblestone'), (11, 'Vertigo')
ON CONFLICT DO NOTHING;

INSERT INTO sides (sideid, name) VALUES (0, 'total'), (1, 'ct'), (2, 't')
ON CONFLICT DO NOTHING;

-- Every match found on the results pages, until its page has been stored.
-- Failed or interrupted scrapes stay here and are retried by the next run.
CREATE TABLE IF NOT EXISTS scrape_queue (
    matchid    INT PRIMARY KEY,
    url        TEXT NOT NULL,
    team1      VARCHAR(255),
    score1     INT,
    team2      VARCHAR(255),
    score2     INT,
    event      VARCHAR(255),
    format     VARCHAR(32),
    status     VARCHAR(16) NOT NULL DEFAULT 'pending',  -- pending | failed | done
    attempts   INT NOT NULL DEFAULT 0,
    last_error TEXT,
    found_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS scrape_queue_status_idx ON scrape_queue (status, matchid);

-- Gzipped HTML of every scraped match page, so all data can be re-extracted
-- (`hltv-scraper reparse`) without hitting HLTV again.
CREATE TABLE IF NOT EXISTS raw_pages (
    matchid    INT PRIMARY KEY,
    url        TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    html_gz    BYTEA NOT NULL
);

-- Preserve the earliest documented fetch when corrections replace a page.
-- Older rows have only the last fetch. Keep NULL until the next write can
-- preserve that timestamp. Never assign a migration time or a discovery date.
ALTER TABLE raw_pages ADD COLUMN IF NOT EXISTS earliest_known_at TIMESTAMPTZ;
-- NULL on legacy pages. New pages retain the dated rank pair exactly as
-- seen, including an unavailable snapshot or a team missing from that day.
ALTER TABLE raw_pages ADD COLUMN IF NOT EXISTS first_rank_snapshot JSONB;

-- Parser version each match was extracted with; older rows are re-extracted
-- from raw_pages automatically when the parser improves.
ALTER TABLE match_overview ADD COLUMN IF NOT EXISTS parser_version INT NOT NULL DEFAULT 0;

-- Problems found by validation (see hltv_scraper/validate.py), replaced on every save.
CREATE TABLE IF NOT EXISTS data_issues (
    matchid  INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    severity VARCHAR(8) NOT NULL,
    code     VARCHAR(64) NOT NULL,
    message  TEXT NOT NULL,
    found_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS data_issues_match_idx ON data_issues (matchid);

-- Latest snapshot of hltv.org/matches.
-- hltv.org/events: every listed event with LAN (true) / online (false); kept, updated on each refresh
CREATE TABLE IF NOT EXISTS events (
    eventid    INT PRIMARY KEY,
    name       VARCHAR(255) NOT NULL,
    lan        BOOLEAN,
    location   VARCHAR(255),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS upcoming_matches (
    matchid    INT PRIMARY KEY,
    time       TIMESTAMPTZ,
    team1      VARCHAR(255),
    team2      VARCHAR(255),
    event      VARCHAR(255),
    format     VARCHAR(16),
    stars      INT,
    live       BOOLEAN NOT NULL DEFAULT FALSE,
    title      VARCHAR(255),
    url        TEXT NOT NULL,
    scraped_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Matches whose stats are not published yet wait here (status 'waiting')
-- without using up their attempts.
ALTER TABLE scrape_queue ADD COLUMN IF NOT EXISTS not_before TIMESTAMPTZ;

-- Where a match's data came from: 'hltv' (scraped) or 'cito' (failsafe API,
-- replaced by HLTV data once HLTV is reachable again).
ALTER TABLE match_overview ADD COLUMN IF NOT EXISTS source VARCHAR(16) NOT NULL DEFAULT 'hltv';

-- Small key/value store for scheduler state (e.g. when the fallback source was last used).
-- One compact row per named HLTV fixture. Unlike upcoming_matches this survives
-- replacement of the schedule between short-lived watch workers.
CREATE TABLE IF NOT EXISTS hs_fixtures (
    matchid     INT PRIMARY KEY,
    starts      TIMESTAMPTZ NOT NULL,
    team1       TEXT NOT NULL,
    team2       TEXT NOT NULL,
    url         TEXT NOT NULL,
    event       TEXT NOT NULL,
    format      TEXT NOT NULL,
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    live_at     TIMESTAMPTZ,
    default_at  TIMESTAMPTZ,
    checked_at  TIMESTAMPTZ,
    confirmed   JSONB
);
CREATE INDEX IF NOT EXISTS hs_fixtures_starts ON hs_fixtures(starts);

CREATE TABLE IF NOT EXISTS scraper_state (
    key        VARCHAR(64) PRIMARY KEY,
    value      TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Maps awarded by forfeit ("Default" on HLTV): part of the series score, no map row.
ALTER TABLE match_overview ADD COLUMN IF NOT EXISTS forfeited_maps INT NOT NULL DEFAULT 0;
-- LAN (true) or online (false) from the match page format line; NULL when the page doesn't say
ALTER TABLE match_overview ADD COLUMN IF NOT EXISTS lan BOOLEAN;

-- Played maps in veto order (number 1 = Map 1) with their map-stats page.
CREATE TABLE IF NOT EXISTS match_maps (
    matchid    INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    number     INT NOT NULL,
    mapid      INT NOT NULL REFERENCES maps (mapid),
    mapstatsid INT,
    url        TEXT,
    PRIMARY KEY (matchid, number)
);

-- Kills and headshot kills per player and map, from the map-stats pages.
CREATE TABLE IF NOT EXISTS map_headshots (
    mapstatsid INT NOT NULL,
    matchid    INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    playerid   INT NOT NULL,
    k          INT NOT NULL,
    hs         INT NOT NULL,
    PRIMARY KEY (mapstatsid, playerid)
);

-- Backup results without an HLTV mapstatsid. A result can only be read for
-- the same map in the same order with the same team, player and kill count.
-- Keep them when an official match replaces the backup. Official rows win.
CREATE TABLE IF NOT EXISTS feed_map_hs (
    matchid INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    number INT NOT NULL CHECK (number BETWEEN 1 AND 5),
    mapid INT NOT NULL REFERENCES maps (mapid),
    playerid INT NOT NULL,
    teamid INT NOT NULL,
    k INT NOT NULL,
    hs INT NOT NULL CHECK (hs BETWEEN 0 AND k),
    source TEXT NOT NULL DEFAULT 'cito',
    received_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (matchid,number,playerid)
);

-- Map-stats pages that failed to load or parse: retried later, a few times.
CREATE TABLE IF NOT EXISTS mapstats_status (
    mapstatsid INT PRIMARY KEY,
    attempts   INT NOT NULL DEFAULT 0,
    last_error TEXT,
    not_before TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Player roles from Liquipedia (HLTV publishes none), refreshed about daily for players
-- seen in the last 90 days. roles: comma-separated igl, awp, rifle, entry, support, lurk,
-- anchor, coach. team_match = the Liquipedia page's current team is the team the player
-- last played for here (false: wrong page or a stale/unknown team - do not rely on it).
CREATE TABLE IF NOT EXISTS player_roles (
    playerid   INT PRIMARY KEY,
    nickname   TEXT NOT NULL,
    hltv_team  TEXT,
    wiki_title TEXT,
    wiki_team  TEXT,
    roles      TEXT NOT NULL DEFAULT '',
    is_igl     BOOLEAN NOT NULL DEFAULT false,
    is_awper   BOOLEAN NOT NULL DEFAULT false,
    team_match BOOLEAN NOT NULL DEFAULT false,
    status     TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Kills per weapon from each player's HLTV weapon stats page, over the window
-- start_date..end_date (the 90 days before it was read; refreshed about weekly).
CREATE TABLE IF NOT EXISTS player_weapon_kills (
    playerid   INT NOT NULL,
    weapon     TEXT NOT NULL,
    kills      INT NOT NULL,
    start_date DATE NOT NULL,
    end_date   DATE NOT NULL,
    PRIMARY KEY (playerid, weapon)
);

-- The same page over the last 7 days only (read right after the 90-day page): a role change shows here
-- within a week, while the 90-day window takes months (2026-12-05: next1me AWPer -> rifler, leen rifler ->
-- AWPer from Nov 15; on Dec 5 the 90-day share still had next1me at 29% and leen at 13%). A player with no
-- kills in the window has no rows.
CREATE TABLE IF NOT EXISTS player_weapon_kills_recent (
    playerid   INT NOT NULL,
    weapon     TEXT NOT NULL,
    kills      INT NOT NULL,
    start_date DATE NOT NULL,
    end_date   DATE NOT NULL,
    PRIMARY KEY (playerid, weapon)
);

-- When each player's weapon page was last read, and failures (retried later, a few times).
CREATE TABLE IF NOT EXISTS weapons_status (
    playerid   INT PRIMARY KEY,
    fetched_at TIMESTAMPTZ,
    attempts   INT NOT NULL DEFAULT 0,
    last_error TEXT,
    not_before TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A copy of the database made with plain tables (2026-10-11: the Render database was seeded
-- from an export) leaves tables where these views belong; the views replace them (they are
-- calculated from the base tables, so nothing is lost).
DO $$
DECLARE v TEXT;
BEGIN
    FOREACH v IN ARRAY ARRAY['player_awp', 'player_series'] LOOP
        IF EXISTS (SELECT 1 FROM pg_tables WHERE schemaname = current_schema() AND tablename = v) THEN
            EXECUTE format('DROP TABLE %I', v);
        END IF;
    END LOOP;
END $$;

-- One row per player: AWP kills and their share of all kills, plus the Liquipedia roles.
CREATE OR REPLACE VIEW player_awp AS
SELECT p.playerid, p.name AS nickname,
       sum(w.kills)::INT AS kills,
       coalesce(sum(w.kills) FILTER (WHERE w.weapon = 'awp'), 0)::INT AS awp_kills,
       round(coalesce(sum(w.kills) FILTER (WHERE w.weapon = 'awp'), 0)::NUMERIC
             / nullif(sum(w.kills), 0), 3) AS awp_share,
       min(w.start_date) AS start_date, max(w.end_date) AS end_date,
       r.roles, r.is_igl, r.is_awper, r.team_match
FROM players p
JOIN player_weapon_kills w USING (playerid)
LEFT JOIN player_roles r USING (playerid)
GROUP BY p.playerid, p.name, r.roles, r.is_igl, r.is_awper, r.team_match;

-- One row per player: AWP kills and their share over the last 7 days (player_weapon_kills_recent).
CREATE OR REPLACE VIEW player_awp_recent AS
SELECT w.playerid,
       sum(w.kills)::INT AS kills,
       coalesce(sum(w.kills) FILTER (WHERE w.weapon = 'awp'), 0)::INT AS awp_kills,
       round(coalesce(sum(w.kills) FILTER (WHERE w.weapon = 'awp'), 0)::NUMERIC
             / nullif(sum(w.kills), 0), 3) AS awp_share,
       min(w.start_date) AS start_date, max(w.end_date) AS end_date
FROM player_weapon_kills_recent w
GROUP BY w.playerid;

-- CS2 pick'em lines from PrizePicks and Underdog (props workflow, hourly), for CS2 Scout.
-- prop_lines: the board now, one row per line, with its moves (open_line .. moved_at, UTC) and
-- the other book's standard line for the same prop. Replaced every props run.
CREATE TABLE IF NOT EXISTS prop_lines (
    book       TEXT NOT NULL,          -- prizepicks | underdog
    line_id    TEXT NOT NULL,
    start_time TIMESTAMPTZ,
    player     TEXT NOT NULL,
    team       TEXT,
    opponent   TEXT,
    market     TEXT NOT NULL,          -- kills | headshots
    maps       TEXT NOT NULL,          -- 1, 2, 1-2, 1-3
    line       NUMERIC NOT NULL,
    odds_type  TEXT,                   -- standard | goblin | demon | ...
    open_line  NUMERIC,
    prev_line  NUMERIC,
    move       NUMERIC,
    moves      INT,
    moved_at   TIMESTAMPTZ,
    first_seen TIMESTAMPTZ,
    other_line NUMERIC,
    higher     NUMERIC,                -- payout multipliers (Underdog)
    lower      NUMERIC,
    stat       TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (book, line_id)
);

-- prop_grades: each prop's closing line settled against HLTV (see hltv_scraper/props/grade.py).
-- Recomputed from the full line history every props run.
CREATE TABLE IF NOT EXISTS prop_grades (
    book       TEXT NOT NULL,
    line_id    TEXT NOT NULL,
    start_time TIMESTAMPTZ,
    player     TEXT,
    team       TEXT,
    opponent   TEXT,
    market     TEXT,
    maps       TEXT,
    line       NUMERIC,
    odds_type  TEXT,
    status     TEXT NOT NULL,          -- graded | void | pending | no_match
    result     TEXT,                   -- higher | lower | push
    actual     NUMERIC,
    map_values TEXT,
    matchid    INT,
    note       TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (book, line_id)
);

-- prop_status: per book, whether the last read worked (a book that is down keeps its last board).
CREATE TABLE IF NOT EXISTS prop_status (
    book       TEXT PRIMARY KEY,
    ok         BOOLEAN NOT NULL,
    lines      INT,
    source     TEXT,
    error      TEXT,
    checked_at TIMESTAMPTZ,
    last_ok    TIMESTAMPTZ
);
-- who saved the board: github (the hourly props workflow) or worker (the always-on Railway worker,
-- every couple of minutes); the workflow steps aside while the worker is active
ALTER TABLE prop_status ADD COLUMN IF NOT EXISTS writer TEXT;

-- One row per player and series, for CS2 Scout: the maps in veto order (Map 1, 2, 3) with kills and
-- headshot kills, the series score, maps in the series, and totals over Maps 1-2 and Maps 1-3 as
-- played (a 2-0 counts its two maps). A total is NULL when the player sat out one of those maps, or
-- (headshots) when a map's headshots are not stored. Always current: a view over the scraped tables.
CREATE OR REPLACE VIEW player_series AS
WITH m AS (
    SELECT ps.playerid, ps.teamid, ps.matchid, mm.number, mp.name AS map, ps.k,
           CASE WHEN h.playerid IS NULL THEN f.hs
                WHEN h.k=ps.k AND h.hs BETWEEN 0 AND ps.k THEN h.hs END AS hs
    FROM player_stats ps
    JOIN match_maps mm ON mm.matchid = ps.matchid AND mm.mapid = ps.mapid
    JOIN maps mp ON mp.mapid = mm.mapid
    LEFT JOIN map_headshots h ON h.mapstatsid = mm.mapstatsid AND h.playerid = ps.playerid AND h.matchid = mm.matchid
    LEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid
         AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
    WHERE ps.sideid = 0
), n AS (
    SELECT matchid, count(*) AS maps_in_series FROM match_maps GROUP BY matchid
)
SELECT m.playerid, p.name AS player, m.teamid, t.name AS team, o.teamid AS opponentid, ot.name AS opponent,
       m.matchid, mo.date, mo.event, mo.lan, sw.score AS won, o.score AS lost, n.maps_in_series,
       max(m.map) FILTER (WHERE m.number = 1) AS map1,
       max(m.map) FILTER (WHERE m.number = 2) AS map2,
       max(m.map) FILTER (WHERE m.number = 3) AS map3,
       max(m.k) FILTER (WHERE m.number = 1) AS k1,
       max(m.k) FILTER (WHERE m.number = 2) AS k2,
       max(m.k) FILTER (WHERE m.number = 3) AS k3,
       max(m.hs) FILTER (WHERE m.number = 1) AS hs1,
       max(m.hs) FILTER (WHERE m.number = 2) AS hs2,
       max(m.hs) FILTER (WHERE m.number = 3) AS hs3,
       CASE WHEN count(m.k) FILTER (WHERE m.number <= 2) = 2
            THEN sum(m.k) FILTER (WHERE m.number <= 2) END AS kills_1_2,
       CASE WHEN count(m.hs) FILTER (WHERE m.number <= 2) = 2
            THEN sum(m.hs) FILTER (WHERE m.number <= 2) END AS hs_1_2,
       CASE WHEN count(m.k) FILTER (WHERE m.number <= 3) = least(n.maps_in_series, 3)
            THEN sum(m.k) FILTER (WHERE m.number <= 3) END AS kills_1_3,
       CASE WHEN count(m.hs) FILTER (WHERE m.number <= 3) = least(n.maps_in_series, 3)
            THEN sum(m.hs) FILTER (WHERE m.number <= 3) END AS hs_1_3
FROM m
JOIN players p ON p.playerid = m.playerid
JOIN teams t ON t.teamid = m.teamid
JOIN match_overview mo ON mo.matchid = m.matchid
JOIN n ON n.matchid = m.matchid
LEFT JOIN matches sw ON sw.matchid = m.matchid AND sw.teamid = m.teamid AND sw.mapid = 0 AND sw.sideid = 0
LEFT JOIN LATERAL (SELECT x.teamid, x.score FROM matches x
                   WHERE x.matchid = m.matchid AND x.mapid = 0 AND x.sideid = 0 AND x.teamid <> m.teamid
                   LIMIT 1) o ON true
LEFT JOIN teams ot ON ot.teamid = o.teamid
GROUP BY m.playerid, p.name, m.teamid, t.name, o.teamid, ot.name, m.matchid, mo.date, mo.event, mo.lan,
         sw.score, o.score, n.maps_in_series;

-- ---------------------------------------------------------------------------------------------
-- Map vetoes and starting sides (match page), round-by-round data and per-side player detail
-- (map-stats page), and round economy (map-stats economy page). Added 2026-10-11.

-- The map veto in order: "1. Metizport removed Dust2 ... 3. Metizport picked Nuke ... 7. Cache was left over".
CREATE TABLE IF NOT EXISTS map_vetoes (
    matchid INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    step    INT NOT NULL,
    teamid  INT REFERENCES teams (teamid),   -- NULL: the map was left over (the decider)
    action  VARCHAR(8) NOT NULL,             -- removed | picked | leftover
    mapid   INT NOT NULL REFERENCES maps (mapid),
    PRIMARY KEY (matchid, step)
);
ALTER TABLE match_maps ADD COLUMN IF NOT EXISTS start_ct INT;    -- team that started the map on CT
ALTER TABLE match_maps ADD COLUMN IF NOT EXISTS picked_by INT;   -- team that picked the map (NULL: decider)

-- One line per player and side (total / ct / t) from the map-stats scoreboard: opening kills (ok)
-- and opening deaths (od), multi-kill rounds (mk), clutches won, assists (a) with flash assists
-- (fa), deaths (d) with traded deaths (td), KAST, ADR, round swing, rating, and HLTV's eco-adjusted
-- kills / headshots / deaths / traded deaths / opening kills / opening deaths / KAST / ADR (e*).
CREATE TABLE IF NOT EXISTS map_player_stats (
    mapstatsid INT NOT NULL,
    matchid    INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    playerid   INT NOT NULL,
    teamid     INT,
    sideid     INT NOT NULL REFERENCES sides (sideid),
    k INT NOT NULL, hs INT NOT NULL, a INT, fa INT, d INT, td INT, ok INT, od INT, mk INT, clutches INT,
    kast FLOAT, adr FLOAT, swing FLOAT, rating FLOAT,
    ek INT, ehs INT, ed INT, etd INT, eok INT, eod INT, ekast FLOAT, eadr FLOAT,
    PRIMARY KEY (mapstatsid, playerid, sideid)
);

-- Every round of a map: the half (1, 2, then overtime halves), who won it, on which side and how.
CREATE TABLE IF NOT EXISTS map_rounds (
    mapstatsid  INT NOT NULL,
    matchid     INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    round       INT NOT NULL,
    half        INT NOT NULL,
    winnerid    INT NOT NULL,
    winner_side VARCHAR(2) NOT NULL,        -- ct | t
    win_type    VARCHAR(12) NOT NULL,       -- elimination | bomb | defuse | time
    PRIMARY KEY (mapstatsid, round)
);

-- Each team's round start equipment on every round: value, buy type and whether it won the round.
CREATE TABLE IF NOT EXISTS map_round_economy (
    mapstatsid INT NOT NULL,
    matchid    INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    round      INT NOT NULL,
    half       INT NOT NULL,
    teamid     INT NOT NULL,
    side       VARCHAR(2) NOT NULL,         -- ct | t
    equipment  INT NOT NULL,
    buy        VARCHAR(10) NOT NULL,        -- pistol | eco | half_buy | full_buy
    won        BOOLEAN NOT NULL,
    PRIMARY KEY (mapstatsid, round, teamid)
);

-- Map-stats pages read so far (overview = the scoreboard + round history, economy), with the
-- page archived so a better parser can re-read it without fetching again.
CREATE TABLE IF NOT EXISTS mapstats_pages (
    mapstatsid     INT NOT NULL,
    kind           VARCHAR(12) NOT NULL,
    matchid        INT NOT NULL REFERENCES match_overview (matchid) ON DELETE CASCADE,
    parser_version INT NOT NULL,
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    html_gz        BYTEA,
    PRIMARY KEY (mapstatsid, kind)
);

-- Map-stats pages that failed to load or parse, per kind: retried later, never dropped.
CREATE TABLE IF NOT EXISTS mapstats_page_status (
    mapstatsid INT NOT NULL,
    kind       VARCHAR(12) NOT NULL,
    attempts   INT NOT NULL DEFAULT 0,
    last_error TEXT,
    not_before TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (mapstatsid, kind)
);
-- Thunderpick partner odds (CS2), one row per read by the props workflow (2026-10-16): Thunderpick blocks CS2 Scout's own
-- server for hours (HTTP 429 from its edge), so CS2 Scout uses the newest ok answer here when it is newer than its own.
-- The answer is kept as received (gzip, ok rows only); rows older than 7 days are removed.
CREATE TABLE IF NOT EXISTS thunderpick_snapshots (
    id          BIGSERIAL PRIMARY KEY,
    fetched_at  TIMESTAMPTZ NOT NULL,           -- when the request was sent
    path        TEXT NOT NULL,
    http_status INT,
    outcome     TEXT NOT NULL,                  -- ok | empty | rate_limited | auth | http | network | bad_json | bad_shape
    events      INT,
    sha256      TEXT,
    body_gz     BYTEA,
    duration_ms INT,
    runner      TEXT,
    error       TEXT
);
CREATE INDEX IF NOT EXISTS thunderpick_snapshots_latest ON thunderpick_snapshots (outcome, fetched_at DESC);
CREATE INDEX IF NOT EXISTS map_player_stats_player ON map_player_stats (playerid);
CREATE INDEX IF NOT EXISTS map_round_economy_team ON map_round_economy (teamid);
-- HLTV's veto simulation on upcoming match pages (1000 simulated vetoes per match), read every
-- scan until the match starts, so the rows kept afterwards are the last ones before the start.
-- map_chances: how likely each map is to be played at all ("Map chances"), position = listed order.
CREATE TABLE IF NOT EXISTS map_chances (
    matchid    INT NOT NULL,
    map        VARCHAR(64) NOT NULL,
    chance     SMALLINT NOT NULL,              -- percent
    position   SMALLINT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (matchid, map)
);
-- Every value seen, one row each time a map's chance changes (when the projection moved).
CREATE TABLE IF NOT EXISTS map_chances_history (
    matchid INT NOT NULL,
    map     VARCHAR(64) NOT NULL,
    chance  SMALLINT NOT NULL,
    seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (matchid, map, seen_at)
);
-- The likeliest simulated vetoes (rank 1 = "Likeliest", 2 = "2nd", 3 = "3rd"): each step with the
-- share of simulations in which it happens just as shown; team is NULL for the left-over map.
CREATE TABLE IF NOT EXISTS simulated_veto_steps (
    matchid INT NOT NULL,
    rank    SMALLINT NOT NULL,
    step    SMALLINT NOT NULL,
    team    VARCHAR(255),
    action  VARCHAR(16) NOT NULL,              -- removed | picked | leftover
    map     VARCHAR(64) NOT NULL,
    chance  SMALLINT NOT NULL,
    PRIMARY KEY (matchid, rank, step)
);
-- The maps each simulated veto plays, in order, and the share of simulations that play exactly them.
CREATE TABLE IF NOT EXISTS simulated_vetoes (
    matchid    INT NOT NULL,
    rank       SMALLINT NOT NULL,
    maps       TEXT[] NOT NULL,
    chance     SMALLINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (matchid, rank)
);
-- When each upcoming match page was last read for the simulation: found = the page had one,
-- last_error = it could not be loaded or read (retried on the next refresh).
CREATE TABLE IF NOT EXISTS map_chances_status (
    matchid    INT PRIMARY KEY,
    checked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    found      BOOLEAN NOT NULL DEFAULT FALSE,
    last_error TEXT
);
