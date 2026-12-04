"""dota.db_setup: a Dota login fenced into its own schema of a database shared with HLTV.

Runs against the database named by HLTV_TEST_DSN (a superuser), with throwaway roles and
schemas standing in for Render's non-superuser owner and the HLTV tables."""

import os
import uuid

import psycopg2
import pytest
from psycopg2.extensions import make_dsn, parse_dsn

from dota.db_setup import CONNECTION_LIMIT, SetupError, setup
from dota.store import DotaStore
from test_dota_store import make_series


@pytest.fixture
def shared():
    dsn = os.environ.get("HLTV_TEST_DSN")
    if not dsn:
        pytest.skip("set HLTV_TEST_DSN to run database tests")
    tag = uuid.uuid4().hex[:8]
    admin_role, dota_role, reader_role = f"adm_{tag}", f"dota_{tag}", f"rdr_{tag}"
    hltv_schema, dota_schema = f"hltv_{tag}", f"dota_{tag}"
    su = psycopg2.connect(dsn)
    su.autocommit = True
    cur = su.cursor()
    cur.execute("SELECT current_database()")
    database = cur.fetchone()[0]
    # like Render's default user: owner-ish, may create roles and schemas, not a superuser
    cur.execute(f"CREATE ROLE {admin_role} LOGIN CREATEROLE PASSWORD 'adm'")
    cur.execute(f'GRANT CREATE ON DATABASE "{database}" TO {admin_role}')
    base = {k: v for k, v in parse_dsn(dsn).items() if k in ("host", "port", "dbname")}
    admin_dsn = make_dsn(**base, user=admin_role, password="adm")
    dota_dsn = make_dsn(**base, user=dota_role, password="s3cret")
    adm = psycopg2.connect(admin_dsn)
    with adm, adm.cursor() as c:  # an "HLTV" table the Dota login must never reach
        c.execute(f"CREATE SCHEMA {hltv_schema}")
        c.execute(f"CREATE TABLE {hltv_schema}.match_overview (id int)")
        c.execute(f"INSERT INTO {hltv_schema}.match_overview VALUES (1)")
        c.execute(f"CREATE ROLE {reader_role} LOGIN PASSWORD 'rdr'")  # like hltv_reader
        c.execute(f"GRANT USAGE ON SCHEMA {hltv_schema} TO {reader_role}")
        c.execute(f"GRANT SELECT ON {hltv_schema}.match_overview TO {reader_role}")
    adm.close()
    yield {"reader_dsn": make_dsn(**base, user=reader_role, password="rdr"), "reader": reader_role,"admin_dsn": admin_dsn, "dota_dsn": dota_dsn, "admin": admin_role, "dota": dota_role,
           "hltv_schema": hltv_schema, "schema": dota_schema}
    for schema in (dota_schema, hltv_schema):
        cur.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
    for role in (reader_role, dota_role, admin_role):
        cur.execute(f"SELECT 1 FROM pg_roles WHERE rolname = '{role}'")
        if cur.fetchone():
            cur.execute(f"DROP OWNED BY {role}")
            cur.execute(f"DROP ROLE {role}")
    su.close()


def refused(dsn, query):
    con = psycopg2.connect(dsn)
    try:
        with con.cursor() as cur:
            cur.execute(query)
        return False
    except psycopg2.Error:
        return True
    finally:
        con.close()


def test_dota_login_owns_its_schema_and_nothing_else(shared):
    assert setup(shared["admin_dsn"], shared["dota_dsn"], shared["schema"]) == []
    store = DotaStore({"dsn": shared["dota_dsn"]}, schema=shared["schema"])
    store.init_schema()
    store.save_series(make_series(1), html="<html></html>")
    assert store.frame("SELECT count(*) AS n FROM series")["n"][0] == 1
    store.close()

    hltv = shared["hltv_schema"]
    assert refused(shared["dota_dsn"], f"SELECT * FROM {hltv}.match_overview")
    assert refused(shared["dota_dsn"], f"DROP TABLE {hltv}.match_overview")
    assert refused(shared["dota_dsn"], f"CREATE TABLE {hltv}.evil (x int)")
    con = psycopg2.connect(shared["dota_dsn"])
    with con.cursor() as cur:
        cur.execute("SHOW statement_timeout")
        assert cur.fetchone()[0] == "2min"
        cur.execute("SELECT rolconnlimit FROM pg_roles WHERE rolname = current_user")
        assert cur.fetchone()[0] == CONNECTION_LIMIT == 10
    con.close()

    # the HLTV user still reads everything (its whole-database backup and restore)
    con = psycopg2.connect(shared["admin_dsn"])
    with con.cursor() as cur:
        cur.execute(f"SELECT count(*) FROM {shared['schema']}.series")
        assert cur.fetchone()[0] == 1
    con.close()


