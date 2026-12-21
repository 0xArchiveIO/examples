import json
import re
from decimal import Decimal

import pytest

import trade_identity as ti


START = 1_700_000_000_000
END = START + ti.MINUTE * 120
TAKER = dict(coin="BTC", side="B", price="10.00", size="1.2", timestamp=START,
             block_time="2023-11-14T22:13:20Z", bn=7, event_index=1, trade_id=99,
             order_id=20, crossed=True, direction="Open Long", zero_hash=False, has_twap=False, is_liquidation=False)
MAKER = dict(TAKER, order_id=21, event_index=2, side="A", crossed=False, direction="Open Short")


def audit(*rows):
    return ti.analyze([ti.Leg(**r) for r in rows], START, END)


def test_bare_collision_across_blocks():
    later = [dict(r, timestamp=START + 60 * ti.MINUTE, bn=8) for r in (TAKER, MAKER)]
    a = audit(*later, TAKER, MAKER)
    assert a['checks']['unique_tid']['FAIL'] == 1
    assert a['checks']['unique_block_tid']['FAIL'] == 0
    assert a['keys']['bare']['trades'] == 1
    for key in ('block', 'event', 'verified'):
        assert a['keys'][key]['trades'] == 2
        assert Decimal(a['keys'][key]['base']['BTC']) == Decimal('2.4')
    assert Decimal(a['delta']['verified_minus_bare']['base']['BTC']) == Decimal('1.2')
    assert a['buckets'][1]['bare']['trades'] == 0


def test_shared_tid_across_markets_is_not_one_trade():
    a = audit(TAKER, MAKER, dict(TAKER, coin='ETH'), dict(MAKER, coin='ETH'))
    assert a['cross_market_tids'] == 1
    assert a['keys']['event']['trades'] == 2
    assert a['tids_multiple_blocks_or_coins'] == 1
    assert a['checks']['unique_tid']['FAIL'] == 1


def test_same_block_different_times():
    a = audit(TAKER, MAKER, dict(TAKER, timestamp=START+1), dict(MAKER, timestamp=START+1))
    assert a['checks']['unique_block_tid']['FAIL'] == 1
    assert a['keys']['event']['trades'] == 2
    assert a['keys']['block']['trades'] == 1


@pytest.mark.parametrize('action,side', [('Open Long', 'B'), ('Close Short', 'B'),
                                         ('Open Short', 'A'), ('Close Long', 'A'),
                                         ('Short > Long', 'B'), ('Long > Short', 'A')])
def test_inverting_both_sides_survives_dedupe_not_direction(action, side):
    other = 'A' if side == 'B' else 'B'
    a = audit(dict(TAKER, side=side, direction=action), dict(MAKER, side=other))
    b = audit(dict(TAKER, side=other, direction=action), dict(MAKER, side=side))
    assert a['keys'] == b['keys']
    assert a['checks']['direction']['PASS'] == b['checks']['direction']['FAIL'] == 1
    assert a['checks']['inverted']['FAIL'] == 1
    assert b['checks']['opposite']['PASS'] == 1


def test_single_maker_counts_once_but_cannot_verify_taker():
    a = audit(MAKER)
    assert a['single_legs'] == a['inferred_from_makers']['buy'] == 1
    assert a['aggressors']['buy'] == 0
    assert a['keys']['event']['trades'] == 1
    assert a['keys']['verified']['trades'] == 0
    assert a['checks']['pair']['UNVERIFIABLE'] == a['checks']['direction']['UNVERIFIABLE'] == 1


def test_distinct_legs_not_repeats_and_duplicate_ignored():
    a = audit(TAKER, MAKER, dict(TAKER))
    assert a['checks']['no_repeat']['FAIL'] == 1
    assert a['checks']['no_repeat']['PASS'] == a['distinct_legs_sharing_tid'] == 2
    assert a['keys']['verified']['trades'] == 1
    assert audit(TAKER, MAKER)['checks']['no_repeat']['FAIL'] == 0


