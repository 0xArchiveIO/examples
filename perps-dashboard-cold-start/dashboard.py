"""Backfill Hyperliquid or Lighter perpetuals, then request only absent UTC hours.

python dashboard.py
python dashboard.py --venue lighter
python dashboard.py --end 2026-12-21
"""
import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import oxa

HOUR = 3_600_000
DAY = 24 * HOUR
MARKETS = ('BTC', 'ETH', 'SOL')
# What open_interest counts on each venue: https://docs.0xarchive.io/rest-api/open-interest
VENUES = {'hyperliquid': 'coins, both sides', 'lighter': 'US dollars, one side'}
SERIES = {'funding': ('funding_rate', 14), 'openinterest': ('open_interest', 8)}
SCHEMA = '''CREATE TABLE IF NOT EXISTS hourly (
    symbol TEXT NOT NULL, series TEXT NOT NULL, hour_ms INTEGER NOT NULL,
    value TEXT NOT NULL, PRIMARY KEY (symbol, series, hour_ms)
) WITHOUT ROWID'''


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def missing_ranges(start, end, stored):
    """Coalesce adjacent gaps, including a missing tail, into half-open ranges."""
    left = start
    for hour in sorted(stored):
        if left < hour:
            yield left, hour
        left = hour + HOUR
    if left < end:
        yield left, end


def fetch(api, venue, symbol, series, start, end):
    # Even the longest gap (14 days) fits in a single 1,000-row page.
    params = dict(start=start, end=end - 1, interval='1h', limit=1000)
    body = api.get(f'/v1/{venue}/{series}/{symbol}', params)
    rows, meta = body['data'], body['meta']
    if (body.get('success') is not True or not isinstance(rows, list)
            or meta.get('venue') != venue or meta.get('symbol') != symbol
            or meta.get('has_more') is not False or meta.get('next_cursor')
            or meta.get('count') != len(rows)):
        raise ValueError(f'Incomplete or unexpected page for {symbol} {series}')
    values = {}
    for row in rows:
        dt = datetime.fromisoformat(row['timestamp'])
        if dt.tzinfo is None or dt.microsecond or dt.minute or dt.second:
            raise ValueError('Expected an hourly timestamp with a timezone')
        t = int(dt.timestamp()) * 1000
        if row['symbol'] != symbol or not start <= t < end or t % HOUR or t in values:
            raise ValueError(f'Wrong market, invalid hour or duplicate for {symbol} {series}')
        value = Decimal(row[SERIES[series][0]])
        if not value.is_finite() or (series == 'openinterest' and value < 0):
            raise ValueError(f'Invalid {series} observation')
        values[t] = value
    return values


def sync(db, api, venue, symbol, series, start, end):
    stored = db.execute('''SELECT hour_ms, value FROM hourly
                           WHERE symbol=? AND series=? AND hour_ms>=? AND hour_ms<?''',
                        (symbol, series, start, end))
    values = {hour: Decimal(value) for hour, value in stored}
    for left, right in missing_ranges(start, end, values):
        batch = fetch(api, venue, symbol, series, left, right)
        # Commit each validated range. A restart can resume after a later failure.
        with db:
            db.executemany('INSERT INTO hourly VALUES (?, ?, ?, ?)',
                           [(symbol, series, t, str(v)) for t, v in batch.items()])
        values.update(batch)
    return values


def change(oi, end):
    latest = end - HOUR
    before = oi.get(latest - DAY)
    if not before or latest not in oi:
        return None
    return round(float(100 * (oi[latest] - before) / before), 2)