def test_setup_is_idempotent_and_hands_the_schema_back_after_an_hltv_restore(shared):
    setup(shared["admin_dsn"], shared["dota_dsn"], shared["schema"])
    store = DotaStore({"dsn": shared["dota_dsn"]}, schema=shared["schema"])
    store.init_schema()
    store.close()
    # what pg_restore --no-owner as the HLTV user leaves: schema and tables owned by HLTV
    con = psycopg2.connect(shared["admin_dsn"])
    with con, con.cursor() as cur:
        cur.execute(f"DROP SCHEMA {shared['schema']} CASCADE")
        cur.execute(f"CREATE SCHEMA {shared['schema']}")
        cur.execute(f"CREATE TABLE {shared['schema']}.series (series_id bigint PRIMARY KEY)")
    con.close()
    assert refused(shared["dota_dsn"], f"INSERT INTO {shared['schema']}.series VALUES (1)")

    setup(shared["admin_dsn"], shared["dota_dsn"], shared["schema"])
    setup(shared["admin_dsn"], shared["dota_dsn"], shared["schema"])  # again: no error
    assert not refused(shared["dota_dsn"], f"INSERT INTO {shared['schema']}.series VALUES (1)")
    con = psycopg2.connect(shared["admin_dsn"])
    with con.cursor() as cur:
        cur.execute("SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = %s", (shared["schema"],))
        assert cur.fetchone()[0] == shared["dota"]
    con.close()


def test_setup_refuses_unsafe_logins(shared):
    base = parse_dsn(shared["dota_dsn"])
    with pytest.raises(SetupError, match="HLTV login itself"):
        setup(shared["admin_dsn"], make_dsn(**{**base, "user": shared["admin"]}), shared["schema"])
    with pytest.raises(SetupError, match="password"):
        setup(shared["admin_dsn"], make_dsn(**{k: v for k, v in base.items() if k != "password"}),
              shared["schema"])
    with pytest.raises(SetupError, match="cannot be the Dota login"):
        setup(shared["admin_dsn"], make_dsn(**{**base, "user": "postgres"}), shared["schema"])
    with pytest.raises(ValueError):
        setup(shared["admin_dsn"], shared["dota_dsn"], "public")


def test_hltv_readers_can_read_dota_tables_and_nothing_more(shared):
    """The grader reads Dota with the HLTV reader login (or DOTA_READ_DSN): every login that may
    read the HLTV tables gets SELECT on the Dota schema, including tables created later."""
    hltv_table = f"{shared['hltv_schema']}.match_overview"
    setup(shared["admin_dsn"], shared["dota_dsn"], shared["schema"], hltv_table=hltv_table)
    store = DotaStore({"dsn": shared["dota_dsn"]}, schema=shared["schema"])
    store.init_schema()  # tables made AFTER the grant: default privileges cover them
    store.save_series(make_series(1))
    store.close()
    con = psycopg2.connect(shared["reader_dsn"])
    with con.cursor() as cur:
        cur.execute(f"""SELECT count(*) FROM {shared['schema']}.game_players p
                        JOIN {shared['schema']}.games g USING (map_id)
                        JOIN {shared['schema']}.series s ON s.series_id = g.series_id""")
        assert cur.fetchone()[0] == 20
        # the model-data tables (OpenDota lanes, snapshots) and the first-seen columns too
        for table in ("game_meta", "game_player_lanes", "opendota_status", "series_lineup_snapshots",
                      "prop_line_snapshots", "odds_snapshots", "player_backfill", "backfill_queue",
                      "early_refetch"):
            cur.execute(f"SELECT count(*) FROM {shared['schema']}.{table}")
        cur.execute(f"SELECT count(first_seen_at) FROM {shared['schema']}.game_players")
        assert cur.fetchone()[0] == 20
        cur.execute(f"SELECT count(*) FROM {shared['schema']}.odds_snapshots")
        assert cur.fetchone()[0] == 2
    con.close()
    assert refused(shared["reader_dsn"], f"INSERT INTO {shared['schema']}.game_player_lanes (map_id, account_id) VALUES (1, 1)")
    assert refused(shared["reader_dsn"], f"INSERT INTO {shared['schema']}.scraper_state (key) VALUES ('x')")
    assert refused(shared["reader_dsn"], f"DELETE FROM {shared['schema']}.series")
    assert refused(shared["dota_dsn"], f"SELECT * FROM {hltv_table}")  # still fenced the other way
