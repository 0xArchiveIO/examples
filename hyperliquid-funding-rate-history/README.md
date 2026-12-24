# Hyperliquid historical funding rate and open interest API

The 0xArchive API returns past funding rates and past open interest for Hyperliquid perps. BTC history starts May 20, 2023 for both. Hyperliquid's own info API gives open interest only as a current value.

Both requests use the same `start`, `end` and `interval`:

```bash
API=https://api.0xarchive.io/v1
for series in funding openinterest; do
  curl -sG $API/hyperliquid/$series/BTC \
    -H "X-API-Key: $OXARCHIVE_API_KEY" \
    -d start=2026-12-22T00:00:00Z \
    -d end=2026-12-22T23:59:59Z \
    -d interval=1h
done
```

For December 22, 2026, each request returned 24 hourly rows with the same timestamps. Hourly values are averages of that hour's observations. In the hour from 00:00 UTC:

- BTC funding averaged 0.0000125 (`funding_rate`), or 0.00125% an hour.
- BTC open interest averaged $1.061B on one side (`open_interest_one_side_usd`). `open_interest` counts both sides, in BTC: 47,152.

Leave out `interval` to get observations about one minute apart.

A [free key](https://0xarchive.io/signup) reads the most recent 30 days. After an account's first 30 days, it can't read the current UTC day, so on Free set both dates to yesterday. [Build and above](https://0xarchive.io/pricing) read the full history.

## 25 perps, 29 days

From November 7 through December 5, 2026 (UTC), XMR had the highest average annualized hourly funding of 25 Hyperliquid core perps, at +29.06%, and TRUMP the lowest, at -31.23%. The 25 are the active perps in the current core instruments list, as cached by the script, with the most quote volume on the window's last UTC day, December 5. BTC one-sided open interest fell 31.65%, from $1.603B to $1.096B. ALGO was the only selected market whose open interest rose, by 116.44%. `funding_history.py` reads the hourly [funding](https://0xarchive.io/data-types/funding) and [open interest](https://0xarchive.io/data-types/open-interest) history and charts it.

![Bar chart of average annualized hourly funding, November 7 through December 5, 2026 UTC, for the 25 active perps in the cached Hyperliquid core instruments list with the most December 5 quote volume: XMR highest at +29.06%, TRUMP lowest at -31.23%, BTC at +6.32%, 6 of 25 negative](output/ranked_funding.png)

The script reads the core perp instruments list, ranks the 179 active perps by quote volume on the last UTC day of the window, keeps the top 25, and reads 29 days of hourly `funding_rate` and `open_interest_one_side_usd` for each. All 179 had positive volume that day. Membership is chosen at the end of the window, not as of November 7. BTC funding was positive in 566 of 696 hours and averaged +6.32%. No selected market had a missing hourly bucket for funding or open interest.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-funding-rate-history
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python funding_history.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python funding_history.py --days 7
python funding_history.py --coins BTC ETH SOL      # pick markets; skips the ranking candles
python funding_history.py --top 10 --days 14
python funding_history.py --coins kPEPE --days 7
python funding_history.py --days 7 --end 2026-12-01  # dated; Build key once over 30 days old
```

- `--coins`: Hyperliquid core perp symbols, space or comma separated, case sensitive (`kPEPE`, not `KPEPE`).
- `--top`: how many markets to keep, ranked by quote volume on the last UTC day of the window. Default 25.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. The default is 00:00 UTC today. The script sends one millisecond before it as the inclusive API end.

## What you get

- `output/ranked_funding.png`: average annualized funding per market, sorted.
- `output/funding_and_open_interest.png`: hourly funding above and one-sided USD open interest below, for BTC if selected, otherwise the first selected market.
- `output/daily_funding_heatmap.png`: daily average funding per market.
- `output/summary.json`: per market funding statistics, missing hours, first and last observed open interest with their UTC hours, and ranking-day volume, plus the BTC funding check and the page receipt.

![BTC hourly annualized funding and one-sided open interest on Hyperliquid, November 7 through December 5, 2026 UTC: open interest fell 31.65%, from $1.603B to $1.096B](output/funding_and_open_interest.png)

## What it costs

The default run requests 232 API pages, about 232 credits from an empty cache: 180 for the instruments list and ranking candles, 2 for the BTC funding check, and 50 for hourly funding and open interest. `--coins` skips the ranking candles only. Funding and open interest cost 1 credit per 1,000 rows, candles 1 credit per 10,000 rows, and every page at least 1 credit ([credits](https://docs.0xarchive.io/credits)). The Free plan includes 50,000 credits a month ([pricing](https://0xarchive.io/pricing)).

## Notes on the data

- The script reads the API's hourly series (`interval=1h`), one value per UTC hour, not the settled payment. In a 12-hour BTC check, December 4 at 12:00 to December 5 at 00:00 UTC, all 12 hourly values matched the mean of that hour's raw observations within 1e-13 (fractional rate), and 9 of 12 matched the hour's last raw observation within the same 1e-13. The check covers only those 12 BTC hours. Drop `interval=1h` from the request to get raw observations.
- Hyperliquid settles funding hourly. Positive funding means longs pay shorts.
- Annualized funding is the hourly fractional rate × 24 × 365 × 100, simple and not compounded. These are scaled hourly observations, not realized returns. XMR's single-hour annualized range was -1,097.08% to +1,465.47%.
- The open interest chart uses the API field `open_interest_one_side_usd`, one-sided open interest denominated in USD. Changes reflect both price and position size. This script does not reconstruct the field from raw observations. The BTC change compares the 00:00 UTC November 7 and 23:00 UTC December 5 hourly values.
- A full set of hourly buckets does not show every underlying observation was captured.
- Ranking uses the instruments list as first saved in data/cache and volume on the last day of the window, so it is not point-in-time. Delete data/cache to refresh the list.
- Heatmap cells average the hours observed that day; gray means no observations. The symmetric color limit is the larger of 0.01 and the 95th percentile of absolute daily means.
- Core funding and open interest coverage begins May 20, 2023; individual markets can start later. Free keys get the most recent 30 days; [Build and above](https://0xarchive.io/pricing) read the retained archive. This example does not query HIP-3.

## More

- [Hyperliquid funding rate data](https://0xarchive.io/data-types/funding)
- [Funding rates](https://0xarchive.io/tools/funding-rates) and [open interest](https://0xarchive.io/tools/open-interest) tools
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [Funding rate scanner notebook](../funding-rate-scanner/): BTC funding on Hyperliquid and Lighter side by side
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
