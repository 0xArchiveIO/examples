"""Check two Hyperliquid markets before summing fill volume.

    python trade_identity.py
    python trade_identity.py --day 2026-12-20

Default: yesterday, midnight to midnight UTC. Reruns write only under data/.
"""
import argparse
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
from itertools import groupby
from pathlib import Path

import msgspec
import requests
from urllib3.exceptions import HTTPError as StreamError
from dotenv import load_dotenv

import oxa

MINUTE = 60_000
BUCKET = 60 * MINUTE
LIMIT = 10_000
BUDGET = 2_500
SIDE = {'Open Long': 'B', 'Close Short': 'B', 'Open Short': 'A', 'Close Long': 'A',
        'Short > Long': 'B', 'Long > Short': 'A'}
FLIP = {'B': 'A', 'A': 'B'}


def ms(stamp):
    if not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z', stamp):
        raise ValueError('Expected a UTC timestamp at millisecond precision.')
    moment = datetime.fromisoformat(stamp[:-1] + '+00:00')
    return (moment - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(milliseconds=1)


# Decode only requested fields. Unknown values never become Python objects.
class Fields(msgspec.Struct, frozen=True):
    coin: str
    side: str
    price: str
    size: str
    block_time: str
    bn: int
    event_index: int
    trade_id: int
    order_id: int
    crossed: bool
    direction: str | None


class Wire(Fields):
    symbol: str
    timestamp: str
    tx_hash: str
    twap_id: int | None = None
    is_liquidation: bool = False  # sparse marker; only explicit true qualifies


class Leg(Fields, forbid_unknown_fields=True):
    timestamp: int
    zero_hash: bool
    has_twap: bool
    is_liquidation: bool


class Meta(msgspec.Struct):
    count: int
    venue: str
    symbol: str
    has_more: bool
    next_cursor: str | None = None


class Page(msgspec.Struct):
    success: bool
    data: list[Wire]
    meta: Meta


def projected_leg(row, symbol):
    if row.symbol != symbol or not re.fullmatch(r'0x[0-9a-fA-F]{64}', row.tx_hash):
        raise RuntimeError('Unexpected trade symbol or transaction hash format.')
    record = {field: getattr(row, field) for field in Fields.__struct_fields__}
    record.update(timestamp=ms(row.timestamp), zero_hash=row.tx_hash == '0x' + '0' * 64,
                  has_twap=row.twap_id is not None, is_liquidation=row.is_liquidation)
    return record


def project(buffer, family) -> dict:
    page = msgspec.json.decode(buffer, type=Page)
    rows = [projected_leg(row, page.meta.symbol) for row in page.data]
    return dict(success=page.success, data=rows, meta=msgspec.to_builtins(page.meta), family=family)


def validate(page, symbol, start, end):
    meta = msgspec.convert(page['meta'], type=Meta)
    rows = page['data']
    if (page['success'] is not True or not isinstance(rows, list) or meta.count != len(rows) or len(rows) > LIMIT
            or meta.venue != 'hyperliquid' or meta.symbol != symbol
            or meta.has_more != (meta.next_cursor is not None)
            or (meta.has_more and (not rows or not meta.next_cursor.strip()))):
        raise RuntimeError('Invalid market, page count or cursor.')
    for record in rows:
        leg = msgspec.convert(record, type=Leg)
        if (leg.coin != symbol or leg.side not in FLIP or not start <= leg.timestamp < end
                or any(not re.fullmatch(r'\d+(?:\.\d+)?', v) or Decimal(v) <= 0
                       for v in (leg.price, leg.size))):
            raise RuntimeError('Unexpected market, time, side or economics.')
        ms(leg.block_time)


MAX_PAGE_COST = (LIMIT + 999) // 1000


class PageBudget:
    """Reserve before each wire attempt. Never release an unpriced attempt."""
    def __init__(self, limit):
        self.limit = limit
        self.attempts = self.pages = self.known = 0

    @property
    def unknown(self):
        return self.attempts - self.pages

    @property
    def remaining(self):
        return self.limit - self.known - MAX_PAGE_COST * self.unknown

    def reserve(self):
        if self.remaining < MAX_PAGE_COST:
            return False
        self.attempts += 1
        return True

    def settle(self, count):
        if not 0 <= count <= LIMIT or not self.unknown:
            raise RuntimeError('Invalid archive page charge.')
        self.pages += 1
        self.known += max(1, (count + 999) // 1000)


class Transport:
    """Only reached on cache misses and retries. Project before caching."""
    def __init__(self, session):
        self.session = session
        self.budget = PageBudget(BUDGET)

    def get(self, url, **kwargs):
        if not self.session.headers.get('X-API-Key'):
            raise RuntimeError('Set OXARCHIVE_API_KEY to download uncached trade pages.')
        if not self.budget.reserve():
            raise RuntimeError('Fresh credit budget exhausted. No partial window will be reported.')
        time.sleep(.08)
        with self.session.get(url, stream=True, **kwargs) as response:
            if response.status_code == 403:
                raise RuntimeError('Archive access denied for this day. Choose a recent completed UTC day '
                                   'or use a key with retained-history access. Archive charge unknown.')
            if response.status_code != 200:
                return response if response.is_redirect else self.error(response)
            try:
                body = project(response.raw.read(decode_content=True), 'hyperliquid')
                params = kwargs['params']
                validate(body, url.rsplit('/', 1)[1], params['start'], params['end']+1)
            except (ValueError, RuntimeError, TypeError, KeyError, StreamError, OSError):
                raise RuntimeError('Invalid fresh trade page. Archive charge unknown.') from None
            self.budget.settle(len(body['data']))
            response.json = lambda: body
            return response

    @staticmethod
    def error(response):
        class Error(msgspec.Struct):
            code: str | None = None
            error_code: str | None = None
            reason: str | None = None
            retry_after: int | str | None = None
        try:
            error = msgspec.to_builtins(msgspec.json.decode(response.raw.read(decode_content=True), type=Error))
        except (msgspec.DecodeError, StreamError, OSError):
            error = {}
        response.json = lambda: error
        return response


class Client(oxa.Client):
    session: Transport

    def __init__(self, day):
        cache = f'data/cache/identity-v2/{day}'
        if os.environ.get('OXARCHIVE_API_KEY'):
            super().__init__(cache)
        else:
            # The shared constructor requires a key even on a hit. The transport
            # refuses all cache misses without a key; no dummy credentials.
            self.cache_dir = cache
            self.requests = self.credits = self.fresh_credits = self.fetched = self.cache_hits = 0
            self.remaining = None
        self.session = Transport(self.session if os.environ.get('OXARCHIVE_API_KEY') else requests.Session())

    def get(self, path, params=None, kind='rows'):
        self.params = params or {}
        try:
            return super().get(path, params, kind)
        except SystemExit as exc:
            raise RuntimeError(f'{exc} Unpriced archive attempts: {self.session.budget.unknown}.') from None

    def _check(self, body, path):
        try:
            symbol = body['meta']['symbol']
            if body['family'] != 'hyperliquid' or path != route(symbol):
                raise RuntimeError('Market does not match request.')
            validate(body, symbol, self.params['start'], self.params['end'] + 1)
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError('Invalid projected page.') from exc


def route(symbol):
    return f'/v1/hyperliquid/trades/{symbol}'


def fetch(client, start, end):
    params = dict(start=start, end=end - 1, limit=LIMIT)
    markets = {symbol: [Leg(**row) for row in client.pages(route(symbol), params)
                        if start <= row['timestamp'] < end] for symbol in ('BTC', 'ETH')}
    if not all(markets.values()):
        raise RuntimeError('No fills for a selected market.')
    return {'markets': list(markets)}, markets


CHECKS = {
    'unique_tid': ('Bare ID', 'trade IDs', 'One market, block and timestamp per trade ID.'),
    'unique_block_tid': ('Block key', 'block keys', 'One event per coin, block and trade ID.'),
    'pair': ('Pair', 'events', 'Singles lack the second leg. Other malformed pairs fail.'),
    'direction': ('Direction', 'events', 'Need a matched pair and a mapped taker direction.'),
    'opposite': ('Opposite', 'events', 'Need one taker and one maker to compare sides.'),
    'inverted': ('Swapped A/B', 'events', 'Direction test after swapping both sides; failures expected.'),
    'no_repeat': ('No repeat', 'rows', 'First projected copy passes. Extra copies fail.'),
    'arrival': ('Arrival', 'events', 'No receipt timestamp is served.'),
    'accounts': ('Accounts', 'events', 'Counterparties are not compared.'),
    'replay': ('Retransmit', 'events', 'No block retransmission history is supplied.'),
    'transaction': ('Transaction', 'rows', 'Zero hashes cannot link transactions. Only a zero flag is retained.'),
    'complete': ('Coverage', 'window', 'Missing whole trades leave no legs to inspect.'),
}
KEYS = ('bare', 'block', 'event', 'verified', 'strict')


def dropped_shares(lost, base):
    # Round only this derived ratio, never the base totals or the chart inputs.
    with localcontext() as ctx:
        ctx.prec = 4
        ctx.traps[Inexact] = False
        result = {}
        for coin, amount in lost.items():
            total = Decimal(base[coin])
            if not total:
                result[coin] = None  # no matched volume
            else:
                ratio = Decimal(amount) / total
                result[coin] = format(Decimal(f'{ratio:.3e}'), 'f') if ratio else '0.0000'
        return result


def totals() -> dict:
    return {k: dict(trades=0, base=defaultdict(Decimal)) for k in KEYS}


def require(condition, detail):
    if not condition:
        raise RuntimeError(f'Identity audit reconciliation failed: {detail}')


def analyze(rows, start, end, makers=None):
    with localcontext() as ctx:
        ctx.prec = 60
        ctx.traps[Inexact] = True
        result = _analyze(rows, start, end, makers)
        flipped = [msgspec.structs.replace(r, side=FLIP[r.side]) for r in rows]
        control = _analyze(flipped, start, end, None)
        direction = result['checks']['direction']
        swapped = control['checks']['direction']
        counts = {k: swapped[k] for k in ('PASS', 'FAIL', 'UNVERIFIABLE')}
        require(direction['PASS'] == swapped['FAIL'] and direction['FAIL'] == swapped['PASS']
                and direction['UNVERIFIABLE'] == swapped['UNVERIFIABLE'], 'direction inversion')
        result['checks']['inverted'].update(counts)
        changes, hours = {}, {}
        for key, before in result['keys'].items():
            after = control['keys'][key]
            changes[key] = dict(trades=after['trades']-before['trades'],
                                base={c: after['base'][c]-v for c, v in before['base'].items()})
            hours[key] = sum(a[key] != b[key] for a, b in zip(result['buckets'], control['buckets']))
            # A side tie-break can affect only a conflicting shortcut group.
            require(not changes[key]['trades'], f'{key} inverted trade count')
            if not result['ambiguous'][key]['groups']:
                require(not hours[key] and not any(changes[key]['base'].values()), f'{key} inverted volume')
        result['inversion'] = dict(delta=changes, changed_hours=hours, direction=counts)
        result['inverted_bare_trades'] = control['keys']['bare']['trades']
        return json.loads(json.dumps(result, default=lambda value: format(value, 'f')))


def representative(r):
    # Resolve ties on the prescribed triple without ever consulting page order.
    return (r.bn, r.event_index, r.side, r.coin, r.timestamp, r.size, r.price, r.block_time,
            r.order_id, r.crossed, r.direction or '', r.direction is None, r.is_liquidation,
            r.has_twap, r.zero_hash)


def pair_errors(a, b):
    bad = [k for k in ('price', 'size', 'bn', 'block_time') if getattr(a, k) != getattr(b, k)]
    if a.crossed == b.crossed:
        bad.append('roles')
    if a.side == b.side:
        bad.append('side')
    if a.order_id == b.order_id and not (a.is_liquidation and b.is_liquidation):
        bad.append('order_id')
    return bad


def _analyze(rows, start, end, makers):
    checks = {k: {'PASS': 0, 'FAIL': 0, 'UNVERIFIABLE': 0, 'unit': unit, 'reason': reason}
              for k, (_, unit, reason) in CHECKS.items()}
    violations: dict = dict.fromkeys(('leg_count', 'roles', 'side', 'price', 'size', 'bn', 'block_time', 'order_id'), 0)
    examples = defaultdict(list)
    aggressors: dict = dict.fromkeys(('buy', 'sell'), 0)
    inferred, unpaired = aggressors.copy(), aggressors.copy()
    invalid = 0
    names = {'B': 'buy', 'A': 'sell'}
    spans = {k: dict(max_distinct=0, ids_over_one=0) for k in ('markets', 'blocks', 'event_timestamps')}
    ambiguous: dict = {k: dict(groups=0, base=defaultdict(Decimal)) for k in KEYS}
    formatting = dict(groups=0, price=0, size=0, block_time=0)
    other = Counter()
    failed_actions = Counter()
    flips = Counter()
    liquidation_count = 0
    dropped_examples = []
    liquidation_size = defaultdict(Decimal)
    missing_direction = Counter()
    keys = totals()
    buckets: list[dict] = [dict(start=oxa.iso(t), **totals()) for t in range(start, end, BUCKET)]
    single = shared = cross = multiple = sharing_ids = zero = twap = 0

    def score(key, ok):
        checks[key]['UNVERIFIABLE' if ok is None else 'PASS' if ok else 'FAIL'] += 1

    def example(reason, leg):
        if len(examples[reason]) < 3:
            examples[reason].append(dict(bn=leg.bn, trade_id=leg.trade_id))

    def add(key, leg):
        size = Decimal(leg.size)
        for out in (keys[key], buckets[(leg.timestamp - start) // BUCKET][key]):
            out['trades'] += 1
            out['base'][leg.coin] += size

    def shortcut(key, group):
        # All partitions preserve the same representative order. A singleton
        # is unverified but has no competing representative.
        a = group[0]
        add(key, a)
        if len(group) > 1:
            b = group[1]
            if len(group) > 2 or a.coin != b.coin or a.timestamp != b.timestamp or pair_errors(a, b):
                ambiguous[key]['groups'] += 1
                ambiguous[key]['base'][a.coin] += Decimal(a.size)

    ordered = sorted(rows, key=lambda r: r.trade_id)
    for _, group in groupby(ordered, key=lambda r: r.trade_id):
        unique = set()
        blocks, events = defaultdict(list), defaultdict(list)
        for leg in group:
            if not start <= leg.timestamp < end:
                raise ValueError('Out-of-window leg.')
            score('no_repeat', leg not in unique)
            if leg in unique:
                example('repeat', leg)
                continue
            unique.add(leg)
            zero += leg.zero_hash
            twap += leg.has_twap
        legs_by_rank = sorted(unique, key=representative)
        for leg in legs_by_rank:
            blocks[leg.coin, leg.bn].append(leg)
            events[leg.coin, leg.timestamp].append(leg)
        shortcut('bare', legs_by_rank)
        sizes = (len({r.coin for r in unique}), len({r.bn for r in unique}), len({r.timestamp for r in unique}))
        for stats, count in zip(spans.values(), sizes):
            stats['max_distinct'] = max(stats['max_distinct'], count)
            stats['ids_over_one'] += count > 1
        score('unique_tid', max(sizes) == 1)
        if max(sizes) > 1:
            example('collision', legs_by_rank[0])
        for block in blocks.values():
            shortcut('block', block)
            score('unique_block_tid', len({r.timestamp for r in block}) == 1)
        multiple += len(blocks) > 1
        cross += sizes[0] > 1
        if len(unique) > 1:
            shared += len(unique)
            sharing_ids += 1

        for legs in events.values():
            a = legs[0]
            shortcut('event', legs)
            takers = [leg for leg in legs if leg.crossed]
            taker = takers[0] if len(takers) == 1 else None
            pair_roles = len(legs) == 2 and taker is not None
            score('opposite', legs[1].side != a.side if pair_roles else None)
            if len(legs) == 1:
                single += 1
                score('pair', None)
                example('single', a)
                if a.crossed:
                    unpaired[names[a.side]] += 1
                else:
                    inferred[names[FLIP[a.side]]] += 1
                score('direction', None)
                missing_direction['unpaired'] += 1
                continue
            b = legs[1]
            bad = pair_errors(a, b) if len(legs) == 2 else ['leg_count']
            score('pair', not bad)
            for reason in bad:
                violations[reason] += 1
                example(reason, a)
            if bad:
                invalid += 1
                if taker:
                    failed_actions[taker.direction or '(missing)'] += 1
                if (set(bad) <= {'price', 'size', 'block_time'} and Decimal(a.price) == Decimal(b.price)
                        and Decimal(a.size) == Decimal(b.size) and ms(a.block_time) == ms(b.block_time)):
                    formatting['groups'] += 1
                    for reason in bad:
                        formatting[reason] += 1
                score('direction', None)
                missing_direction['invalid'] += 1
                continue
            add('verified', a)
            if a.order_id != b.order_id:
                add('strict', a)
            else:
                liquidation_count += 1
                dropped_examples.append(dict(bn=a.bn, trade_id=a.trade_id, size=a.size, coin=a.coin))
                liquidation_size[a.coin] += Decimal(a.size)
                if makers is not None:
                    makers.append(b if a.crossed else a)
            taker = a if a.crossed else b
            aggressors[names[taker.side]] += 1
            decoded = SIDE.get(taker.direction)
            if taker.direction in ('Short > Long', 'Long > Short'):
                flips[taker.direction] += 1
            if not decoded:
                other[taker.direction or '(missing)'] += 1
                missing_direction['nonordinary'] += 1
            elif decoded != taker.side:
                example('direction', a)
            score('direction', decoded == taker.side if decoded else None)

    n = keys['event']['trades']
    for name in ('arrival', 'accounts', 'replay'):
        checks[name]['UNVERIFIABLE'] = n
    checks['transaction']['UNVERIFIABLE'] = len(rows)
    checks['complete']['UNVERIFIABLE'] = 1
    delta = {}
    for name, out in keys.items():
        for coin in keys['event']['base']:
            out['base'].setdefault(coin, Decimal(0))
            require(sum(b[name]['base'].get(coin, 0) for b in buckets) == out['base'][coin], 'hourly base volume')
        require(sum(b[name]['trades'] for b in buckets) == out['trades'], 'hourly trade count')
        if name != 'bare':
            bare = keys['bare']
            delta[name + '_minus_bare'] = dict(trades=out['trades'] - bare['trades'],
                base={c: v - bare['base'].get(c, 0) for c, v in out['base'].items()})
    verified, strict = keys['verified'], keys['strict']
    dropped = verified['trades'] - strict['trades']
    lost = {c: v - strict['base'][c] for c, v in verified['base'].items()}
    for coin in lost:
        liquidation_size.setdefault(coin, Decimal(0))
    require(dropped == liquidation_count and lost == liquidation_size, 'strict-rule count or volume')
    dropped_examples.sort(key=lambda e: (e['bn'], e['trade_id']))
    require(checks['pair']['PASS'] == keys['verified']['trades'], 'matched pairs')
    require(checks['pair']['UNVERIFIABLE'] == single, 'singletons')
    for name, check in checks.items():
        if name == 'inverted':
            continue  # populated from the independent second pass
        expected = {'trade IDs': keys['bare']['trades'], 'block keys': keys['block']['trades'],
                    'events': n, 'rows': len(rows), 'window': 1}[check['unit']]
        require(sum(check[k] for k in ('PASS', 'FAIL', 'UNVERIFIABLE')) == expected, 'check denominator')
    require(sum(aggressors.values()) == verified['trades'], 'matched aggressors')
    require(sum(unpaired.values()) + sum(inferred.values()) == single, 'singleton sides')
    require(invalid == checks['pair']['FAIL'] and verified['trades']+single+invalid == n, 'event populations')
    for stat in ambiguous.values():
        for coin in lost:
            stat['base'].setdefault(coin, Decimal(0))
    return dict(rows=len(rows), checks=checks, keys=keys, delta=delta, buckets=buckets,
                ambiguous=ambiguous, id_spans=spans, representation_only=formatting,
                projected_duplicate_extra_copies=checks['no_repeat']['FAIL'],
                unpaired_takers=unpaired, inferred_from_makers=inferred, invalid_groups=invalid,
                distinct_legs_sharing_tid=shared, tids_with_distinct_legs=sharing_ids,
                cross_market_tids=cross, tids_multiple_blocks_or_coins=multiple,
                violations=violations, examples=examples, single_legs=single,
                failed_pair_taker_actions=failed_actions, position_flips=flips,
                liquidation_same_order_id=dict(trades=liquidation_count, base=liquidation_size),
                strict_distinct_oid_rule=dict(dropped_trades=dropped, dropped_base=lost,
                                              dropped_share_of_matched_volume=dropped_shares(lost, verified['base']),
                                              examples=dropped_examples[:3]),
                other_directions=other, direction_unknown=missing_direction, aggressors=aggressors,
                distinct_zero_hash_legs=zero, distinct_twap_legs=twap)


NATIVE_FLAGS = ('found', 'same_tid', 'same_oid', 'same_px', 'same_sz', 'liquidation_present')
METHODS = ('backstop', 'market')
OUTCOMES = ('confirmed', 'mismatch', 'not_found', 'incomplete_response', 'request_failed')
CAP = 10


class NativeFill(msgspec.Struct):
    class Liquidation(msgspec.Struct):
        method: str | None = None

    coin: str
    time: int
    tid: int
    oid: int
    px: str
    sz: str
    crossed: bool
    liquidation: Liquidation | None = None


class PageSlice(msgspec.Struct):
    success: bool
    data: list[msgspec.Raw]
    meta: Meta


class Recipient(msgspec.Struct):
    user_address: str


def native_check(maker, usage):
    """Never cache the refresh. A matching candidate is provisional until EOF."""
    if maker.crossed or not maker.is_liquidation or maker.coin not in ('BTC', 'ETH'):
        raise ValueError('Expected a liquidation maker in the study markets.')
    checks: dict = dict.fromkeys(NATIVE_FLAGS, False)
    method = None

    def finish(outcome):
        return dict(**checks, liquidation_method=method, outcome=outcome)

    key = os.environ.get('OXARCHIVE_API_KEY')
    if not key:
        return finish('request_failed')
    stamp = maker.timestamp
    budget = usage['budget']
    params = dict(start=stamp, end=stamp, limit=LIMIT)
    seen = set()
    account = None
    try:
        while True:
            if not budget.reserve():
                return finish('incomplete_response')
            time.sleep(.08)
            with requests.get(oxa.API + route(maker.coin), headers={'X-API-Key': key},
                              params=params.copy(), stream=True, allow_redirects=False, timeout=45) as response:
                if response.status_code != 200:
                    return finish('request_failed')
                page = msgspec.json.decode(response.raw.read(decode_content=True), type=PageSlice)
                rows = [projected_leg(msgspec.json.decode(raw, type=Wire), maker.coin) for raw in page.data]
                validate(dict(success=page.success, meta=msgspec.to_builtins(page.meta), data=rows),
                         maker.coin, stamp, stamp+1)
                cursor = page.meta.next_cursor
                if cursor in seen:
                    return finish('incomplete_response')
                budget.settle(len(rows))
                for i, row in enumerate(rows):
                    if row['trade_id'] != maker.trade_id or row['crossed']:
                        continue
                    if account is not None:
                        return finish('incomplete_response')
                    if Leg(**row) != maker:
                        return finish('mismatch')
                    account = msgspec.json.decode(page.data[i], type=Recipient).user_address
                    if not re.fullmatch(r'0x[0-9a-fA-F]{40}', account):
                        return finish('incomplete_response')
                del page
            if cursor is None:
                break
            seen.add(cursor)
            params['cursor'] = cursor
        if account is None:
            return finish('not_found')
        usage['reads'] += 1
        with requests.post('https://api.hyperliquid.xyz/info',
                           json=dict(type='userFillsByTime', user=account, startTime=stamp-1,
                                     endTime=stamp+1, aggregateByTime=False),
                           stream=True, allow_redirects=False, timeout=45) as native:
            account = None
            if native.status_code != 200:
                return finish('request_failed')
            fills = msgspec.json.decode(native.raw.read(decode_content=True), type=list[NativeFill])
        candidates = [f for f in fills if f.coin == maker.coin and f.time == stamp and not f.crossed]
        checks['found'] = bool(candidates)
        matches = [f for f in candidates if f.tid == maker.trade_id]
        if not matches:
            return finish('incomplete_response' if len(fills) >= 2000 else 'not_found')
        if len(matches) != 1:
            return finish('incomplete_response')
        fill = matches[0]
        if not all(re.fullmatch(r'\d+(?:\.\d+)?', v) and Decimal(v) > 0 for v in (fill.px, fill.sz)):
            return finish('incomplete_response')
        checks.update(same_tid=True, same_oid=fill.oid == maker.order_id,
                      same_px=Decimal(fill.px) == Decimal(maker.price),
                      same_sz=Decimal(fill.sz) == Decimal(maker.size),
                      liquidation_present=fill.liquidation is not None)
        if fill.liquidation and fill.liquidation.method in METHODS:
            method = fill.liquidation.method
        if not all(checks.values()):
            return finish('mismatch')
        return finish('confirmed' if method else 'incomplete_response')
    except (requests.RequestException, StreamError, OSError):
        return finish('request_failed')
    except (msgspec.DecodeError, ValueError, ArithmeticError, RuntimeError, TypeError, KeyError):
        return finish('incomplete_response')
    finally:
        del account


def crosscheck(makers, budget) -> dict:
    meter = PageBudget(budget)
    usage = dict(budget=meter, reads=0)
    selected = sorted(makers, key=lambda r: (r.bn, r.trade_id))[:CAP]
    results = [native_check(maker, usage) for maker in selected]
    counts = dict.fromkeys(OUTCOMES, 0)
    methods, mismatches = Counter(), Counter()
    for item in results:
        outcome, method = item['outcome'], item['liquidation_method']
        require(outcome in OUTCOMES, 'native outcome')
        counts[outcome] += 1
        if outcome == 'confirmed':
            require(all(item[k] for k in NATIVE_FLAGS) and method in METHODS, 'native confirmation')
            methods[method] += 1
        elif outcome == 'mismatch' and method in METHODS:
            mismatches[method] += 1
    require(sum(counts.values()) == min(CAP, len(makers)), 'attempted native checks')
    unavailable = sum(counts[k] for k in ('not_found', 'incomplete_response', 'request_failed'))
    return dict(eligible=len(makers), cap=CAP, attempted=len(results), not_attempted=len(makers)-len(results),
                order='Ascending block number, then trade ID.', outcomes=counts,
                confirmed=counts['confirmed'], disagreements=counts['mismatch'], unverifiable=unavailable,
                fields={k: sum(r[k] for r in results) for k in NATIVE_FLAGS},
                methods=dict(methods), mismatch_methods=dict(mismatches), pairs=results,
                reads=usage['reads'], archive_reads=meter.attempts, archive_fetched=meter.pages,
                archive_credits=None if meter.unknown else meter.known,
                archive_known_credits=meter.known, archive_unknown_charges=meter.unknown)


def liquidation_note(native):
    total = native['eligible']
    if not total:
        return 'No matched pair shared an order ID.'
    confirmed = native['methods'].get('backstop', 0)
    if confirmed != total:
        return (f'Hyperliquid confirmed the maker fill as a backstop liquidation for '
                f'{confirmed} of {total} excluded pairs.')
    if total == 1:
        return ('Both rows of the excluded pair carry one order ID. '
                'Hyperliquid reports the maker fill as a backstop liquidation.')
    return ('Both rows of each excluded pair carry one order ID. '
            'Hyperliquid reports these maker fills as backstop liquidations.')


def agrees(result):
    for report in [*result['markets'].values(), result['combined']]:
        for scope in [report['keys'], *report['buckets']]:
            a, b = scope['bare'], scope['verified']
            if a['trades'] != b['trades'] or any(Decimal(a['base'].get(c, 0)) != Decimal(b['base'].get(c, 0))
                                                 for c in result['markets']):
                return False
    return True


def charts(result, folder):
    from textwrap import fill
    plt = oxa.style()
    from matplotlib.patches import Rectangle
    from matplotlib.ticker import MaxNLocator

    plt.rcParams.update({'savefig.bbox': None, 'font.size': 19, 'xtick.labelsize': 19,
                         'ytick.labelsize': 19, 'xtick.color': '#343434', 'ytick.color': '#343434'})
    panels = []
    agree = agrees(result)
    for coin, report in result['markets'].items():
        slots = report['buckets']
        bare, verified, strict = ([Decimal(b[k]['base'].get(coin, 0)) for b in slots]
                                  for k in ('bare', 'verified', 'strict'))
        if not agree:
            bare = [Decimal(b['bare']['base'].get(coin, 0)) for b in result['combined']['buckets']]
        loss = [v - s for v, s in zip(verified, strict)]
        labels = []
        for i, dropped in enumerate(loss):
            if dropped:
                count = slots[i]['verified']['trades'] - slots[i]['strict']['trades']
                trades = '1 excluded pair' if count == 1 else f'{count:,} excluded pairs'
                labels.append((i, f'{trades}\n{dropped:,.2f} {coin}'))
        panels.append((coin, bare, verified, strict, loss, labels))

    note = fill(liquidation_note(result['native_crosscheck']), width=37)
    panel_height = 4.85
    header = 3.92
    height = header + sum(panel_height + .84 * len(panel[-1]) for panel in panels)
    height += .39 * len(note.splitlines()) + .22
    fig = plt.figure(figsize=(6, height), dpi=160)

    def text(y, value, x=.035, **kwargs):
        fig.text(x, 1-y/height, value, va='top', ha='left', **kwargs)

    day = date.fromisoformat(result['window']['day'])
    text(.14, f'Hourly volume, Hyperliquid BTC and ETH\n{day:%B} {day.day}, {day.year} (UTC)',
         x=.024, fontsize=18, weight='bold', linespacing=1.24)
    green = 'Counted with different order IDs required'
    orange = 'Excluded by that rule'
    cap_color = '#F68A16'
    hatch = dict(hatch='///', edgecolor='#682800')
    for y, color, label in [(1.04, oxa.GREEN, green), (1.84, cap_color, orange)]:
        fig.add_artist(Rectangle((.035, 1-(y+.255)/height), .042, .25/height,
                                 transform=fig.transFigure, facecolor=color, linewidth=0,
                                 **(hatch if color == cap_color else {})))
        text(y, fill(label, width=31), x=.101)
    explanation = 'Full bar: matched-pair volume.'
    if agree:
        explanation += '\nTrade ID alone gives the same\nvolume every hour.'
    else:
        fig.add_artist(Rectangle((.035, 1-2.93/height), .042, .04/height,
                                 transform=fig.transFigure, color='black', linewidth=0))
        text(2.78, 'Trade ID alone', x=.101)
    text(2.36, explanation, linespacing=1.23)

    top = header
    for coin, bare, verified, strict, loss, labels in panels:
        text(top, coin, x=.215, fontsize=21, weight='bold')
        plot_top = top + .50 + .84 * len(labels)
        ax = fig.add_axes([.215, 1-(plot_top+3.19)/height, .755, 3.19/height])
        ax.set_axisbelow(True)
        x = range(len(verified))
        baseline = [float(v) for v in strict]
        ax.bar(x, baseline, width=.80, color=oxa.GREEN)
        ax.bar(x, [float(v) for v in loss], bottom=baseline, width=.80, color=cap_color, linewidth=0, **hatch)
        if not agree:
            ax.scatter(x, [float(v) for v in bare], marker='_', s=72, color='black', zorder=4, clip_on=False)
        ax.set_ylabel(f'Volume ({coin})', fontsize=19, labelpad=6)
        ax.set_xlabel('Hour (UTC)', fontsize=19, labelpad=7)
        ax.set_xlim(-.65, len(verified)-.35)
        ax.set_ylim(0, float(max(bare + verified) or 1) * 1.09)
        ax.set_xticks(list(x)[::3], [f'{i:02d}' for i in list(x)[::3]])
        ax.yaxis.set_major_locator(MaxNLocator(nbins=4))
        ax.set_yticks([v for v in ax.get_yticks() if 0 <= v <= ax.get_ylim()[1]])
        ax.yaxis.set_major_formatter(lambda v, _: f'{v/1000:g}k' if v >= 1000 else f'{v:g}')
        ax.tick_params(length=0, pad=6)
        for j, (i, label) in enumerate(labels):
            left = i >= len(verified) / 2
            anchor = .14 if left else .94
            ax.annotate(label, xy=(i, float(verified[i])), xycoords='data',
                        xytext=(anchor, 1-(top+.50+.84*j)/height), textcoords=fig.transFigure,
                        ha='left' if left else 'right', va='top', fontsize=19, color='#833700',
                        arrowprops=dict(arrowstyle='-|>', linewidth=1.7, color='#833700',
                                        shrinkA=6, shrinkB=0, mutation_scale=13,
                                        connectionstyle='arc3,rad=-.20' if left else 'arc3,rad=.20'))
        top += panel_height + .84 * len(labels)

    text(top, note, color='#373737', linespacing=1.24)
    fig.savefig(folder / 'volume.png')
    plt.close(fig)


def receipt(client, native):
    history = client.session.budget
    require(history.pages == client.fetched and history.known == client.fresh_credits,
            'history page accounting')
    unknown = history.unknown + native['archive_unknown_charges']
    known = history.known + native['archive_known_credits']
    require(known + unknown * MAX_PAGE_COST <= BUDGET, 'fresh archive budget')
    return dict(pages=client.requests + native['archive_fetched'],
                fetched=history.pages + native['archive_fetched'], hits=client.cache_hits,
                requests=history.attempts + native['archive_reads'], history_requests=history.attempts,
                history_pages=client.requests, history_credits=client.credits,
                native_reads=native['reads'], unknown_charges=unknown, known_fresh_credits=known,
                estimated_credits=None if unknown else client.credits + native['archive_known_credits'],
                fresh_credits=None if unknown else known)


def study(day=None):
    now = datetime.now(timezone.utc)
    day = date.fromisoformat(day) if day else now.date() - timedelta(days=1)
    start = ms(f'{day}T00:00:00Z')
    end = start + oxa.DAY_MS
    if day >= now.date():
        raise ValueError('Choose a completed UTC day.')
    client = Client(day)
    try:
        selection, markets = fetch(client, start, end)
    finally:
        client.session.session.close()
    makers = []
    result: dict = dict(window=dict(rule='Most recent whole UTC day before today, 00:00 to next 00:00 exclusive. Supply a date to replay that day.',
                              day=str(day), start=oxa.iso(start), end_exclusive=oxa.iso(end),
                              start_ms=start, end_ms=end, wire_end_ms=end-1, bucket_ms=BUCKET),
                  selection=selection, markets={c: analyze(rows, start, end, makers) for c, rows in markets.items()},
                  combined=analyze([leg for rows in markets.values() for leg in rows], start, end))
    for key in ('liquidation_same_order_id', 'strict_distinct_oid_rule'):
        result[key] = result['combined'][key]
    native = crosscheck(makers, client.session.budget.remaining)
    require(native['eligible'] == result['liquidation_same_order_id']['trades'], 'eligible native checks')
    usage = receipt(client, native)
    mode = 'cold' if not client.cache_hits else 'warm' if not client.fetched else 'mixed'
    folder = Path('data')
    summary = folder / 'summary.json'
    credits = {}
    if summary.exists():
        previous = json.loads(summary.read_text())
        prior = previous.pop('credits')
        previous.pop('native_crosscheck', None)
        # The prior catalog-based study has a different population of requests.
        # Do not present its cold receipt as a measurement of this version.
        if previous['window'] == result['window'] and previous['selection'] == selection:
            if mode == 'warm' and previous != result:
                raise RuntimeError('Cached aggregates differ from the previous run.')
            if previous == result and mode != 'cold':
                credits = prior
    credits.update({mode: usage, 'last_run': mode, 'page_limit': LIMIT, 'budget': BUDGET})
    result['credits'] = credits
    result['native_crosscheck'] = native
    charts(result, folder)
    summary.write_text(json.dumps(result, indent=2) + '\n')
    print(f"{mode}: {usage['hits']:,} cache hits, {usage['requests']:,} archive attempts, "
          f"{usage['known_fresh_credits']:,} estimated known credits, {usage['unknown_charges']:,} unpriced attempts")
    return result


if __name__ == '__main__':
    load_dotenv('.env')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--day', help='UTC date YYYY-MM-DD (default: yesterday)')
    study(parser.parse_args().day)