def test_nonordinary_direction_not_a_disagreement():
    a = audit(dict(TAKER, direction='Net Child Vaults'), MAKER)
    assert a['checks']['direction']['UNVERIFIABLE'] == 1
    assert a['checks']['direction']['FAIL'] == 0
    assert a['other_directions'] == {'Net Child Vaults': 1}


@pytest.mark.parametrize('field,value,reason', [('price', '10.0', 'price'), ('size', '1.20', 'size'),
    ('bn', 8, 'bn'), ('block_time', '2023-11-14T22:13:21Z', 'block_time'),
    ('order_id', 20, 'order_id'), ('side', 'B', 'side'), ('crossed', True, 'roles')])
def test_bad_pairs_excluded_from_verified(field, value, reason):
    a = audit(TAKER, dict(MAKER, **{field: value}))
    assert a['violations'][reason] == 1
    assert a['checks']['pair']['FAIL'] == 1
    assert a['keys']['verified']['trades'] == 0
    assert a['examples'][reason] == [{'bn': 7, 'trade_id': 99}]
    if reason != 'roles':
        assert a['failed_pair_taker_actions'] == {'Open Long': 1}


def test_extra_leg_is_not_a_duplicate():
    a = audit(TAKER, MAKER, dict(MAKER, event_index=5))
    assert a['violations']['leg_count'] == 1
    assert a['checks']['no_repeat']['FAIL'] == 0


def wire(**change):
    row = dict(TAKER, symbol='BTC', timestamp='2023-11-14T22:13:20.000Z',
               tx_hash='0x'+'0'*64, twap_id=0, ignored='discard me')
    row.update(change)
    return json.dumps(dict(success=True, data=[row], meta=dict(count=1, venue='hyperliquid',
                      symbol='BTC', has_more=False))).encode()


def test_same_order_liquidation_passes_but_strict_drops_once():
    t = dict(TAKER, is_liquidation=True, direction='Liquidated Cross Long')
    m = dict(MAKER, is_liquidation=True, order_id=t['order_id'])
    a = audit(t, m, m)
    assert a['checks']['pair']['PASS'] == a['keys']['verified']['trades'] == 1
    assert a['keys']['strict']['trades'] == 0
    assert a['liquidation_same_order_id'] == {'trades': 1, 'base': {'BTC': '1.2'}}
    assert a['strict_distinct_oid_rule'] == {
        'dropped_trades': 1, 'dropped_base': {'BTC': '1.2'}, 'dropped_share_of_matched_volume': {'BTC': '1.000'},
        'examples': [dict(bn=7, trade_id=99, size='1.2', coin='BTC')]}
    assert a['checks']['direction']['UNVERIFIABLE'] == 1
    assert audit(t, dict(m, is_liquidation=False))['violations']['order_id'] == 1
    assert audit(t, dict(m, price='11'))['checks']['pair']['FAIL'] == 1
    assert audit(t, dict(m, order_id=42))['keys']['strict']['trades'] == 1


def test_sparse_liquidation_flag():
    assert ti.project(wire(is_liquidation=True), 'hyperliquid')['data'][0]['is_liquidation'] is True
    with pytest.raises(ValueError):
        ti.project(wire(is_liquidation=1), 'hyperliquid')


def test_projection():
    page = ti.project(wire(), 'hyperliquid')
    assert 'discard me' not in json.dumps(page)
    assert page['data'] == [dict(TAKER, zero_hash=True, has_twap=True)]


@pytest.mark.parametrize('change', [dict(coin='ETH'), dict(trade_id='99'), dict(order_id=True),
                                     dict(price=10.0), dict(timestamp='2023-11-15T00:13:20Z')])
@pytest.mark.parametrize('cached', [False, True])
def test_reject_bad_live_and_cached_pages(change, cached):
    with pytest.raises((ValueError, RuntimeError)):
        if cached:
            page = ti.project(wire(), 'hyperliquid')
            page['data'][0].update(change)
        else:
            page = ti.project(wire(**change), 'hyperliquid')
        ti.validate(page, 'BTC', START, END)


