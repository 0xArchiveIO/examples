"""Read only the fields needed for pairing fills and reconciling candles."""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import oxa

TRADE_LIMIT = 10_000
CANDLE_LIMIT = 10_000
MINUTE = 60_000
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
OHLC = ('open', 'high', 'low', 'close')
CANDLE_FIELDS = frozenset((*OHLC, 'volume', 'trade_count', 'timestamp'))
LEG_FIELDS = frozenset(('symbol', 'coin', 'timestamp', 'block_time', 'bn', 'event_index',
                        'trade_id', 'order_id', 'side', 'crossed', 'price', 'size',
                        'direction', 'is_liquidation'))
META_FIELDS = frozenset(('count', 'symbol', 'venue', 'has_more', 'next_cursor', 'request_id'))
# Fills with these directions, or a 'Liquidated ...' direction (a backstop liquidation), did not
# trade against the order book: https://docs.0xarchive.io/rest-api/candles#how-candles-are-built
# Ordinary liquidations fill resting orders and are kept.
NON_BOOK = {'Auto-Deleveraging', 'Net Child Vaults', 'Settlement'}


def ms(value):
    if not isinstance(value, str) or not re.fullmatch(
        r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,3})?Z', value
    ):
        raise ValueError('Expected a millisecond-resolution UTC timestamp.')
    moment = datetime.fromisoformat(value.removesuffix('Z') + '+00:00')
    return (moment - EPOCH) // timedelta(milliseconds=1)


def number(value):
    if type(value) not in (str, int) or not re.fullmatch(r'\d+(?:\.\d+)?', str(value)):
        raise ValueError('Expected an unsigned exact decimal.')
    return Decimal(value)


def integer(value):
    return type(value) is int and 0 <= value < 2**64


def parse_leg(row, symbol, start, end):
    if not isinstance(row, dict) or row.keys() - LEG_FIELDS:
        raise ValueError('Unexpected projected trade field.')
    stamp = ms(row['timestamp'])
    block_time = ms(row['block_time'])
    if (row['symbol'] != symbol or row['coin'] != symbol or not start <= stamp < end
            or any(not integer(row[k]) for k in ('trade_id', 'order_id', 'bn', 'event_index'))
            or row['side'] not in ('B', 'A') or type(row['crossed']) is not bool
            or type(row.get('is_liquidation', False)) is not bool):
        raise ValueError('Unexpected trade market, time, identifier, side or role.')
    px, qty = number(row['price']), number(row['size'])
    # Without a direction, an off-book fill cannot be told from an ordinary trade.
    direction = row['direction']
    if qty <= 0 or px <= 0 or type(direction) is not str or not direction:
        raise ValueError('Unexpected price, size or direction.')
    non_book = direction in NON_BOOK or direction.startswith(('Liquidated Cross ', 'Liquidated Isolated '))
    return Leg(row['trade_id'], stamp, block_time, row['bn'], row['event_index'], row['order_id'],
               row['side'], row['crossed'], px, qty, direction, non_book, row.get('is_liquidation', False))


def parse_candle(row, start, end):
    if not isinstance(row, dict) or row.keys() != CANDLE_FIELDS:
        raise ValueError('Unexpected projected candle fields.')
    stamp = ms(row['timestamp'])
    count = row['trade_count']
    op, hi, lo, cl, volume = (number(row[k]) for k in (*OHLC, 'volume'))
    if (not start <= stamp < end or stamp % MINUTE or not integer(count) or count <= 0
            or not 0 < lo <= min(op, cl) <= max(op, cl) <= hi or volume <= 0):
        raise ValueError('Unexpected candle time, count or economics.')
    return stamp, (op, hi, lo, cl, volume, count)


