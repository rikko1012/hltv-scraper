-- Schema for the HLTV scraper. Safe to run repeatedly.

CREATE TABLE IF NOT EXISTS players (
    playerid INT PRIMARY KEY,
    name     VARCHAR(255) NOT NULL
);

CREATE TABLE IF NOT EXISTS teams (
    teamid INT PRIMARY KEY,
    name   VARCHAR(255) NOT NULL
);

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