def test_page_cut_through_a_pair_and_repeat():
    pages = [dict(data=[TAKER], meta=dict(has_more=True, next_cursor='second')),
             dict(data=[TAKER, MAKER], meta=dict(has_more=False))]

    class Pages(ti.oxa.Client):
        def __init__(self):
            pass

        def get(self, path, params=None, kind='rows'):
            return pages[1 if (params or {}).get('cursor') == 'second' else 0]

    a = audit(*Pages().pages('/v1/hyperliquid/trades/BTC'))
    assert a['checks']['pair']['PASS'] == 1
    assert a['checks']['no_repeat']['FAIL'] == 1
    assert a['keys'] == audit(TAKER, MAKER)['keys']


def test_only_two_trade_routes():
    calls = []

    class Source:
        def pages(self, path, params):
            calls.append(path)
            assert params == dict(start=START, end=END-1, limit=ti.LIMIT)
            return [dict(TAKER, coin=path.split('/')[-1])]

    selection, data = ti.fetch(Source(), START, END)
    assert selection == {'markets': ['BTC', 'ETH']} and list(data) == selection['markets']
    assert calls == ['/v1/hyperliquid/trades/BTC', '/v1/hyperliquid/trades/ETH']


def test_same_time_two_blocks_and_two_pairs_under_one_key():
    for bn in [7, 8]:
        other = [dict(r, bn=bn, event_index=int(r['event_index'])+3, size='4') for r in (TAKER, MAKER)]
        a = audit(TAKER, MAKER, *other)
        assert a == audit(*reversed(other), MAKER, TAKER)
        assert a['id_spans']['blocks'] == {'max_distinct': 1 + int(bn == 8), 'ids_over_one': int(bn == 8)}
        assert a['id_spans']['event_timestamps']['max_distinct'] == 1
        assert a['ambiguous']['event'] == {'groups': 1, 'base': {'BTC': '1.2'}}
        assert a['ambiguous']['block']['groups'] == int(bn == 7)
        assert a['keys']['verified']['trades'] == 0
        assert a['invalid_groups'] == 1 and sum(a['aggressors'].values()) == 0


def test_cross_market_id_breaks_chart_agreement(tmp_path):
    eth = [dict(r, coin='ETH') for r in (TAKER, MAKER)]
    both = audit(TAKER, MAKER, *eth)
    reports = {'BTC': audit(TAKER, MAKER), 'ETH': audit(*eth)}
    result = dict(markets=reports, combined=both, window={'day': '2023-11-14'},
                  native_crosscheck=ti.crosscheck([], 0))
    assert not ti.agrees(result)
    ti.charts(result, tmp_path)
    assert (tmp_path / 'volume.png').stat().st_size > 0
    result['combined'] = audit(TAKER, MAKER, *(dict(r, trade_id=100) for r in eth))
    assert ti.agrees(result)
    reports['ETH']['buckets'][0]['bare']['trades'] += 1
    assert not ti.agrees(result)


def test_colliding_bare_id_uses_matched_denominator():
    a = audit(TAKER, MAKER, *(dict(r, timestamp=START+1, bn=8, order_id=20, size='0.6',
                                  is_liquidation=True) for r in (TAKER, MAKER)))
    assert a['strict_distinct_oid_rule']['dropped_share_of_matched_volume']['BTC'] == '0.3333'
    assert a['keys']['bare']['base']['BTC'] == '1.2'
    assert a['inversion']['direction'] == {'PASS': 0, 'FAIL': 2, 'UNVERIFIABLE': 0}
    for change in a['inversion']['delta'].values():
        assert change['trades'] == 0 and Decimal(change['base']['BTC']) == 0
    assert a['inversion']['changed_hours']['bare'] == 0


