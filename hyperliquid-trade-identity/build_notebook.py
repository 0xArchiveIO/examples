"""Run python build_notebook.py to regenerate hyperliquid_trade_identity.ipynb."""
from textwrap import dedent

import nbformat as nb


def md(text):
    return nb.v4.new_markdown_cell(dedent(text).strip())


def code(text):
    return nb.v4.new_code_cell(dedent(text).strip())


cells = [
    md('''
    # Check Hyperliquid trade identity before counting volume

    Each Hyperliquid trade comes back from the API as two fill rows, one per
    side, sharing a trade ID. This notebook turns a whole UTC day of 0xArchive's
    BTC and ETH fills back into trades three ways and compares trade counts and
    base-asset volume: by trade ID alone, by a matched-pair rule, and by the
    matched-pair rule with different order IDs required on the two rows.

    Install with `python -m pip install -r requirements.txt` and put
    `OXARCHIVE_API_KEY` in this folder's `.env` or your environment. The
    published day is estimated at 963 credits from an empty cache. For the two
    liquidation comparisons, the notebook reads each maker's account from a
    fresh 0xArchive response and sends it to Hyperliquid's API; it never saves
    the address.
    '''),
    code('''
    from decimal import Decimal
    from dotenv import load_dotenv
    from IPython.display import Image, display
    from trade_identity import CHECKS, study

    load_dotenv('.env')
    # Published run: December 20, 2026 (UTC).
    # Set DAY = None to use the most recent whole UTC day before today.
    DAY = '2026-12-20'
    result = study(DAY)
    print(result['window']['start'], 'to', result['window']['end_exclusive'], '(exclusive)')
    print('Markets:', ' and '.join(result['selection']['markets']) + '.')
    markets = result['markets']
    scopes = {**markets, 'Combined': result['combined']}
    for coin, a in markets.items():
        print(f"{coin}: {a['rows']:,} fill rows")
    '''),
    md('''
    ## Does the trade ID alone merge trades?

    The notebook compares trade ID alone with (market, block number, trade ID)
    and (market, event time, trade ID), and counts how many markets, blocks and
    event times each trade ID spans. A lower count under one key shows IDs that
    another key separates. Equal counts do not prove every trade has a unique
    ID; they show none were merged on this day.
    '''),
    code('''
    def amounts(values):
        return ', '.join(f'{Decimal(value):,f} {coin}' for coin, value in values.items())

    for label, a in scopes.items():
        print(label, 'per-ID spans:', a['id_spans'])
        print('Ambiguous groups and representative volumes:', a['ambiguous'])
        for name, values in a['keys'].items():
            print(f"  {name:9} {values['trades']:>9,} trades   {amounts(values['base'])}")
        diff = a['delta']['verified_minus_bare']
        print(f"  Verified minus bare: {diff['trades']:+,} trades, {amounts(diff['base'])}")
    display(Image(filename='data/volume.png', width=560))
    '''),
    md('''
    ## Do the two rows of each trade match?

    Before pairing, identical combinations of the retained fields are counted
    once and the extra copies reported. Two rows with the same market, event
    time and trade ID pass the matched-pair rule when one is the taker and one
    the maker, their sides are opposite, price, size and block time are
    identical strings, block numbers are equal, and their order IDs differ or both rows carry
    the liquidation flag. A trade ID with one row is unverifiable; one with
    more than two rows fails. The strict rule rejects a shared order ID even on
    flagged liquidations.
    '''),
    code('''
    for coin, a in markets.items():
        print(f"{coin}: {a['projected_duplicate_extra_copies']:,} extra projected copies; "
              f"{a['distinct_legs_sharing_tid']:,} distinct legs sharing an ID; "
              f"{a['single_legs']:,} singles")
        loss = a['strict_distinct_oid_rule']
        print(f"Strict would drop {loss['dropped_trades']:,} same-order liquidation trades: "
              f"{amounts(loss['dropped_base'])}")
        print('Fraction of matched volume:', loss['dropped_share_of_matched_volume'])
        print('Representation only:', a['representation_only'])
        print('Pair violations:', a['violations'])
        print('Taker actions on failed pairs:', a['failed_pair_taker_actions'])
        for reason, examples in a['examples'].items():
            print(reason, examples)
    '''),
    md('''
    ## Does Hyperliquid report the same liquidations?

    The notebook checks up to ten matched pairs that share an order ID and
    carry the liquidation flag on both rows, in ascending block number and
    trade ID order. For each it refetches that 0xArchive page, reads the
    maker's account, and asks Hyperliquid's `userFillsByTime` for that
    account's fill at that millisecond. It compares trade ID, order ID, price
    and size and reads the liquidation method. It does not check the taker
    fill. A missing fill is not counted as a disagreement: the results keep
    missing fills, incomplete responses and failed requests apart.
    '''),
    code('''
    native = result['native_crosscheck']
    print(f"{native['eligible']:,} eligible; {native['attempted']:,} attempted; "
          f"{native['not_attempted']:,} beyond cap")
    print('Maker comparisons:', native['outcomes'])
    print('Fields:', native['fields'])
    print('Confirmed methods:', native['methods'])
    print('Methods on mismatches:', native['mismatch_methods'])
    print(f"{native['reads']:,} native reads; {native['archive_reads']:,} fresh archive attempts")
    '''),
    md('''
    ## Does the buy/sell side hold up?

    For a taker row, `B` is a buy and `A` a sell. The taker's `direction` is
    compared with that side: `Open Long`, `Close Short` and `Short > Long` are
    buys; `Open Short`, `Close Long` and `Long > Short` are sells; other values
    are outside the mapping. This compares two fields of the same row, so it
    catches a reversed side convention when the direction labels are
    unchanged, but it does not establish the aggressor independently. As a
    control, the whole analysis reruns with `A` and `B` swapped.
    '''),
    code('''
    for coin, a in markets.items():
        print(coin, 'Matched takers:', a['aggressors'])
        print('Unpaired takers:', a['unpaired_takers'], 'Inferred from single makers:',
              a['inferred_from_makers'], 'Invalid groups:', a['invalid_groups'])
        print('Inverted minus normal:', a['inversion']['delta'])
        print('Changed hours:', a['inversion']['changed_hours'])
        print('Position flips:', a['position_flips'])
        print('Other taker actions:', a['other_directions'])
        print(f"Bare IDs before / after swap: {a['keys']['bare']['trades']:,} / {a['inverted_bare_trades']:,}")
        print(f"{'Check':<14} {'Unit':<11} {'PASS':>9} {'FAIL':>9} {'UNVERIFIABLE':>13}  Reason")
        for key, (label, unit, reason) in CHECKS.items():
            row = a['checks'][key]
            print(f"{label:<14} {unit:<11} {row['PASS']:>9,} {row['FAIL']:>9,} "
                  f"{row['UNVERIFIABLE']:>13,}  {reason}")
    '''),
    md('''
    ## What these fields cannot show

    The analysis has no client receipt times and no block retransmission
    history, so neither can be checked. It does not compare the accounts on
    the two rows. It keeps only a flag for all-zero transaction hashes, so it
    does not group rows by transaction. A trade missing both rows leaves
    nothing to check, so completeness of the day is not verifiable here.
    '''),
    code('''
    for coin, a in markets.items():
        print(f"{coin}: {a['distinct_zero_hash_legs']:,} distinct legs with a zero hash; "
              f"{a['distinct_twap_legs']:,} with a TWAP ID")
    print('Estimated usage, including cached pages:')
    for mode in ('cold', 'mixed', 'warm'):
        if mode in result['credits']:
            print(mode, result['credits'][mode])
    '''),
]

notebook = nb.v4.new_notebook(cells=cells, metadata={
    'kernelspec': {'display_name': 'Python 3', 'language': 'python', 'name': 'python3'}
})
nb.write(notebook, 'hyperliquid_trade_identity.ipynb')
