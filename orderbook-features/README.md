# Order book features from the public sample

Build `orderbook_features.parquet` from the [November 9 to 15, 2026 sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample/tree/073f382fd037b01dd42d0f2acd17489c0f9aa5b5). No API key or account required. The file has one row per snapshot: 483,806 rows across 56 daily files.

## Run

From this folder, with Python 3.10 or later:

```bash
python -m pip install pyarrow
python orderbook_features.py
```

The script downloads the pinned manifest and only the `orderbook_top10_10s` files (59 MB). It checks their SHA-256 hashes and row counts before replacing the output. For a local copy of that revision, use `--sample /path/to/sample` with `manifest.csv` and the original directory layout. Set `--output` to choose another file. Run the tests with `python -m pytest` after installing `pytest`.

## Read the columns

**Only ten price levels per side are visible.** A band can extend past the last level, so depth can be understated. The 10, 25 and 50 bps sums often match because all ten levels already fit inside 10 bps. Imbalance measures only the visible book.

- `timestamp` is the source snapshot time in UTC, stored to the millisecond. Keep `venue`, `coin` and `timestamp` together. The script does not round times, fill gaps or use later rows.
- `venue` is `hyperliquid` (BTC, ETH, HYPE and HIP-3 contracts `xyz:GOLD`, `xyz:SILVER`, `xyz:XYZ100`) or `lighter` (BTC and ETH). `coin` preserves the source symbol.
- `best_bid` is the highest bid; `best_ask` is the lowest ask. Prices use the market’s quote units. `mid = (best_bid + best_ask) / 2` and `spread_bps = 10000 * (best_ask - best_bid) / mid`.
- For `b` in 10, 25 and 50, `depth_{b}bps_bid` and `depth_{b}bps_ask` sum `sz` on the corresponding side where `abs(px - mid) <= mid * b / 10000`. Sizes are in units of the instrument, not USD notional. Bounds use decimal arithmetic before conversion to float64.
- `imbalance = (B - A) / (B + A)`, where `B` and `A` are `depth_10bps_bid` and `depth_10bps_ask`. Positive means more bid size. Five snapshots have no size within 10 bps on either side, so imbalance is null there.

The sample contains 25 crossed Lighter snapshots (21 BTC, 4 ETH). Their best bid exceeds the best ask. The script preserves the negative spreads. Filter on `spread_bps >= 0` to exclude these snapshots.

For other dates, see the [order book API](https://docs.0xarchive.io/rest-api/order-books?utm_source=orderbook-features&utm_medium=devtool&utm_campaign=devtools-2026-12). Free covers the most recent 30 days, through yesterday UTC after the first 30 account days. Build and above cover the full retained history.
