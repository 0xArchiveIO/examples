"""API key, paging, retries and UTC time helpers."""
import os
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

API = 'https://api.0xarchive.io'
DAY_MS = 86_400_000


def window(day=None):
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=1) if day is None else datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=timezone.utc)
    if start >= today:
        raise SystemExit('Choose a UTC day that has ended.')
    a = int(start.timestamp() * 1000)
    return a, a + DAY_MS


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def ms(stamp):
    dt = datetime.fromisoformat(stamp)
    if dt.tzinfo is None:
        raise ValueError('Expected a timestamp with a UTC offset')
    return (dt - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


class Client:
    """Safe to share between threads. Sends at most 10 requests a second; Free allows 15."""

    def __init__(self):
        key = os.environ.get('OXARCHIVE_API_KEY', '').strip()
        if not key:
            raise SystemExit('Set OXARCHIVE_API_KEY first. Free key: https://0xarchive.io/signup')
        self.headers = {'X-API-Key': key, 'User-Agent': '0xarchive-examples', '0xArchive-Version': '2026-10-01'}
        self.local, self.lock = threading.local(), threading.Lock()
        self.last, self.credits = 0.0, 0

    def get(self, path, params):
        if not hasattr(self.local, 'session'):
            self.local.session = requests.Session()
            self.local.session.headers.update(self.headers)
        for attempt in range(6):
            with self.lock:
                time.sleep(max(0.0, self.last + 0.1 - time.monotonic()))
                self.last = time.monotonic()
            try:
                r = self.local.session.get(API + path, params=params, timeout=90, allow_redirects=False)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == 5:
                    raise SystemExit(f'No answer from {path}') from None
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                with self.lock:
                    self.credits += 1  # one credit per page of up to 1,000 books
                return r.json()
            if attempt == 5 or (r.status_code != 429 and r.status_code < 500):
                raise SystemExit(f'HTTP {r.status_code} on {path}: {r.text[:300]}')
            wait = r.headers.get('Retry-After', '')
            time.sleep(float(wait) if wait.isdigit() else 2 ** attempt)

    def pages(self, path, params):
        params, seen = dict(params), set()
        while True:
            body = self.get(path, params)
            yield body['data']
            if body['meta']['has_more'] is False:
                return
            cursor = body['meta'].get('next_cursor')
            if not cursor or cursor in seen:
                raise ValueError(f'Missing or repeated cursor on {path}')
            seen.add(cursor)
            params['cursor'] = cursor