def test_formatting_only_and_malformed_group():
    a = audit(TAKER, dict(MAKER, price='10', size='1.20', block_time='2023-11-14T22:13:20.0Z'))
    assert a['representation_only'] == dict(groups=1, price=1, size=1, block_time=1)
    assert a['invalid_groups'] == 1 and a['checks']['direction']['UNVERIFIABLE'] == 1
    assert sum(a['aggressors'].values()) == 0
    assert audit(TAKER, dict(MAKER, price='11', size='1.20'))['representation_only']['groups'] == 0
    assert audit(TAKER, TAKER, MAKER)['projected_duplicate_extra_copies'] == 1
    assert audit(TAKER)['unpaired_takers'] == {'buy': 1, 'sell': 0}


def test_representative_is_not_page_order():
    larger = dict(MAKER, size='2', event_index=0)
    a = audit(TAKER, larger)
    assert a == audit(larger, TAKER)
    assert all(a['ambiguous'][k]['base']['BTC']=='2' for k in ('bare', 'block', 'event'))


@pytest.mark.parametrize('case,expected', [
    ('stream_error', 'request_failed'), ('match', 'confirmed'), ('empty', 'not_found'), ('bad_oid', 'mismatch'), ('wrong_tid', 'not_found'),
    ('missing', 'incomplete_response'), ('invalid', 'incomplete_response'), ('timeout', 'request_failed'),
    ('malformed', 'incomplete_response'), ('duplicate', 'incomplete_response'), ('changed_hash', 'mismatch'),
    ('changed_twap', 'mismatch'), ('cursor', 'confirmed'), ('capped_budget', 'incomplete_response'),
    ('repeated_cursor', 'incomplete_response'), ('native_error', 'request_failed'), ('missing_account', 'incomplete_response')])
def test_private_check(monkeypatch, case, expected):
    from types import SimpleNamespace
    from contextlib import nullcontext

    def response(data):
        return nullcontext(SimpleNamespace(status_code=200,
            raw=SimpleNamespace(read=lambda **kw: json.dumps(data).encode())))

    monkeypatch.setenv('OXARCHIVE_API_KEY', 'unused')
    monkeypatch.setattr(ti, 're', SimpleNamespace(fullmatch=lambda pattern, value:
                        value == 'private-placeholder' or re.fullmatch(pattern, value)))

    def fresh(url, **kwargs):
        if case == 'stream_error':
            from urllib3.exceptions import ProtocolError
            raise ProtocolError('stream unavailable')
        if case == 'timeout':
            raise ti.requests.Timeout()
        params = kwargs['params']
        assert params['start'] == params['end'] == START
        page = json.loads(wire(**{**MAKER, 'timestamp': '2023-11-14T22:13:20Z',
                                  'tx_hash': '0x'+ ('0' if case == 'changed_hash' else '1')*64,
                                  'twap_id': 1 if case == 'changed_twap' else None,
                                  'is_liquidation': True, 'user_address': 'private-placeholder'}))
        if case == 'missing_account':
            page['data'][0].pop('user_address')
        if case == 'malformed':
            page['meta']['count'] = 3
        if case == 'duplicate':
            page['data'] *= 2
            page['meta']['count'] = 2
        if case == 'repeated_cursor' or (case in ('cursor', 'capped_budget') and 'cursor' not in params):
            page['meta'].update(has_more=True, next_cursor='next')
            page['data'][0]['trade_id'] = 901
        return response(page)

    def native(url, **kwargs):
        query = kwargs['json']
        assert (query['startTime'], query['endTime']) == (START - 1, START + 1)
        assert query['type'] == 'userFillsByTime' and 'headers' not in kwargs
        assert query['user'] == 'private-placeholder'
        if case == 'native_error':
            raise ti.requests.ConnectionError()
        fill = dict(coin='BTC', time=START, crossed=False, px='10', sz='1.20',
                    liquidation={} if case == 'missing' else {'method': 'nonsense' if case == 'invalid' else 'backstop'},
                    oid=22 if case == 'bad_oid' else 21, tid=100 if case == 'wrong_tid' else 99)
        return response([] if case == 'empty' else [fill])

    monkeypatch.setattr(ti.requests, 'get', fresh)
    monkeypatch.setattr(ti.requests, 'post', native)
    maker = ti.Leg(**dict(MAKER, is_liquidation=True))
    result = ti.crosscheck([maker], 10 if case == 'capped_budget' else ti.BUDGET)
    assert result['pairs'][0]['outcome'] == expected
    assert result['outcomes'][expected] == 1
    assert result['methods'] == ({'backstop': 1} if expected == 'confirmed' else {})
    assert result['mismatch_methods'] == ({'backstop': 1} if case == 'bad_oid' else {})
    assert not re.search('[0-9a-fA-F]{40}', json.dumps(result))
    assert 'private-placeholder' not in json.dumps(result)
    if case in ('timeout', 'malformed', 'stream_error'):
        assert result['archive_unknown_charges'] == 1 and result['archive_credits'] is None
        assert result['archive_fetched'] == 0
    if case in ('cursor', 'capped_budget'):
        assert result['archive_reads'] == (2 if case == 'cursor' else 1)
        assert result['archive_credits'] == result['archive_reads']
    if case in ('duplicate', 'changed_hash', 'changed_twap', 'missing_account'):
        assert result['reads'] == 0
    if expected != 'confirmed':
        assert ti.liquidation_note(result) == 'Hyperliquid confirmed the maker fill as a backstop liquidation for 0 of 1 excluded pairs.'


