# Hyperliquid OHLCV candles to CSV

For Hyperliquid BTC from November 7 through December 5, 2026 (UTC), `candles_to_csv.py` wrote 41,745 one-minute candles to one CSV from the [0xArchive API](https://0xarchive.io/resources/market-data-guides/hyperliquid-ohlcv-data). 15 of the window's 41,760 minute slots had no candle. The same script reads Hyperliquid core perps, HIP-3 builder perps on Hyperliquid, and Lighter mainnet, at intervals from 1 minute to 1 week.

![Hyperliquid BTC 1-minute closes, November 7 through December 5, 2026 UTC. Lower panel: 41,745 candles from 0xArchive; Hyperliquid's candleSnapshot returned 3,708 candles for the same window, the first at December 3 10:12 UTC](output/hyperliquid_BTC_1m.png)

The committed run read those 41,745 candles from 5 cached archive pages. It also sent a live request to Hyperliquid's public `candleSnapshot` endpoint at 21:45 UTC on December 6. After filtering to the same half-open UTC window, that request returned 3,708 candles. The first one opened December 3 at 10:12 UTC. Hyperliquid documents that `candleSnapshot` returns [only the most recent 5,000 candles](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint).

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-candles-to-csv
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python candles_to_csv.py
```

It writes `data/hyperliquid_BTC_1m.csv`, `output/hyperliquid_BTC_1m.png` and `output/summary.json`. An identical rerun reads data/cache and makes no 0xArchive API requests. The Hyperliquid comparison is a new live request on every run; add `--no-compare` to skip it.

## Options

Other example invocations. The committed output is Hyperliquid BTC at 1m.

```bash
python candles_to_csv.py --days 7
python candles_to_csv.py --coin ETH --interval 5m
python candles_to_csv.py --coin xyz:TSLA --interval 1h   # HIP-3 builder perp
python candles_to_csv.py --family lighter --coin BTC
# Dated window: needs a Build key once it falls outside the rolling 30 days
python candles_to_csv.py --days 7 --end 2026-12-01
```

- `--family`: `hyperliquid` (core perps, the default), `hip3` (builder perps on Hyperliquid) or `lighter`. A `dex:COIN` symbol selects `hip3`. `--venue` is accepted as an alias. Find HIP-3 symbols on the [HIP-3 markets page](https://0xarchive.io/markets/hip-3).
- `--interval`: `1m`, `5m`, `15m`, `30m`, `1h`, `4h`, `1d` or `1w`.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. The default is 00:00 UTC today. The script sends one millisecond before it as the inclusive API end.
- `--no-compare`: skip the Hyperliquid `candleSnapshot` request.

## Outputs

CSV columns: `timestamp` (UTC, interval open), `open`, `high`, `low`, `close`, `volume`, `quote_volume`, `trade_count`, as the API reports them. The script checks that all eight fields are present, that every `timestamp` parses as an ISO 8601 UTC time (a null or unparseable one stops the run), that the seven other fields convert to numbers with none missing, that high and low bracket open and close, that no timestamp repeats with different values, and that every open lies on the interval grid. It writes the CSV only after those checks pass.

`output/summary.json` records the window, expected and returned interval counts, every run of missing intervals with its start and length, the number of UTC days with a gap, and the `candleSnapshot` status (a malformed reply is recorded as an invalid native response and the comparison is skipped), request time, candle count, first candle and overlap with the missing slots.

## What it costs

The default run requests 5 API pages, about 5 credits from an empty cache. Candles cost 1 credit per 10,000 rows ([credits](https://docs.0xarchive.io/credits)). The Free plan includes 50,000 credits a month ([pricing](https://0xarchive.io/pricing)).

## Notes on the data

- The archive returned no candle for 15 minute slots, in 7 runs of 1 to 3 minutes on 6 UTC days. The last run started December 5 at 08:40 UTC and lasted 3 minutes. 3 of the 15 slots fall after the first `candleSnapshot` candle, and `candleSnapshot` returned a candle for 3 of them. The other 12 are older than anything it returned.
- A missing candle is not evidence of zero trades. This example does not distinguish inactivity from incomplete capture.
- The window is half-open, `[start, end)`, so back-to-back runs never duplicate a candle.
- The `candleSnapshot` count depends on when you run the script. The summary records the request time.
- HIP-3 candles start December 22, 2025. Start dates for each family are on the [data coverage page](https://0xarchive.io/tools/data-coverage). Free keys get the most recent 30 days; [Build and above](https://0xarchive.io/pricing) read the full retained archive.

## More

- [Hyperliquid OHLCV data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-ohlcv-data)
- [Data coverage](https://0xarchive.io/tools/data-coverage)
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
