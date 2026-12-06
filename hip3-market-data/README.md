# HIP-3 historical market data: when trade.xyz stock and index perps trade

For the eight highest-volume markets in this HIP-3 ticker screen, 52.38% of their summed quote volume fell outside 09:30 to 16:00 New York time on weekdays, November 7 through December 5, 2026 (UTC). The 57.04 billion total adds each market's `quote_volume` in its own quote asset, without conversion, so it is not a dollar figure. All eight selected markets had the `xyz:` prefix. The script pulls candles and hourly funding for HIP-3 builder-deployed perps on Hyperliquid from 0xArchive ([HIP-3 historical data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-hip3-historical-data)). The session clock uses weekday 09:30 to 16:00 New York time and does not adjust for US holidays such as Thanksgiving (November 26, 2026 is in the window) or early closes.

![Share of quote volume by session for the eight highest-volume markets in this HIP-3 screen, November 7 through December 5, 2026 UTC: 47.62% weekday 09:30 to 16:00 New York time, 40.86% weekday off-hours, 11.52% weekend](output/volume_share_by_session.png)

Weekday off-hours carried 40.86% and weekends 11.52%. The average absolute hourly return was 0.942% in regular hours, 0.675% in weekday off-hours and 0.362% on weekends.

| Rank | Market | 29-day hourly quote volume | Weekend share |
| --- | --- | ---: | ---: |
| 1 | `xyz:XYZ100` | 14.22B | 16.60% |
| 2 | `xyz:NVDA` | 14.02B | 9.09% |
| 3 | `xyz:SP500` | 10.30B | 12.19% |
| 4 | `xyz:SOXL` | 6.80B | 7.19% |
| 5 | `xyz:SNDK` | 3.80B | 10.62% |
| 6 | `xyz:MU` | 3.21B | 10.89% |
| 7 | `xyz:SPCX` | 2.41B | 8.55% |
| 8 | `xyz:DRAM` | 2.28B | 10.12% |

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hip3-market-data
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python stock_perps_hours.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python stock_perps_hours.py --days 14
python stock_perps_hours.py --top 4 --days 7
python stock_perps_hours.py --days 3
```

- `--top`: how many of the highest-volume markets to analyze, 1 to 12, default 8.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`; the window stops at 00:00 UTC that day. Default today. Dated windows need a Build key once they fall outside the rolling 30 days.

Markets come from an explicit equity, ADR, ETF and index allowlist of exact tickers (`EQUITIES`, `INDEXES`); add new tickers there.

## What you get

`summary.json` holds, per market and session: quote volume and share, average absolute hourly return and funding, weekend moves, candle counts and the heatmap peak.

![Summed hourly quote volume by New York weekday and candle-start hour for the eight selected markets; the largest cell is Monday 09:00 with 2.70 billion in summed quote volume](output/volume_hour_of_week.png)

The largest heatmap cell is Monday 09:00 New York time, with 2.70 billion in summed quote volume and no tie. `output/top_market_weekends.png` plots `xyz:XYZ100` hourly closes with each weekend shaded.

The fetched inventory had 284 records. The allowlist selected 170 unique symbols; 124 had positive hourly quote volume in the window. Ranking uses the inventory this run fetched, not a point-in-time listing history.

## What it costs

The default run requests 187 API pages, about 187 credits from an empty cache. Candles cost 1 credit per 10,000 rows, funding 1 per 1,000 rows, minimum 1 per request. Before a fresh request, the script stops if its estimate has reached 2,500 credits. The Free plan includes 50,000 credits a month. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- Sessions: weekday 09:30 to 16:00 New York time is regular hours, Saturday and Sunday weekend, the rest weekday off-hours.
- Volume shares use returned half-hour candles; they do not measure volume in unobserved intervals. A session with no returned candles gets null volume and share in `summary.json`, not 0. Each market's `quote_volume` is in its own quote asset. Totals and rankings sum those values as served, with no currency conversion, and imply no dollar comparability.
- Returns need adjacent traded hourly candles, and pooled means weight each market-hour equally. Weekday 09:00 hourly returns are excluded because they cross 09:30. Funding is grouped by its timestamp.
- `xyz:SNDK` had 693 traded hourly candles (3 hours without one) and 1,385 traded half-hour candles (7 without). The other seven had all 696 and 1,392. No zero-trade hourly candles were returned for the selected markets. Hourly and half-hour candle starts must sit on the UTC grid, or the script stops.
- Across 24 complete market-weekend observations, the mean absolute perp moves were 3.35% from Saturday's first half-hour open to Sunday's last half-hour close, 9.31% from Friday's 16:00 bar boundary to Monday's 09:30 open, and 1.46% from Monday 09:30 to 10:30, all New York time. These are fixed clock times, not official cash prints. A pair counts only if all five endpoint half-hour candles traded.
- `funding_rate` is treated as a per-hour decimal rate; the script reports `abs(rate) × 10,000` in bps, not annualized.
- The same ticker on two deployers counts as two markets.
- History: HIP-3 trades start October 13, 2025, candles and liquidations December 22, 2025, and funding, open interest and L2 order books February 16, 2026. Free keys read the most recent 30 days. [Build and above](https://0xarchive.io/pricing) read the full retained archive.

## More

- [Hyperliquid HIP-3 historical data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-hip3-historical-data)
- [HIP-3 deployers and markets](https://0xarchive.io/markets/hip-3)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [HIP-3 asset dashboard notebook](../hip3-asset-dashboard/): price, flow and open interest for one HIP-3 market
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
