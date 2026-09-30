#!/bin/bash
# Creates a writer role for the scraper and a read-only role for dashboards/APIs.
# Runs once, when the Postgres volume is first initialised.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<SQL
CREATE ROLE hltv_writer LOGIN PASSWORD '${HLTV_WRITER_PASSWORD:?set HLTV_WRITER_PASSWORD}';
CREATE ROLE hltv_reader LOGIN PASSWORD '${HLTV_READER_PASSWORD:?set HLTV_READER_PASSWORD}';

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT CONNECT ON DATABASE "$POSTGRES_DB" TO hltv_writer, hltv_reader;
GRANT USAGE, CREATE ON SCHEMA public TO hltv_writer;
GRANT USAGE ON SCHEMA public TO hltv_reader;

-- Tables are created by the writer (hltv-scraper init-db / update), so grant
-- read access on everything it creates.
ALTER DEFAULT PRIVILEGES FOR ROLE hltv_writer IN SCHEMA public GRANT SELECT ON TABLES TO hltv_reader;
SQL
