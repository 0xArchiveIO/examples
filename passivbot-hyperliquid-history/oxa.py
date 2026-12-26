"""Small 0xArchive JSON client. One credit per successful page at these limits."""
import json
import os
import time
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

API = 'https://api.0xarchive.io/v1/hyperliquid'
LIMITS = {'candles': 10_000, 'trades': 1_000}
WINDOW_ERROR = 'The Free plan reads the most recent 30 days; longer history needs Build or higher.'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def timestamp(value):
    if not isinstance(value, str) or not value.endswith('Z'):
        raise ValueError('Expected a UTC archive timestamp')
    dt = datetime.fromisoformat(value)
    if dt.microsecond % 1000:
        raise ValueError('Expected a timestamp in whole milliseconds')
    return int(dt.timestamp()) * 1000 + dt.microsecond // 1000


def venue_hours(coin, start, end):
    """Hyperliquid's own trade count per hour: free, no key, latest 5,000 hours."""
    body = dict(type='candleSnapshot', req=dict(coin=coin, interval='1h', startTime=start, endTime=end - 1))
    request = Request('https://api.hyperliquid.xyz/info', json.dumps(body).encode(), {'Content-Type': 'application/json'})
    try:
        with build_opener(NoRedirect()).open(request, timeout=45) as response:
            hours = {bar['t']: bar['n'] for bar in json.load(response)}
    except (OSError, ValueError, KeyError, TypeError):
        hours = {}
    if not hours and end > (time.time() - 5_000 * 3600) * 1000:
        print(f'{coin}: no hourly counts from Hyperliquid, so every empty stretch is checked in the 0xArchive API.')
    return hours


class Archive:
    def __init__(self):
        key = os.getenv('OXARCHIVE_API_KEY', '').strip()
        if not key:
            raise ValueError('Set OXARCHIVE_API_KEY before running export_candles.py.')
        self.headers = {'X-API-Key': key, 'User-Agent': '0xarchive-examples'}
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.credits = 0
        self.last = 0.0

    def get(self, url):
        for attempt in range(3):
            time.sleep(max(0.0, self.last + 0.105 - time.monotonic()))
            self.last = time.monotonic()
            try:
                with self.opener.open(Request(url, headers=self.headers), timeout=45) as response:
                    self.credits += 1
                    return json.load(response)
            except HTTPError as exc:
                with exc:
                    try:
                        error = json.loads(exc.read(2048))
                        codes = [error.get(k) for k in ('error_code', 'code', 'reason')]
                        detail = error.get('error') or error.get('message')
                    except (ValueError, AttributeError):
                        codes, detail = [], None
                if exc.code == 403 and any(code in ('historical_depth_exceeded',
                        'history_window_exceeded', 'today_needs_build') for code in codes):
                    raise ValueError(WINDOW_ERROR) from None
                if attempt == 2 or not ('rate_limited' in codes or exc.code == 503):
                    reason = f': {detail}' if isinstance(detail, str) else '.'
                    raise ValueError(f'0xArchive returned HTTP {exc.code}{reason}') from None
                wait = exc.headers.get('Retry-After', '')
                time.sleep(min(int(wait), 30) if wait.isdigit() else 2 ** attempt)
            except (URLError, TimeoutError):
                raise ValueError('No response from 0xArchive; check the connection.') from None

    def rows(self, route, coin, start, end, **options):
        path = f'{API}/{route}/{quote(coin, safe="")}'
        params: dict[str, int | str] = dict(start=start, end=end - 1, limit=LIMITS[route], **options)
        seen = set()
        while True:
            page = self.get(f'{path}?{urlencode(params)}')
            rows, meta = page['data'], page['meta']
            if (page['success'] is not True or not isinstance(rows, list)
                    or len(rows) > LIMITS[route] or meta['count'] != len(rows)
                    or meta['symbol'] != coin or meta['venue'] != 'hyperliquid'):
                raise ValueError(f'Unexpected {route} page for {coin}.')
            if meta.get('clamped_to') is not None or meta.get('notice'):
                raise ValueError(f'0xArchive did not return the full {route} window for {coin}.')
            for key, bound in (('coverage_from', start + (route == 'trades')), ('finalized_through', end - 1)):
                value = meta.get(key)
                if value is not None:
                    value = timestamp(value) if isinstance(value, str) else value
                    if type(value) is not int or (value > bound if key == 'coverage_from' else value < bound):
                        raise ValueError(f'0xArchive did not establish full {route} coverage for {coin}.')
            more, cursor = meta['has_more'], meta.get('next_cursor')
            if more is False and cursor is None:
                yield from rows
                return
            if more is not True or not rows or not isinstance(cursor, str) or not cursor or cursor in seen:
                raise ValueError(f'Invalid {route} pagination for {coin}.')
            yield from rows
            seen.add(cursor)
            params['cursor'] = cursor