@pytest.mark.parametrize('methods,expected', [
    ([], 'No matched pair shared an order ID.'),
    (['backstop'], 'Both rows of the excluded pair carry one order ID. Hyperliquid reports the maker fill as a backstop liquidation.'),
    (['backstop', 'backstop'], 'Both rows of each excluded pair carry one order ID. Hyperliquid reports these maker fills as backstop liquidations.'),
    (['market', 'backstop'], 'Hyperliquid confirmed the maker fill as a backstop liquidation for 1 of 2 excluded pairs.')])
def test_notes(monkeypatch, methods, expected):
    monkeypatch.setattr(ti, 'native_check', lambda m, u: dict.fromkeys(ti.NATIVE_FLAGS, True) |
                        dict(outcome='confirmed', liquidation_method=methods[m.trade_id]))
    result = ti.crosscheck([ti.Leg(**dict(MAKER, trade_id=i)) for i in range(len(methods))], ti.BUDGET)
    assert ti.liquidation_note(result) == expected


def test_native_order_cap_and_examples(monkeypatch):
    seen = []

    def check(maker, usage):
        seen.append((maker.bn, maker.trade_id))
        return dict.fromkeys(ti.NATIVE_FLAGS, True) | {'liquidation_method': 'backstop', 'outcome': 'confirmed'}

    monkeypatch.setattr(ti, 'native_check', check)
    legs = [ti.Leg(**dict(r, bn=i % 3, trade_id=i, timestamp=START+12-i,
                          order_id=20, is_liquidation=True))
            for i in range(12, 0, -1) for r in (TAKER, MAKER)]
    makers = []
    a = ti.analyze(legs, START, END, makers)
    result = ti.crosscheck(makers, ti.BUDGET)
    assert result['eligible'] == 12 and result['attempted'] == 10 and result['not_attempted'] == 2
    assert ti.liquidation_note(result) == 'Hyperliquid confirmed the maker fill as a backstop liquidation for 10 of 12 excluded pairs.'
    assert seen == sorted((i % 3, i) for i in range(1, 13))[:10]
    assert a['strict_distinct_oid_rule']['examples'] == [
        dict(bn=0, trade_id=i, coin='BTC', size='1.2') for i in (3, 6, 9)]


