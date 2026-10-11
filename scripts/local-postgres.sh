#!/usr/bin/env bash
# Start the PostgreSQL that comes installed on GitHub's Ubuntu runners and create one database,
# reachable as host=localhost port=5432 user=postgres password=postgres.
#
# The workflows used to pull a postgres container image for this, and both registries refuse
# anonymous pulls once a shared runner IP has used its quota (Docker Hub: "pull rate limit";
# AWS ECR Public, 2026-10-11: "toomanyrequests: Data limit exceeded"), which failed the run
# before any step ran. The preinstalled server needs no download at all.
#
# Usage: scripts/local-postgres.sh <database>
set -euo pipefail
db="${1:?usage: local-postgres.sh <database>}"

if ! systemctl list-unit-files postgresql.service >/dev/null 2>&1 || ! command -v pg_isready >/dev/null; then
    echo "PostgreSQL is not installed on this runner - installing it"
    sudo apt-get update -qq && sudo apt-get install -y -qq postgresql >/dev/null
fi
sudo systemctl start postgresql.service
for _ in $(seq 1 30); do
    pg_isready -h localhost -p 5432 -q && break
    sleep 1
done
pg_isready -h localhost -p 5432
sudo -u postgres psql -q -c "ALTER USER postgres PASSWORD 'postgres'"
sudo -u postgres createdb "$db" 2>/dev/null || true
echo "PostgreSQL $(sudo -u postgres psql -tAc 'SHOW server_version') ready, database $db"
