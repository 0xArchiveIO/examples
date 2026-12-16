# Export Hyperliquid BTC taker flow in 5-minute bars, with hourly funding

`btc_flow_funding.py` writes two CSVs for Hyperliquid BTC: taker buy and sell volume in 5-minute bars, and funding by UTC hour. For November 17 through December 15, 2026 (UTC), it wrote every interval, 8,352 bars and 696 hours, and on every bar taker buy plus sell matched the candle's quote volume within one part per billion. Flow, candles and funding observations come from the [0xArchive API](https://0xarchive.io/data-types/order-flow); settled funding rates come from Hyperliquid's public API. On Build or above, the same script exports flow from March 22, 2025 and funding from May 20, 2023 ([command below](#how-far-back-it-goes)). Missing intervals stay in the files as rows.

<img alt="Hyperliquid BTC from November 17 to December 15, 2026 UTC in three panels: the 5-minute close falling from $64,704 to $44,279, cumulative taker delta falling to about -$2.4 billion, and Hyperliquid's settled hourly funding in basis points per hour" src="flow_and_funding.png" width="560">

The chart shows closes and cumulative taker delta at bar end and settlements at their event times. Cumulative delta restarts after missing flow. With venue funding off, the chart shows archive means at hour end.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-btc-flow-and-funding
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python btc_flow_funding.py
```

The default window is the 29 whole UTC days before today. The script prints a new folder under `data/exports/` for each run. It keeps both CSVs, the chart and the summary together. The folder name includes the symbol, flow start, funding start, exclusive end and funding source. Flow windows of 30 days or less produce `flow_and_funding.png` and `summary.json`. Longer flow windows produce `coverage.png` and `summary_full.json` instead.

The default dates change at midnight UTC. Use `--days 29 --end 2026-12-16` for the dates shown here. With the same dates, symbol and options, a complete `data/cache` avoids new requests. Cached pages can miss corrections. Move the cache aside to fetch all pages again.

## How far back it goes

The full history needs a Build plan or higher, because Free keys read only the most recent 30 days:

```bash
python btc_flow_funding.py --start 2025-03-22T12:00Z --funding-start 2023-05-20T02:00Z --end 2026-12-16
```

- **The BTC flow export starts March 22, 2025 at 12:00 UTC.** This is the [5-minute candle boundary](https://docs.0xarchive.io/rest-api/candles), not the first trade. 0xArchive has every Hyperliquid core trade from March 22, 2025, plus some earlier trades. For early starts, the script checks candles around that date and rejects starts before the boundary. Through December 15, 2026, the CSV has 182,448 slots. At least one source reported activity in 182,430. Neither returned a row for 18.
- **The first BTC funding hour in the May 2023 archive query was May 20 at 02:00 UTC.** Hyperliquid returned its first settlement in this window during the 08:00 UTC hour that day. Of 31,342 hours through December 15, 2026, the archive had values for 31,041 and Hyperliquid returned settlements for 30,941.
- That is about 21 months of 5-minute flow and 43 months of funding.

<img alt="Monthly shares of requested UTC slots with observations. BTC activity ranges from 99.88% to 100%. Archive funding reaches a low of 88.75% in September 2024. The bottom panel counts hours with a venue row, not the share of scheduled payments. First and last months are partial." src="coverage.png" width="560">

The full run's counts are in `summary_full.json`.

## Options

```bash
python btc_flow_funding.py --days 1
python btc_flow_funding.py --days 29 --end 2026-12-16  # Build if outside Free history
python btc_flow_funding.py --coin ETH
python btc_flow_funding.py --no-venue-funding
```

- `--days`: whole UTC days before `--end`, 1 to 30, default 29.
- `--end`: exclusive end date, `YYYY-MM-DD`, default today (UTC).
- `--start`: a date or a UTC hour such as `2025-03-22T12:00Z`. It overrides `--days`.
- `--funding-start`: a date or whole UTC hour at or before the flow start. It sets the funding window for both sources and their checks. The default is the flow start.
- `--coin`: Hyperliquid core perp symbol, default `BTC`.
- `--no-venue-funding`: skip Hyperliquid's public funding history and the raw funding check. All venue columns stay blank.
- `--refresh-venue`: fetch fresh Hyperliquid settlement pages. This does not refresh the archive.

Free includes every route used here. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 days or fewer with `--end` unset. Keep both starts inside that window. Build and above read the full retained archive ([pricing](https://0xarchive.io/pricing)).

## Outputs

The export needs a positive candle trade count and an archive funding observation. With venue funding on, an empty or prematurely ended settlement history stops the run. Starts before a symbol's first observation can leave leading blanks. The filenames use the selected symbol.

`hyperliquid_BTC_flow_5m.csv` has one row for every 5-minute slot. A row stamped `T` covers `[T, T + 5 minutes)` in UTC:

- `open`, `high`, `low`, `close`: candle prices in USD per unit of the asset. `volume_base` is the quantity traded (BTC by default). `quote_volume_usd` is USD notional. `trade_count` counts trades, not fills.
- `taker_buy_usd`, `taker_sell_usd`: nonnegative USD notionals. `delta_usd = taker_buy_usd - taker_sell_usd`. Positive delta means more taker buying than selling. `taker_buy_share = taker_buy_usd / (taker_buy_usd + taker_sell_usd)`. This fraction runs from 0 to 1. It is blank for missing flow or zero total notional.
- `empty`: `true` when neither source reports positive activity. Reported zero volumes stay zero. Missing values and prices without trades stay blank. Prices never carry forward.
- `routes_agree`: `false` when the candle's quote volume and the flow's buy plus sell differ by more than one part in a billion, or only one of them has the slot. It is blank if both rows are absent. Each column keeps its own source's value.

`hyperliquid_BTC_funding_1h.csv` has one row per UTC hour. For hour `H`, the flow bars and archive mean cover `[H, H + 1 hour)`. The mean is known only after the hour ends. The settlement is a separate event stamped during that hour.

- `funding_rate_settled_venue`: Hyperliquid's decimal fraction per settlement, not a payment. `settlement_period_hours` gives the period when known. `settlement_time_ms` is the exact Unix timestamp in milliseconds. The CSV uses the UTC hour containing that timestamp. In the 29-day example, events fell 0 to 133 milliseconds after the hour. `settlement_offset_gt_1s` flags events more than a second after the hour.
- Apply the rate only to a position eligible at that event, never once per 5-minute bar. Positive funding means longs pay shorts. Negative funding means shorts pay longs. The payment also depends on position size and the oracle price at settlement.
- `funding_rate_hourly_mean`: the archive's `interval=1h` rate. The hour describes the averaging window, not the settlement period. The export keeps the original decimal fraction. Do not treat early values as hourly rates.
- `funding_rate_8h`: the venue fraction unchanged for an 8-hour settlement, or the hourly fraction times 8. It is blank without a known period or a venue rate. It is not the sum of eight payments.
- `premium`: the archive's hourly premium, a ratio to the oracle price, not a percentage.

An hourly fraction of 0.0000125 is 0.125 basis points per hour. Its simple 8-hour equivalent is 0.0001, or 1 basis point.

## Checks

The script rejects out-of-window rows, duplicate or off-grid timestamps in indexed series, inconsistent cursors and failed sample checks. In the overlap it checks for one funding row and 12 flow rows per UTC hour, including placeholders. That checks row alignment, not coverage. If a structural check fails, the script publishes no new CSVs, chart or summary. Cached responses and earlier exports can remain.

1. **Flow against candles, every bar.** In the published 29 days all 8,352 bars agreed within tolerance. The largest difference was about $0.0000024. In the longer run, both sources returned values for 182,429 slots. Two exceeded tolerance: June 21, 2025 at 09:30 UTC and June 28 at 03:40 UTC. The largest difference was $163,794.90, or 16.68% of candle quote volume. June 21 at 09:25 UTC had flow but no candle. `summary_full.json` lists all three flags.
2. **One hour rebuilt from raw trades.** The script sorts hours with positive reported candle trade counts by count, then time. It picks the lower quartile at zero-based index `floor((n - 1) / 4)`. It counts each `trade_id` once and accepts a single fill or a consistent pair. On taker fills, `B` means buy and `A` means sell. On maker fills, the taker side is the opposite. On November 24, 2026 at 06:00 UTC, all 12,196 trades had paired fills. Counts matched exactly in all 12 bars. Buy and sell notionals matched within one part per billion.
3. **Funding against Hyperliquid's settlements.** The comparison uses hourly settlements only. For 204 of 696 UTC hour labels in the 29-day example, the archive mean and venue fraction differed by at most 0.000000000001. The largest difference was about 0.27 basis points per hour. This compares different observations, not settlement accuracy.

With venue funding on, the script checks raw archive observations only for the last 29 days or the shorter requested funding window. Both published runs checked the same 696 hours. Each archive rate and premium matched its same-hour arithmetic mean within 0.000000000001. The hours had 58 to 60 observations each. `funding.venue_check` also compares the last observation within 180 seconds before the UTC hour and the first strictly later observation in that hour. The first hour has no prior observation in the check. These times refer to the UTC hour boundary, not the exact settlement time.

## What it costs

With an empty cache, the 29-day example needs an estimated 64 archive pages and 86 credits. The longer run needs 484 pages and about 499 credits. Hyperliquid's public API adds 2 and 62 pages respectively, before retries. It needs no key. Both published runs used cached pages and made zero new requests.

5-minute taker flow costs 1 credit per request, candles 1 credit per 10,000 rows, and trades and funding 1 credit per 1,000 rows ([credits](https://docs.0xarchive.io/credits)). The [Free plan](https://docs.0xarchive.io/free-tier) includes 50,000 credits a month.

## Notes on the data

- Taker flow counts each trade once, on the taker's side, in USD notional. `taker_buy_share` is a share of notional, not of trade count.
- BTC settlement hour labels were 8 hours apart from May 20, 2023 at 08:00 UTC through June 8 at 00:00 UTC. The first hourly rate had the 01:00 UTC label. The 57 earlier rates fit the 8-hour scale, not the hourly scale. The next 24 fit the hourly scale. `funding.venue.transition_scale_check` in `summary_full.json` compares both scales using venue premiums. Hyperliquid's [funding rules](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/funding) describe today's hourly payments.
- Of 401 hours without a venue row, 6 precede the first settlement in the export and 392 fall between 8-hour settlements. The hourly series has three gaps: July 2 and August 23, 2023 at 20:00 UTC and August 15, 2024 at 13:00 UTC. `summary_full.json` lists these separately from the archive's 301 blank hours.
- An `empty` slot does not prove the market had no trades.

## More

- [Second bars from trades](../trades-to-second-bars/): short bars rebuilt from trades
- [Funding rate history](../hyperliquid-funding-rate-history/): hourly funding and open interest across perps
- [Order flow data](https://0xarchive.io/data-types/order-flow) and [funding data](https://0xarchive.io/data-types/funding)
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). The [0xArchive Data License](https://0xarchive.io/policies/data-license) covers data from 0xArchive.
Hyperliquid's terms apply to its public API. Keep raw pages and CSVs local. Share only aggregate results.
