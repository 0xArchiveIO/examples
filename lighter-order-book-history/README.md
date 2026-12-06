# Lighter order book history: historical L2 depth and spread via API

Across 2,084 usable hourly books from November 7 through December 5, 2026 (UTC), median bid plus ask notional within 25 bps of mid on Lighter was $32.18M for BTC, $17.76M for ETH and $5.96M for SOL. This script samples historical Lighter L2 checkpoint books from the [0xArchive Lighter historical market data API](https://0xarchive.io/resources/market-data-guides/lighter-historical-market-data) and measures spread and resting USD notional within 10, 25 and 50 bps of mid.

![Hourly bid plus ask notional within 25 bps of mid on Lighter, November 7 through December 5, 2026 (UTC). Medians: BTC $32.18M, ETH $17.76M, SOL $5.96M](output/hourly_depth_25bps.png)

The default run requested 2,088 one-minute sample windows, one per market per hour, and kept 2,084 valid two-sided books. SOL's median spread was narrower than ETH's, but its 99th percentile was wider. By UTC hour of day, median depth within 25 bps was lowest at 23:00 for BTC ($29.24M) and ETH ($16.76M), and at 15:00 for SOL ($5.16M).

| Perp | Usable books | Median bid / ask levels | Median depth within 25 bps | Median spread | P99 spread |
|---|---:|---:|---:|---:|---:|
| BTC | 695 | 1,426 / 1,999 | $32.18M | 0.448 bps | 1.260 bps |
| ETH | 694 | 686 / 898 | $17.76M | 0.566 bps | 1.549 bps |
| SOL | 695 | 426 / 686 | $5.96M | 0.542 bps | 1.667 bps |

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/lighter-order-book-history
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python book_depth.py
```

It writes one CSV of per-book metrics per market to `data/` (for example `data/BTC_books.csv`), plus three charts and `summary.json` in `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python book_depth.py --days 7 --every-minutes 15
python book_depth.py --symbols BTC --days 2 --every-minutes 5
python book_depth.py --days 3
python book_depth.py --days 3 --end 2026-12-01  # dated; Build key once over 30 days old
```

- `--symbols`: Lighter perp symbols. Default `BTC ETH SOL`.
- `--every-minutes`: minutes between sample windows. Default 60.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. Default: 00:00 UTC today.

The script accepts at most 2,500 sample windows across all symbols. Raise `--every-minutes` or cut `--days` or symbols to fit.

## CSV columns

`sample_minute` (requested minute, UTC), `timestamp` (book time, UTC), `bid_levels`, `ask_levels`, `mid`, `spread_bps`, `bid_10bps`, `bid_25bps`, `bid_50bps`, `ask_10bps`, `ask_25bps`, `ask_50bps` (USD notional on that side within that distance of mid), `depth_25` (bid plus ask within 25 bps)

## Charts and summary

- `output/hourly_depth_25bps.png`: depth within 25 bps over the window
- `output/utc_hour_profile.png`: median depth and spread by UTC hour of day
- `output/spread_distribution.png`: share of sampled books at or below each spread
- `output/summary.json`: sample counts and exclusions, percentiles per band, and the 24 hourly medians per market

![Median Lighter depth within 25 bps and median spread by sampled UTC hour, November 7 through December 5, 2026. Depth was lowest at 23:00 UTC for BTC ($29.24M) and ETH ($16.76M) and at 15:00 UTC for SOL ($5.16M)](output/utc_hour_profile.png)

## What it costs

The default run requests 2,088 API pages, about 2,088 credits from an empty cache. L2 order book history costs 1 credit per 1,000 rows, with a minimum of 1 credit per request, and each sample window asks for at most two books. The Free plan includes 50,000 credits a month. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- Each sample requests `granularity=checkpoint` for one minute with `limit=2`. The script uses the returned price levels only when the response is a list with exactly one checkpoint, timestamped inside that minute, and reports no further page (`has_more` or `next_cursor`).
- At the default 60-minute interval, each hourly value uses the checkpoint in the first minute of the hour. With denser sampling, the chart shows the median of the retained samples in that hour; unsampled hours are blank.
- Gaps are counted, not filled. In this run one ETH window was ambiguous (more than one checkpoint or a further page reported), one SOL window returned no book, and one book each for BTC and ETH fell inside a capture gap listed in `meta.capture_gaps` and was excluded.
- Every level needs a numeric price and size, a finite positive price, a finite nonnegative size and best-price-first order; a book with a malformed level is invalid and counted in `malformed_books`. Levels with zero size are not resting liquidity: they never set the best quote, reach a band edge or count toward level counts. A usable book has at least one positive-size level per side and is uncrossed. All 2,084 retained books passed, with 0 malformed.
- Notional is price times size, in USD. Mid is the average of best bid and best ask. Spread is `(ask - bid) / mid × 10,000`.
- If a side's returned levels stop short of a band edge, that side's band is left blank and excluded from percentiles. In this run all 2,084 books reached both edges at 10, 25 and 50 bps.
- This example requests checkpoint history only. See the [API reference](https://docs.0xarchive.io) for other historical query parameters.
- History: Lighter L2 coverage begins January 29, 2026. Free keys get the most recent 30 days. [Build and above](https://0xarchive.io/pricing) get the full retained archive.

## More

- [Lighter historical market data guide](https://0xarchive.io/resources/market-data-guides/lighter-historical-market-data)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
