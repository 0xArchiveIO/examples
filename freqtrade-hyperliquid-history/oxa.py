"""Requests to 0xArchive (with your key) and to Hyperliquid (without it)."""
import json
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

API, INFO = 'https://api.0xarchive.io/v1/hyperliquid/', 'https://api.hyperliquid.xyz/info'
HOUR, DAY = 3_600_000, 86_400_000
LIMITS = {'candles': 10_000, 'trades': 1_000}
WINDOW = 'The Free plan reads the most recent 30 days; longer history needs Build or higher.'


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = build_opener(ProxyHandler({}), NoRedirect())


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.utcoffset() is None:
        raise ValueError('Missing UTC offset on archive timestamp.')
    return int(dt.timestamp()) * 1000 + dt.microsecond // 1000


def venue(**payload):
    request = Request(INFO, json.dumps(payload).encode(), {'Content-Type': 'application/json'})
    for _ in range(12):
        try:
            with OPENER.open(request, timeout=45) as res:
                return json.load(res)
        except HTTPError as exc:
            exc.close()
            if exc.code != 429:
                raise ValueError(f'Hyperliquid returned HTTP {exc.code}.') from None
            time.sleep(10)  # its limit is per minute, and months of funding can reach it
        except OSError:
            break
    raise ValueError('No response from Hyperliquid; try again in a few minutes.')


def venue_hours(coin, start, end):
    try:
        bars = venue(type='candleSnapshot', req=dict(coin=coin, interval='1h', startTime=start, endTime=end-1))
        return {r['t']: r['n'] for r in bars if r['s'] == coin and start <= r['t'] < end}
    except (ValueError, TypeError, KeyError):
        return {}  # Missing native counts trigger archive trades checks, not assumed inactivity.


class Archive:
    def __init__(self, key):
        if not key:
            raise ValueError('Set OXARCHIVE_API_KEY first. A free key works: https://0xarchive.io/signup')
        self.headers = {'X-API-Key': key, 'User-Agent': '0xarchive-examples'}
        self.last, self.credits = 0., 0

    def get(self, route, params):
        for attempt in range(3):
            time.sleep(max(0., self.last + .105 - time.monotonic()))
            self.last = time.monotonic()
            try:
                with OPENER.open(Request(f'{API}{route}?{urlencode(params)}', headers=self.headers), timeout=45) as res:
                    self.credits += 1
                    return json.load(res)
            except HTTPError as exc:
                with exc:
                    try:
                        error = json.loads(exc.read(2048))
                        codes = [error.get(k) for k in ('error_code', 'code', 'reason')]
                        detail = error.get('error') or error.get('message')
                    except (ValueError, AttributeError):
                        codes, detail = [], None
                if exc.code == 403 and set(codes) & {'historical_depth_exceeded', 'history_window_exceeded', 'today_needs_build'}:
                    raise ValueError(WINDOW) from None
                if attempt == 2 or exc.code not in (429, 503) or 'insufficient_credits' in codes:
                    raise ValueError(f'0xArchive returned HTTP {exc.code}' + (f': {detail}' if isinstance(detail, str) else '.')) from None
                wait = exc.headers.get('Retry-After', '')
                time.sleep(min(int(wait), 30) if wait.isdigit() else 2 ** attempt)
            except OSError:
                raise ValueError('No response from 0xArchive; check the connection.') from None

    def rows(self, route, coin, start, end, **options):
        for left in range(start, end, 29 * DAY):
            right = min(left + 29 * DAY, end) - 1
            params: dict[str, int | str] = dict(start=left, end=right, limit=LIMITS[route], **options)
            seen = set()
            while True:
                body = self.get(f'{route}/{quote(coin, safe="")}', params)
                rows, meta = body['data'], body['meta']
                if (body['success'] is not True or not isinstance(rows, list) or len(rows) > LIMITS[route]
                        or meta['count'] != len(rows) or meta['symbol'] != coin or meta['venue'] != 'hyperliquid'):
                    raise ValueError(f'{coin}: unexpected {route} page.')
                for field, bound in [('coverage_from', left + (route == 'trades')), ('finalized_through', right)]:
                    value = meta.get(field)
                    value = timestamp(value) if isinstance(value, str) else value
                    if value is not None and (value > bound if field == 'coverage_from' else value < bound):
                        raise ValueError(f'{coin}: {route} does not cover the requested window.')
                more, cursor = meta['has_more'], meta.get('next_cursor')
                if meta.get('clamped_to') is not None or meta.get('notice'):
                    raise ValueError(f'{coin}: {route} did not return the requested window.')
                if type(more) is not bool or (more and (not rows or not isinstance(cursor, str) or not cursor or cursor in seen)) or (not more and cursor is not None):
                    raise ValueError(f'{coin}: invalid {route} pagination.')
                yield from rows
                if not more:
                    break
                seen.add(cursor)
                params = {**params, 'cursor': cursor}
