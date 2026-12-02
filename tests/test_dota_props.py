import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from dota.props import validate
from test_dota_store import dsn  # noqa: F401 (fixture)

def test_complete_dota_only():
    row={'relationships':{'league':{'data':{'id':'174'}}}}
    assert validate({'data':[row]})['data']==[row]
    assert validate({'data':[]})['data']==[]
    for body in ({'data':[row],'links':{'next':'next'}}, {'data':[row]*1000},
                 {'data':[{'relationships':{'league':{'data':{'id':'265'}}}}]}, {}):
        with pytest.raises(ValueError): validate(body)


def board(line=4.5, status='pre_game', odds_type='standard', extra=()):
    proj = {'type': 'projection', 'id': '777',
            'attributes': {'line_score': line, 'odds_type': odds_type, 'status': status,
                           'start_time': '2026-12-03T10:00:00-05:00', 'stat_type': 'Kills',
                           'game_id': 'g1', 'description': 'Team B'},
            'relationships': {'league': {'data': {'type': 'league', 'id': '174'}},
                              'new_player': {'data': {'type': 'new_player', 'id': '55'}},
                              'duration': {'data': {'type': 'duration', 'id': '2'}}}}
    return {'data': [proj, *extra],
            'included': [{'type': 'new_player', 'id': '55', 'attributes': {'name': 'Yatoro'}},
                         {'type': 'duration', 'id': '2', 'attributes': {'name': 'Maps 1-2'}}]}


def test_snapshot_rows():
    from dota.props import snapshot_rows
    (row,) = snapshot_rows(validate(board()))
    assert row[:10] == ('777', '55', 'Yatoro', 'Kills', 'Maps 1-2', 4.5, 'standard',
                        '2026-12-03T10:00:00-05:00', 'g1', 'pre_game')
    assert json.loads(row[10])['id'] == '777'


def test_line_snapshots_append_only_on_change(dsn):
    from dota.props import save_line_snapshots
    from dota.store import DotaStore

    schema = f"dota_test_{uuid.uuid4().hex[:8]}"
    s = DotaStore({'dsn': dsn}, schema=schema)
    s.init_schema()
    try:
        t0 = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)

        def save(body, minutes):
            with s.con, s.con.cursor() as cur:
                return save_line_snapshots(cur, validate(body), t0 + timedelta(minutes=minutes), schema)

        assert save(board(), 0) == 1          # first sighting
        assert save(board(), 20) == 0         # unchanged
        assert save(board(line=5.5), 40) == 1  # line moved
        assert save(board(line=5.5, odds_type='demon'), 60) == 1
        assert save(board(line=5.5, odds_type='demon', status='in_game'), 80) == 1
        assert save(board(line=4.5), 100) == 1  # back to an earlier line: still a change
        assert save(board(line=4.5), 120) == 0
        rows = s.frame('SELECT line, odds_type, status, player_name, period, raw FROM prop_line_snapshots '
                       'ORDER BY observed_at')
        assert [float(x) for x in rows.line] == [4.5, 5.5, 5.5, 5.5, 4.5]
        assert rows.player_name.unique().tolist() == ['Yatoro'] and rows.period[0] == 'Maps 1-2'
        assert rows.raw[0]['attributes']['line_score'] == 4.5
    finally:
        s.con.rollback()
        with s.con, s.con.cursor() as cur:
            cur.execute(f'DROP SCHEMA {schema} CASCADE')
        s.close()


def test_main_keeps_the_board_write_and_survives_a_missing_history_table(monkeypatch, capsys):
    """The scraper_state board (read by the grader) is written first, in its own transaction;
    the line history after it never fails the run."""
    import io

    import psycopg2

    from dota import props

    executed = []

    class Cur:
        def __init__(self):
            self.last = None

        def execute(self, sql, params=None):
            executed.append(sql)
            self.last = sql

        def fetchone(self):
            return (None,) if 'to_regclass' in self.last else (1,)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Con:
        def cursor(self):
            return Cur()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def close(self):
            pass

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setenv('DOTA_DB_DSN', 'host=x')
    monkeypatch.setattr(props, 'urlopen', lambda req, timeout: Resp(json.dumps(board()).encode()))
    monkeypatch.setattr(psycopg2, 'connect', lambda *a, **k: Con())
    props.main()
    out = capsys.readouterr().out
    assert 'Saved complete Dota PrizePicks snapshot: 1 rows' in out and 'No dota.prop_line_snapshots' in out
    assert 'INSERT INTO dota.scraper_state' in executed[1] and not any('prop_line_snapshots (' in e for e in executed)