def backfill(db, api, end, venue):
    db.execute(SCHEMA)
    initial = db.total_changes
    markets = {}
    for symbol in MARKETS:
        market = markets[symbol] = {}
        for series, (field, days) in SERIES.items():
            start = end - days * DAY
            values = sync(db, api, venue, symbol, series, start, end)
            gaps = [utc(t) for t in range(start, end, HOUR) if t not in values]
            day_one = {t: v for t, v in values.items() if t >= end - DAY}
            market[field] = dict(start=utc(start), days=days, expected_hours=days * 24,
                                 hours=len(values), last_day_hours=len(day_one), missing_utc=gaps)
            if series == 'openinterest':
                market[field]['change_24h_pct'] = change(values, end)
                market[field]['last_day_only_change_24h_pct'] = change(day_one, end)
            print(f'{symbol} {field}: {len(values)}/{days * 24} hours, {len(gaps)} missing')
    return dict(venue=venue, interval='1h', open_interest_unit=VENUES[venue], end_exclusive=utc(end), markets=markets,
                inserted=db.total_changes - initial, requests=api.fetched,
                estimated_credits=api.fresh_credits)


def chart(report, path):
    plt = oxa.style()
    btc = report['markets']['BTC']
    day = datetime.fromisoformat(report['end_exclusive']).date() - timedelta(days=1)
    fig = plt.figure(figsize=(6.4, 6.4))
    ax = fig.add_axes([0, 0, 1, 1], xlim=(0, 1), ylim=(0, 1))
    ax.set_axis_off()

    def text(x, y, label, size=15, color=oxa.INK, bold=False):
        ax.text(x, y, label, va='center', ha='left', fontsize=size, color=color,
                family='DejaVu Sans', weight='bold' if bold else 'normal')

    funding, oi = btc['funding_rate'], btc['open_interest']
    if all(s['hours'] == s['expected_hours'] for s in (funding, oi)):
        title = ("Backfill gives a new BTC dashboard\n"
                 f"{funding['days']} days of funding and {oi['days']} days of\n"
                 "open interest on day one")
    else:
        title = 'BTC dashboard after day one:\nbackfill with missing hours'
    text(.04, .895, title, 20, bold=True)
    text(.04, .765, 'Hours of history available after the first UTC day', 16)
    modes = [('Without backfill', 'last_day_hours', '#858b90'),
             ('With backfill', 'hours', '#10733d')]
    for x, (mode, _, color) in zip((.04, .55), modes):
        ax.barh(.69, .05, height=.035, left=x, color=color)
        text(x + .07, .69, mode, 16)
    scale = .78 / funding['expected_hours']
    for y, label, series in [(.585, 'Funding observations', funding),
                             (.305, 'Open interest', oi)]:
        text(.04, y, label, 17, bold=True)
        for dy, (_, key, color) in zip((.07, .145), modes):
            n = series[key]
            ax.barh(y - dy, scale * n, height=.045, left=.04, color=color)
            text(.055 + scale * n, y - dy, f'{n}h', 16, bold=True)
    text(.04, .05, f"0xArchive  ·  {report['venue'].title()}  ·  Through {day:%b %d, %Y} UTC", 14, '#50555a')
    fig.savefig(path, dpi=200, pad_inches=0)
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--venue', choices=VENUES, default='hyperliquid')
    parser.add_argument('--end', help='Exclusive date YYYY-MM-DD (default: today UTC)')
    args = parser.parse_args()
    _, end = oxa.window(14, args.end)
    # Lighter gets its own folder, so one venue's rows never fill the other's gaps.
    data = Path('data') if args.venue == 'hyperliquid' else Path('data') / args.venue
    data.mkdir(parents=True, exist_ok=True)
    # SQLite is the persistent cache. Never replay an old response for a gap.
    with TemporaryDirectory(dir=data) as tmp, closing(sqlite3.connect(data / 'perps.sqlite')) as db:
        api = oxa.Client(cache_dir=tmp)
        with api.session:
            report = backfill(db, api, end, args.venue)
        chart(report, Path(tmp) / 'startup.png')
        (Path(tmp) / 'summary.json').write_text(json.dumps(report, indent=2) + '\n')
        for name in ('startup.png', 'summary.json'):
            (Path(tmp) / name).replace(data / name)
    print(f"{report['inserted']} inserted, {report['requests']} requests, "
          f"{report['estimated_credits']} estimated credits. See {data / 'summary.json'} for gaps.")


if __name__ == '__main__':
    main()
