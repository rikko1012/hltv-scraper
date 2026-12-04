"""Give the Dota collector its own login and schema inside a database shared with HLTV.

    python -m dota.db_setup            # ADMIN_DSN = the HLTV connection, DOTA_DB_DSN = the Dota one

The Dota login (the user named in DOTA_DB_DSN) gets:

* the ``dota`` schema as its own, and nothing else: no rights on HLTV's tables;
* a connection limit and statement / idle-transaction timeouts, so a stuck Dota run can never
  hold locks or connections the HLTV scraper needs.

The HLTV user is made a member of the Dota role. That is what keeps HLTV working unchanged: its
daily backup dumps the whole database and its restore replaces the whole database, both as the
HLTV user, and both would fail on a schema that user could not read or drop.

After an HLTV restore the ``dota`` schema comes back owned by the HLTV user; running this again
hands it back (dota-watch.yml does that by itself when the Dota login has lost access).
Everything here is idempotent.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import parse_dsn

from .store import _check_schema

log = logging.getLogger(__name__)

CONNECTION_LIMIT = 10  # dota-watch, dota-props, dota-projections, a backup, four backfill shards, a restore, a manual run
                       # (dota-backfill), a restore and a manual run
STATEMENT_TIMEOUT = "120s"
IDLE_IN_TRANSACTION_TIMEOUT = "60s"
_ROLE = re.compile(r"[a-z_][a-z0-9_]*\Z")


class SetupError(RuntimeError):
    pass


def _dsn_parts(dsn: str) -> dict:
    try:
        return parse_dsn(dsn)
    except psycopg2.ProgrammingError as e:
        raise SetupError(f"DOTA_DB_DSN is not a valid connection string: {e}") from None


HLTV_TABLE = "public.match_overview"   # a login that may read this reads the HLTV data


def setup(admin_dsn: str, dota_dsn: str, schema: str = "dota", extra_readers: tuple[str, ...] = (),
          hltv_table: str = HLTV_TABLE) -> list[str]:
    """Create or repair the Dota role and schema, and read-only access for the HLTV readers (and
    ``extra_readers``). Returns notes (warnings) for the report."""
    _check_schema(schema)
    parts = _dsn_parts(dota_dsn)
    role, password = parts.get("user"), parts.get("password")
    if not role or not password:
        raise SetupError("DOTA_DB_DSN must name the Dota login and its password "
                         "(postgresql://dota_writer:PASSWORD@host:port/dbname)")
    if not _ROLE.fullmatch(role) or role.startswith("pg_") or role in {"postgres", "public"}:
        raise SetupError(f"{role!r} cannot be the Dota login: use a plain new name such as dota_writer")

    notes: list[str] = []
    admin = psycopg2.connect(admin_dsn)
    try:
        with admin, admin.cursor() as cur:
            cur.execute("SELECT current_user, current_database(), current_setting('server_version_num')::int")
            admin_user, database, version = cur.fetchone()
            if role == admin_user:
                raise SetupError("DOTA_DB_DSN uses the HLTV login itself: give Dota its own user "
                                 "(e.g. dota_writer) so it has no rights on the HLTV tables")
            if parts.get("dbname") and parts["dbname"] != database:
                raise SetupError(f"DOTA_DB_DSN names database {parts['dbname']!r} but the HLTV "
                                 f"connection is to {database!r}")
            cur.execute("SELECT rolsuper FROM pg_roles WHERE rolname = %s", (role,))
            row = cur.fetchone()
            if row and row[0]:
                raise SetupError(f"{role!r} is a superuser: it would see every HLTV table")
            ident = sql.Identifier(role)
            if row is None:
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(ident), (password,))
                log.info("created the login %s", role)
            else:
                cur.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD %s").format(ident), (password,))
            cur.execute(sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}").format(ident, sql.Literal(CONNECTION_LIMIT)))
            for setting, value in (("statement_timeout", STATEMENT_TIMEOUT),
                                   ("idle_in_transaction_session_timeout", IDLE_IN_TRANSACTION_TIMEOUT),
                                   ("search_path", schema)):
                cur.execute(sql.SQL("ALTER ROLE {} SET {} = {}").format(
                    ident, sql.Identifier(setting), sql.Literal(value)))
            # the HLTV user can read and replace Dota's objects (whole-database backup / restore)
            if version >= 160000:
                cur.execute(sql.SQL("GRANT {} TO {} WITH INHERIT TRUE").format(ident, sql.Identifier(admin_user)))
            else:
                cur.execute(sql.SQL("GRANT {} TO {}").format(ident, sql.Identifier(admin_user)))
            sch = sql.Identifier(schema)
            cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(sch, ident))
            cur.execute(sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(sch, ident))
            # after an HLTV restore everything in the schema belongs to the HLTV user: hand it back
            cur.execute("""
                SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
                  AND pg_get_userbyid(c.relowner) <> %s
            """, (schema, role))
            for name, kind in cur.fetchall():
                what = {"v": "VIEW", "m": "MATERIALIZED VIEW", "f": "FOREIGN TABLE"}.get(kind, "TABLE")
                cur.execute(sql.SQL("ALTER {} {}.{} OWNER TO {}").format(
                    sql.SQL(what), sch, sql.Identifier(name), ident))
            cur.execute("""
                SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = %s AND c.relkind = 'S' AND pg_get_userbyid(c.relowner) <> %s
                  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.deptype IN ('a', 'i'))
            """, (schema, role))
            for (name,) in cur.fetchall():  # free-standing sequences (owned ones move with their table)
                cur.execute(sql.SQL("ALTER SEQUENCE {}.{} OWNER TO {}").format(sch, sql.Identifier(name), ident))

            # Read-only access for whoever reads the HLTV data (the grader connects as the HLTV
            # reader, or with DOTA_READ_DSN): every login that may SELECT the HLTV tables may
            # SELECT the Dota tables, now and the ones made later. Never more than SELECT.
            readers = set(extra_readers)
            cur.execute("SELECT to_regclass(%s) IS NOT NULL", (hltv_table,))
            if cur.fetchone()[0]:
                cur.execute("""
                    SELECT rolname FROM pg_roles
                    WHERE rolcanlogin AND NOT rolsuper AND rolname NOT IN (%s, %s)
                      AND rolname NOT LIKE 'pg\\_%%'
                      AND has_table_privilege(oid, %s, 'SELECT')
                """, (role, admin_user, hltv_table))
                readers |= {r[0] for r in cur.fetchall()}
            readers.discard(role)
            for reader in sorted(readers):
                if not _ROLE.fullmatch(reader):
                    raise SetupError(f"{reader!r} is not a plain role name")
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (reader,))
                if not cur.fetchone():
                    notes.append(f"read access: no role named {reader!r}")
                    continue
                r_ident = sql.Identifier(reader)
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sch, r_ident))
                cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(sch, r_ident))
                cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON TABLES TO {}")
                            .format(ident, sch, r_ident))
            if readers:
                log.info("read-only access to %s for: %s", schema, ", ".join(sorted(readers)))

            # what the Dota login could still reach outside its schema (granted to PUBLIC)
            cur.execute("""
                SELECT n.nspname || '.' || c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p', 'v', 'm') AND n.nspname NOT IN (%s, 'pg_catalog', 'information_schema')
                  AND n.nspname NOT LIKE 'pg_toast%%'
                  AND has_table_privilege(%s, c.oid, 'SELECT, INSERT, UPDATE, DELETE, TRUNCATE')
                ORDER BY 1
            """, (schema, role))
            reachable = [r[0] for r in cur.fetchall()]
            if reachable:
                notes.append(f"the Dota login can reach {len(reachable)} table(s) outside {schema} through "
                             f"PUBLIC grants: {', '.join(reachable[:10])}")
            cur.execute("SELECT has_schema_privilege(%s, 'public', 'CREATE')", (role,))
            if cur.fetchone()[0]:
                notes.append("PUBLIC may create tables in the public schema (PostgreSQL < 15 default); "
                             "the collector never does, and refuses --schema public")
            cur.execute("SELECT has_schema_privilege(current_user, %s, 'USAGE')", (schema,))
            if not cur.fetchone()[0]:
                raise SetupError(f"the HLTV user cannot read schema {schema}: its whole-database backup "
                                 "would fail")
    finally:
        admin.close()
    log.info("login %s owns schema %s in %s; %s keeps full access for its backups", role, schema,
             database, admin_user)
    return notes


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m dota.db_setup", description=__doc__.split("\n\n")[0])
    p.add_argument("--schema", default="dota")
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    admin_dsn, dota_dsn = os.environ.get("ADMIN_DSN"), os.environ.get("DOTA_DB_DSN")
    if not admin_dsn or not dota_dsn:
        log.error("set ADMIN_DSN (the HLTV database connection, used only for this setup) and DOTA_DB_DSN "
                  "(the Dota login to create)")
        return 2
    try:
        extra = tuple(r.strip() for r in os.environ.get("DOTA_READ_ROLES", "").split(",") if r.strip())
        notes = setup(admin_dsn, dota_dsn, args.schema, extra)
    except (SetupError, ValueError, psycopg2.Error) as e:
        log.error("%s", str(e).strip())
        return 1
    for note in notes:
        log.warning("%s", note)
    return 0


if __name__ == "__main__":
    sys.exit(main())