class Client(oxa.Client):
    def __init__(self, cache_dir, max_credits=5_000):
        super().__init__(cache_dir)
        self.max_credits = max_credits
        self.reserved = 0
        self.last_reservation = 0

    def before_request(self, path, params, kind):
        # Reserve the full page before every attempt, retries included.
        super().before_request(path, params, kind)
        cost = max(1, (params['limit'] - 1) // oxa.ROWS_PER_CREDIT[kind] + 1)
        if self.reserved + cost > self.max_credits:
            raise SystemExit(f'Stopped: the next page could pass --max-credits {self.max_credits}. '
                             'Nothing was written to the catalog; downloaded pages stay in data/cache.')
        self.reserved += cost
        self.last_reservation = cost

    def after_success(self, response, cost):
        self.reserved -= self.last_reservation - cost

    def get(self, path, params=None, kind='rows'):
        self.page_params = params
        return super().get(path, params, kind)

    @staticmethod
    def decode(response, path):
        row_fields = LEG_FIELDS if '/trades/' in path else CANDLE_FIELDS

        def project(item):
            if 'data' in item:
                keep = {'success', 'data', 'meta'}
            elif 'has_more' in item:
                keep = META_FIELDS
            else:
                keep = row_fields
            result = {k: v for k, v in item.items() if k in keep}
            if row_fields is CANDLE_FIELDS:
                # Preserve the original JSON decimal literal, not a float round-trip.
                for k in (*OHLC, 'volume'):
                    if isinstance(result.get(k), Decimal):
                        result[k] = format(result[k], 'f')
            return result

        # Project at decode time; wallet addresses never leave this response decoder.
        return response.json(parse_float=Decimal, object_hook=project)

    def _check(self, body, path):
        super()._check(body, path)
        symbol = path.rsplit('/', 1)[-1]
        rows, meta = body.get('data'), body.get('meta')
        params = self.page_params
        if (body.get('success') is not True or body.keys() != {'success', 'data', 'meta'}
                or not isinstance(rows, list) or not isinstance(meta, dict) or meta.keys() - META_FIELDS
                or meta.get('symbol') != symbol or meta.get('venue') != 'hyperliquid'
                or not integer(meta.get('count')) or meta['count'] != len(rows) or len(rows) > params['limit']
                or type(meta.get('has_more')) is not bool):
            raise RuntimeError('Invalid archive market, page shape or row count.')
        cursor = meta.get('next_cursor')
        if (meta['has_more'] and (not isinstance(cursor, str) or not cursor.strip() or not rows)
                or (not meta['has_more'] and cursor is not None)):
            raise RuntimeError('Contradictory archive page cursor.')
        # Row validation runs for both fresh and cached data, before persistence.
        try:
            for row in rows:
                if '/trades/' in path:
                    parse_leg(row, symbol, params['start'], params['end'] + 1)
                else:
                    parse_candle(row, params['start'], params['end'] + 1)
        except (ValueError, KeyError, TypeError):
            raise RuntimeError('Invalid projected row; refusing the entire window.') from None

    def usage_receipt(self):
        """Page counts, and credits estimated from the published rates."""
        return dict(pages=self.requests, cold_cost_credits=self.credits, fresh_pages=self.fetched,
                    cached_pages=self.cache_hits, estimated_fresh_credits=self.fresh_credits)


@dataclass(frozen=True, slots=True)
class Leg:
    tid: int
    ms: int
    block_time: int
    block: int
    index: int
    order: int
    side: str
    crossed: bool
    price: Decimal
    size: Decimal
    direction: str
    non_book: bool
    liquidation: bool


@dataclass(frozen=True, slots=True)
class Trade:
    tid: int
    ms: int
    price: Decimal
    size: Decimal
    side: str
    block: int
    event_index: int


class PairingError(RuntimeError):
    def __init__(self, counts):
        self.counts = counts
        super().__init__(f'Trade pairing refused: {counts}')


def pair(legs):
    groups = defaultdict(list)
    for leg in legs:
        groups[leg.tid].append(leg)
    c = dict(fills=sum(map(len, groups.values())), ids=len(groups), pairs=0,
             unpaired_ids=0, contradictory_ids=0, duplicate_ids=0, duplicate_fills=0,
             taker_buy=0, taker_sell=0, non_book_pairs=0, equal_order_liquidation_pairs=0)
    trades = []
    contradictions = Counter()
    for tid, group in groups.items():
        extra = len(group) - len(set(group))
        if extra:
            c['duplicate_ids'] += 1
            c['duplicate_fills'] += extra
            # Never collapse extra rows into an admitted pair.
            continue
        if len(group) == 1:
            c['unpaired_ids'] += 1
            continue
        if len(group) != 2:
            c['contradictory_ids'] += 1
            contradictions['leg_count'] += 1
            continue
        a, b = group
        errors = [key for key in ('ms', 'block_time', 'block', 'price', 'size')
                  if getattr(a, key) != getattr(b, key)]
        if a.side == b.side:
            errors.append('same_side')
        if a.crossed == b.crossed:
            errors.append('same_role')
        if a.order == b.order and not (a.liquidation and b.liquidation):
            errors.append('same_order_id_without_explicit_liquidation')
        if errors:
            c['contradictory_ids'] += 1
            contradictions.update(errors)
            continue
        taker = a if a.crossed else b
        c['pairs'] += 1
        c['equal_order_liquidation_pairs'] += a.order == b.order
        if a.non_book or b.non_book:
            # Auto-deleveraging, settlement and similar: no resting order was filled.
            c['non_book_pairs'] += 1
            continue
        c['taker_buy' if taker.side == 'B' else 'taker_sell'] += 1
        trades.append(Trade(tid, taker.ms, taker.price, taker.size, taker.side, taker.block,
                            min(a.index, b.index)))
    c['contradiction_reasons'] = dict(contradictions)
    if not trades or c['unpaired_ids'] or c['contradictory_ids'] or c['duplicate_ids']:
        raise PairingError(c)
    tape = sorted(trades, key=lambda trade: (trade.ms, trade.block, trade.event_index, trade.tid))
    c['trades_tied_on_time_block_and_index'] = len(tape) - len({(t.ms, t.block, t.event_index) for t in tape})
    # The order the API returned, kept only to count how many bar opens and closes it changes.
    api_order = sorted(trades, key=lambda trade: trade.ms)
    return tape, c, api_order


def fetch_trades(client, symbol, start, end):
    rows = client.pages(f'/v1/hyperliquid/trades/{symbol}',
                        dict(start=start, end=end-1, limit=TRADE_LIMIT))
    return pair(parse_leg(row, symbol, start, end) for row in rows)


def fetch_candles(client, symbol, start, end):
    rows = client.pages(f'/v1/hyperliquid/candles/{symbol}',
                        dict(start=start, end=end-1, interval='1m', limit=CANDLE_LIMIT), kind='candles')
    result = {}
    for row in rows:
        stamp, candle = parse_candle(row, start, end)
        if stamp in result:
            raise RuntimeError('Duplicate archive candle timestamp.')
        result[stamp] = candle
    if not result:
        raise RuntimeError('Archive returned no reference candles.')
    return result