def test_hourly_bins_include_last_millisecond_not_next_midnight():
    start = ti.ms('2026-12-20T00:00:00Z')
    end = start + ti.oxa.DAY_MS
    rows = [ti.Leg(**dict(r, timestamp=stamp, trade_id=i))
            for i, stamp in enumerate((start, start + 3600000, end-1)) for r in (TAKER, MAKER)]
    b = ti.analyze(rows, start, end)['buckets']
    assert len(b) == 24 and all(b[i]['verified']['trades'] == 1 for i in (0, 1, 23))
    with pytest.raises(ValueError):
        ti.analyze([ti.Leg(**dict(TAKER, timestamp=end))], start, end)


def test_history_cache_needs_no_remaining_budget_or_key(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from contextlib import nullcontext
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OXARCHIVE_API_KEY', 'unused')
    client = ti.Client('2020-01-01')
    params = dict(start=START, end=END-1, limit=ti.LIMIT)
    monkeypatch.setattr(client.session.session, 'get', lambda *a, **kw: nullcontext(
        SimpleNamespace(status_code=200, headers={}, raw=SimpleNamespace(read=lambda **kw: wire()))))
    client.session.budget = ti.PageBudget(10)
    original = client.get(ti.route('BTC'), params)
    assert client.session.budget.remaining == 9
    assert client.get(ti.route('BTC'), params) == original
    with pytest.raises(RuntimeError, match='budget'):
        client.get(ti.route('ETH'), params)
    assert client.session.budget.attempts == 1
    client.session.session.close()
    monkeypatch.delenv('OXARCHIVE_API_KEY')
    offline = ti.Client('2020-01-01')
    assert offline.get(ti.route('BTC'), params) == original
    native = ti.crosscheck([ti.Leg(**dict(MAKER, is_liquidation=True))], 10)
    assert native['outcomes']['request_failed'] == 1 and native['archive_reads'] == 0
    assert ti.receipt(offline, native)['fresh_credits'] == 0
    with pytest.raises(RuntimeError, match='OXARCHIVE_API_KEY'):
        offline.get(ti.route('ETH'), params)
    offline.session.session.close()


def test_entitlement_and_unknown_cost(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from contextlib import nullcontext
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('OXARCHIVE_API_KEY', 'unused')
    client = ti.Client('2020-01-01')
    monkeypatch.setattr(client.session.session, 'get', lambda *a, **kw: nullcontext(SimpleNamespace(status_code=403)))
    with pytest.raises(RuntimeError, match='retained-history access'):
        client.get(ti.route('BTC'), dict(start=START, end=END-1, limit=ti.LIMIT))
    cost = ti.receipt(client, ti.crosscheck([], 10))
    assert cost['unknown_charges'] == 1 and cost['fresh_credits'] is None and cost['fetched'] == 0
    assert client.session.budget.remaining == ti.BUDGET-10
    client.session.session.close()


def test_old_completed_day_is_allowed_in_study(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('OXARCHIVE_API_KEY', raising=False)

    def history(client, start, end):
        assert start == ti.ms('2020-01-01T00:00:00Z') and end-start == ti.oxa.DAY_MS
        return {'markets': ['BTC', 'ETH']}, {c: [ti.Leg(**dict(r, coin=c, timestamp=start,
            trade_id=i, order_id=20, is_liquidation=True)) for r in (TAKER, MAKER)]
            for i, c in enumerate(('BTC','ETH'))}

    monkeypatch.setattr(ti, 'fetch', history)
    monkeypatch.setattr(ti, 'charts', lambda *a: None)
    (tmp_path / 'data').mkdir()
    result = ti.study('2020-01-01')
    assert result['native_crosscheck']['outcomes']['request_failed'] == 2
    with pytest.raises(ValueError, match='completed UTC day'):
        ti.study('2999-01-01')


def test_optimized_reconciliation_is_not_an_assert(monkeypatch):
    original = ti.totals
    count = 0

    def corrupt():
        nonlocal count
        totals = original()
        count += 1
        if count == 1:
            totals['event']['trades'] = 7
        return totals

    monkeypatch.setattr(ti, 'totals', corrupt)
    with pytest.raises(RuntimeError, match='hourly trade count'):
        audit(TAKER, MAKER)
