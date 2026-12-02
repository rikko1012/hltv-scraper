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
    finally:
        con.close()


if __name__ == '__main__':
    main()
