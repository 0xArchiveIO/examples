"""Small, bounded JSON client used only by the downloader."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

API = 'https://api.0xarchive.io'
VENUE = 'https://api.hyperliquid.xyz/info'
CORE = '/v1/hyperliquid'
LIMITS = {'candles': 10000, 'openinterest': 1000}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def request(url, headers, payload=None):
    opener = build_opener(ProxyHandler({}), NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(Request(url, payload, headers), timeout=45) as response:
                return json.load(response)
        except HTTPError as exc:
            code = '?'
            try:
                code = json.loads(exc.read(2048)).get('error_code', '?')
            except (ValueError, AttributeError):
                pass
            if attempt == 2 or not (code == 'rate_limited' or exc.code == 503):
                raise RuntimeError(f'{url.split("?")[0]}: HTTP {exc.code} ({code})') from None
            wait = exc.headers.get('Retry-After', '')
            time.sleep(min(int(wait), 30) if wait.isdigit() else 2 ** attempt)
        except (URLError, TimeoutError):
            # Do not retry an unknown metering outcome.
            raise RuntimeError(f'{url.split("?")[0]}: no response; check connection') from None


def venue(**payload):
    return request(VENUE, {'Content-Type': 'application/json'}, json.dumps(payload).encode())


class Archive:
    def __init__(self, cap=799):
        key = os.getenv('OXARCHIVE_API_KEY', '').strip()
        if not key:
            raise ValueError('Set OXARCHIVE_API_KEY for download.py')
        self.headers = {'X-API-Key': key, '0xArchive-Version': '2026-10-01', 'User-Agent': '0xarchive-examples'}
        self.cap, self.pages = cap, []
        self.last = 0.0

    def get(self, path, params=None):
        time.sleep(max(0., self.last + .105 - time.monotonic()))
        self.last = time.monotonic()
        return request(API + path + ('?' + urlencode(params) if params else ''), self.headers)

    def rows(self, route, coin, start, end, **options):
        path = f'{CORE}/{route}/{quote(coin, safe="")}'
        params = dict(start=start, end=end-1, limit=LIMITS[route], **options)
        seen = set()
        while True:
            if len(self.pages) >= self.cap:
                raise RuntimeError('Archive page credit cap reached')
            self.pages.append(dict(route=route, coin=coin, rows=None, **options))
            body = self.get(path, params)
            rows, meta = body['data'], body['meta']
            if body['success'] is not True or not isinstance(rows, list) or len(rows) > LIMITS[route]:
                raise ValueError(f'Unexpected page on {path}')
            self.pages[-1]['rows'] = len(rows)  # one credit per page at these limits
            more, cursor = meta['has_more'], meta.get('next_cursor')
            if type(more) is not bool or (more and (not rows or not cursor or cursor in seen)) or (not more and cursor):
                raise ValueError(f'Contradictory cursor on {path}')
            yield from rows
            if not more:
                break
            seen.add(cursor)
            params['cursor'] = cursor
