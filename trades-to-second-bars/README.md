# Build 1s, 5s and 15s OHLCV bars from trades

`second_bars.py` turns archived trades into 1-second, 5-second and 15-second OHLCV bars. For Hyperliquid BTC from 12:00 to 12:03 UTC on December 10, 2026, it built 180 one-second bars from 1,005 trades pulled from the [0xArchive API](https://docs.0xarchive.io). 16 of those seconds had no trade, and each one is written as an empty bar with no open, high, low or close. The bar volumes add up to exactly 66.43126 BTC, the input volume, at all three intervals. Rolled up to minutes, the bars match the archive's own 1-minute candles on open, high, low, close and trade count. The same script reads Lighter.

![Hyperliquid BTC bars at 1s, 5s and 15s from 12:00:30 to 12:01:00 UTC on December 10, 2026. The 12:00:41 second had no trades and is shown as a hatched empty slot with no price. A trade stamped exactly 12:00:45.000 opens the 12:00:45 bar in all three panels.](output/hyperliquid_BTC_second_bars.png)

Two cases decide whether second bars are right:

- **A trade exactly on a bar edge.** Each bar covers `[open, open + N)`. The trade stamped 12:00:45.000 goes into the 1s, 5s and 15s bars that start at 12:00:45 and sets all three opens. It is not in any bar that ends at 12:00:45. The December 10 window has 4 trades exactly on a whole second, and this one also lands on a 5-second and a 15-second edge.
- **A second with no trades.** The 12:00:41 bar has `trade_count` 0, zero volume, empty `open`, `high`, `low` and `close`, and `empty` set to `true`. No price is copied into the bar. The `prev_close` column holds the close of the previous bar in the same CSV that had trades, kept apart from the traded prices. It stays blank on every row up to and including the first bar that had trades.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/trades-to-second-bars
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python second_bars.py
```

The default window is 12:00 to 12:03 UTC yesterday. It writes `data/hyperliquid_BTC_1s.csv`, `data/hyperliquid_BTC_5s.csv`, `data/hyperliquid_BTC_15s.csv`, `output/hyperliquid_BTC_second_bars.png` and `output/summary.json`. An identical Hyperliquid rerun reads `data/cache` and makes no API requests. To rebuild exactly the window shown here:

```bash
python second_bars.py --start 2026-12-10T12:00:00Z --minutes 3
```

## Options

```bash
python second_bars.py --venue lighter
python second_bars.py --coin ETH --minutes 10
python second_bars.py --start 2026-12-10T14:30:00Z --intervals 1,5,10,15,30
python second_bars.py --skip-empty
```

- `--venue`: `hyperliquid` (core perps, the default) or `lighter`. Lighter's trade history is finalized once a day, so the Lighter default is 12:00 UTC on the latest finalized day before today, and the window's last millisecond must be at or before `meta.finalized_through` (a window ending at 00:00 UTC is fine once the previous day is finalized). Each Lighter run reads that watermark fresh.
- `--coin`: the market symbol, default `BTC`.
- `--start`: UTC start instant, for example `2026-12-10T14:30:00Z`.
- `--minutes`: window length, default 3. The start and end must fall on the grid of every interval in use (1s, 5s, 15s and any you add), and on whole UTC minutes for windows of a minute or more, so no bar covers only part of its span. The window must have ended before you run it.
- `--intervals`: which bar lengths to write as CSVs, in seconds, default `1,5,15`. The checks and the chart always use 1s, 5s and 15s.
- `--skip-empty`: leave empty bars out of the CSVs. The checks and the chart still count them.

Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. The default window always ends before today. Build and above read the full retained archive ([pricing](https://0xarchive.io/pricing)).

## Outputs

CSV columns: `timestamp` (UTC bar open), `open`, `high`, `low`, `close`, `volume`, `quote_volume`, `trade_count`, `buy_taker_volume`, `sell_taker_volume`, `empty`, `prev_close`.

The script writes the CSVs, the chart and the summary (`output/summary.json`, or `output/summary_lighter.json` for Lighter) only after every check that applies passes. If one fails, or the window has no trades, it prints the reason and writes nothing. The 1-minute comparison runs on the complete minutes in the window; a window shorter than a minute skips it and the summary says so.

1. At each interval, the bar volumes, quote volumes and trade counts add up exactly to the input trades. Sums use decimal arithmetic on the API's string prices and sizes, so the check is equality, not a tolerance.
2. 5-second bars rebuilt from the 1-second bars equal the 5-second bars built directly from trades, and 15-second bars rebuilt from the 5-second bars do too.
3. The 1-second bars rolled up to 1 minute agree with the archive's 1-minute candles for every complete minute in the window. On December 10, all 3 minutes matched exactly on open, high, low, close and trade count. The candle route returns volume as a floating-point number; the largest volume difference was 0.000000000000006 BTC, inside the tolerance the summary states and consistent with floating-point rounding.

## What it costs

The run shown here requested 4 API pages from an empty cache, about 4 credits: 3 pages of trades (1 credit per 1,000 rows) and 1 page of 1-minute candles (1 credit per 10,000 rows). The Lighter run over the same minutes also took 4 pages, one of them the watermark read. Busier windows need more trade pages. See [credits](https://docs.0xarchive.io/credits); the Free plan includes 50,000 credits a month.

## Notes on the data

- In both December 10 windows, every trade came back as two fill rows, one per side, sharing a `trade_id`: 2,010 rows for 1,005 Hyperliquid trades. The script counts each trade once and checks each pair (one taker, opposite sides, same price, size and timestamp). A trade with only one row is accepted and counted separately in the summary. Its taker side is that row's side if the row is the taker, and the opposite side if it is the maker.
- Several trades often share one millisecond: 168 milliseconds in the Hyperliquid window held more than one trade. Hyperliquid trades carry no sequence number finer than the millisecond, so within a millisecond the script orders trades by where each `trade_id` first appears in the pages the API returned. That is a fixed rule, not a guaranteed execution order. On Lighter it uses the same rule and does not use the venue's `transaction_time_us` field. At 1 second, a different order inside the edge millisecond could change 32 opens and 16 closes on Hyperliquid, and 45 opens and 48 closes on Lighter. `summary.json` lists these counts for every interval.
- The Lighter run over the same three minutes had 969 trades, 14 empty seconds and no trade exactly on a 15-second edge. All checks passed. Its results are in `output/summary_lighter.json` and `output/lighter_BTC_second_bars.png`.
- Lighter rows carry a `trade_type`. The script builds bars from `trade` and `liquidation` rows and counts anything it leaves out. The December 10 Lighter window had only `trade`.
- An empty bar means the API returned no included trade in that bar's span. Whether you draw it as a gap, drop it (`--skip-empty`) or show the last known price, keep that price apart from traded OHLC, as the CSV does.

## More

- [Candles to CSV](../hyperliquid-candles-to-csv/): ready-made 1-minute to 1-week candles
- [Lighter trades history](../lighter-trades-history/): every Lighter trade in a window as CSV
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
