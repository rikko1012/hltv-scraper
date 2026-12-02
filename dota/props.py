"""One scheduled PrizePicks Dota read, saved separately from HLTV props.

No browser, proxy, or retry on provider errors. Failed/partial reads never replace
the last complete snapshot. Serving code checks the original observation time.
"""
import json
import os
from datetime import datetime, timezone
from urllib.request import Request, urlopen

KEY = 'prizepicks_board_v1'
URL = 'https://partner-api.prizepicks.com/projections?league_id=174&per_page=1000&single_stat=true&game_mode=pickem'


def validate(body):
    if not isinstance(body, dict) or not isinstance(body.get('data'), list):
        raise ValueError('Unexpected PrizePicks response')
    if (body.get('links') or {}).get('next') or len(body['data']) >= 1000:
        raise ValueError('Incomplete PrizePicks board')
    for row in body['data']:
        league = row.get('relationships', {}).get('league', {}).get('data', {})
        if str(league.get('id')) != '174':
            raise ValueError('Unexpected league in Dota board')
    return body


def _ref(resource, rel):
    data = ((resource.get('relationships') or {}).get(rel) or {}).get('data')
    return data if isinstance(data, dict) else {}


def snapshot_rows(body):
    """One row per projection: (projection_id, pp_player_id, player_name, stat_type, period,
    line, odds_type, start_time, game_id, status, raw JSON)."""
    included = {(r.get('type'), str(r.get('id'))): r for r in body.get('included') or []
                if isinstance(r, dict)}
    rows = []
    for p in body['data']:
        if not isinstance(p, dict) or p.get('id') is None:
            continue
        a = p.get('attributes') or {}
        player_ref = _ref(p, 'new_player')
        player = (included.get(('new_player', str(player_ref.get('id')))) or {}).get('attributes') or {}
        duration = _ref(p, 'duration')
        period = ((included.get(('duration', str(duration.get('id')))) or {}).get('attributes') or {}).get('name')
        stat_ref = _ref(p, 'stat_type')
        stat = a.get('stat_type') or ((included.get(('stat_type', str(stat_ref.get('id')))) or {})
                                      .get('attributes') or {}).get('name')
        rows.append((str(p['id']), str(player_ref['id']) if player_ref.get('id') is not None else None,
                     player.get('display_name') or player.get('name'), stat, period,
                     a.get('line_score'), a.get('odds_type'), a.get('start_time'),
                     str(a['game_id']) if a.get('game_id') is not None else None, a.get('status'),
                     json.dumps(p, separators=(',', ':'))))
    return rows


SNAPSHOT_SQL = """
    INSERT INTO {schema}.prop_line_snapshots (projection_id, observed_at, pp_player_id, player_name,
        stat_type, period, line, odds_type, start_time, game_id, status, raw)
    SELECT v.projection_id, v.observed_at, v.pp_player_id, v.player_name, v.stat_type, v.period,
           v.line, v.odds_type, v.start_time, v.game_id, v.status, v.raw
    FROM (VALUES %s) AS v (projection_id, observed_at, pp_player_id, player_name, stat_type, period,
                           line, odds_type, start_time, game_id, status, raw)
    LEFT JOIN LATERAL (
        SELECT true AS found, l.line, l.odds_type, l.status, l.start_time
        FROM {schema}.prop_line_snapshots l WHERE l.projection_id = v.projection_id
        ORDER BY l.observed_at DESC LIMIT 1) last ON true
    WHERE last.found IS NULL
       OR (last.line, last.odds_type, last.status, last.start_time)
          IS DISTINCT FROM (v.line, v.odds_type, v.status, v.start_time)
    ON CONFLICT DO NOTHING
    RETURNING 1
"""
SNAPSHOT_TEMPLATE = ('(%s::text, %s::timestamptz, %s::text, %s::text, %s::text, %s::text, %s::numeric,'
                     ' %s::text, %s::timestamptz, %s::text, %s::text, %s::jsonb)')


def save_line_snapshots(cur, body, observed, schema='dota'):
    """Append a row per projection that is new or whose line / odds type / status / start time
    changed since its latest stored row (one statement). Returns the rows appended."""
    from psycopg2.extras import execute_values

    rows = [(r[0], observed, *r[1:]) for r in snapshot_rows(body)]
    if not rows:
        return 0
    return len(execute_values(cur, SNAPSHOT_SQL.replace('{schema}', schema), rows,
                              template=SNAPSHOT_TEMPLATE, page_size=len(rows), fetch=True))


def main():
    import psycopg2
    req = Request(URL, headers={'Accept':'application/json',
        'Origin':'https://app.prizepicks.com', 'Referer':'https://app.prizepicks.com/',
        'User-Agent':'Mozilla/5.0'})
    with urlopen(req, timeout=25) as response:
        body = validate(json.load(response))
    observed = datetime.now(timezone.utc).isoformat()
    saved = json.dumps({'observed_at':observed, 'body':body}, separators=(',', ':'))
    con = psycopg2.connect(os.environ['DOTA_DB_DSN'], connect_timeout=10)
    try:
        with con:
            with con.cursor() as c:
                c.execute('SET statement_timeout=10000')
                c.execute('''INSERT INTO dota.scraper_state(key,value,updated_at)
                    VALUES(%s,%s,now()) ON CONFLICT(key) DO UPDATE
                    SET value=excluded.value,updated_at=excluded.updated_at''', (KEY,saved))
        print('Saved complete Dota PrizePicks snapshot:', len(body['data']), 'rows at', observed)
        # Line history, after (and apart from) the board above: a problem here never touches it.
        try:
            with con:
                with con.cursor() as c:
                    c.execute('SET statement_timeout=20000')
                    c.execute("SELECT to_regclass('dota.prop_line_snapshots')")
                    if c.fetchone()[0] is None:
                        print('No dota.prop_line_snapshots table yet (dota-collector init-db creates it)')
                    else:
                        print('Line changes recorded:', save_line_snapshots(c, body, observed))
        except psycopg2.Error as e:
            print('Could not record line changes:', str(e).strip())
    finally:
        con.close()


if __name__ == '__main__':
    main()
