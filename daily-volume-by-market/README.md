# Daily volume for every Hyperliquid perp and Lighter market

`daily_volume.py` downloads one daily candle series per market and writes USD volume by day to one CSV, for every Hyperliquid perp, HIP-3 perp and Lighter market. It then ranks the markets and lists the ones between two volume limits. From November 24 through December 22, 2026 (UTC), 611 markets traded, and 52 of them each did between $25 million and $50 million over the 29 days: 19 Hyperliquid perps, 18 HIP-3 perps and 15 on Lighter. That took 806 API requests, about 806 credits. The Free plan includes 50,000 credits a month.

<img alt="Number of markets by total USD volume, November 24 through December 22, 2026 UTC. $25M to $50M: 19 Hyperliquid perps, 18 HIP-3 perps, 15 Lighter markets. $1B and up: 8, 18 and 6. Under $1M: 0, 23 and 56" src="output/volume_bands.png" width="480">

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/daily-volume-by-market
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python daily_volume.py
```

The list starts like this:

```text
2026-11-24 through 2026-12-22 (UTC): 52 markets traded at least $25,000,000 and less than $50,000,000

      venue        market  volume_usd  trades  days_with_candle
    lighter          GRAM $49,040,420 183,778                29
hyperliquid       USELESS $48,079,031 263,334                29
hyperliquid           APE $47,758,830 279,047                29
hyperliquid           DOT $46,156,987 164,904                29
       hip3         io:MU $46,055,026 102,339                29
```

A first run takes a few minutes. The same command on the same UTC day reads `data/cache` and makes no API requests. Saved candles do not expire, so delete `data/cache` to download them again.

## Options

```bash
python daily_volume.py --min 1e9 --max 1e12         # $1 billion to $1 trillion
python daily_volume.py --days 1 --venues lighter    # yesterday, Lighter only
python daily_volume.py --days 7 --venues hip3       # the last 7 days, all HIP-3 builders
```

- `--min`, `--max`: USD volume over the whole window. A market at `--min` is included and one at `--max` is not. They change the printed list, not the CSVs.
- `--venues`: any of `hyperliquid`, `hip3` and `lighter`, separated by commas.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. The default is today, so the last day is yesterday.

## Outputs

- `data/daily_volume.csv`: `date`, `venue`, `market`, `volume_usd`, `volume_base`, `trades`. One row per market and UTC day with a candle.
- `data/volume_ranking.csv`: every market that traded, largest first, with its total, trade count, number of days with a candle and volume band.
- `output/volume_bands.png`: number of markets in each volume band, by venue.
- `output/summary.json`: total volume, market counts and band counts by venue.

Each run replaces these files. It does not add a day to the old ones.

## How the volumes compare with the venues' own candles

We compared this window with daily candles from each venue's public API on December 23, 2026.

- **Hyperliquid:** base volume (to within 0.0001%) and trade count matched on all 7,893 market-days checked, covering all 179 perps that traded and 102 of the 203 HIP-3 perps. Hyperliquid's candles have no USD volume to compare.
- **Lighter:** our volume includes liquidation trades and Lighter's daily candles leave them out. We checked 1,088 market-days in 39 markets. USD volume was equal on 692. On the other 396, ours was higher by the value of that day's liquidation trades. Both leave out auto-deleveraging and market settlements.

## Notes on the data

- **Not included:** Hyperliquid spot and HIP-4 outcome markets.
- **USD volume** is the candle's `quote_volume`, with each unit counted as one dollar. HIP-3 builders use USDC, USDH, USDe or USDT0 as collateral. The script does not convert between them.
- **One name, several contracts.** The same asset can trade as a Hyperliquid perp, as HIP-3 perps from different builders and on Lighter. Each is a separate row.
- **Delisted markets are included** when they traded in the window and are still on 0xArchive's market list. The script reads today's list, active or not, even when `--end` is in the past.
- **Repeated names:** candles are requested by name, so two listings with the same name are ranked as one market. On December 23, 2026, the Lighter list had SNDK and ASELS twice each.
- **Missing days:** a day without a candle has no row and adds nothing to the total. Of the 611 markets, 545 have a candle on all 29 days. Check `days_with_candle` before you compare a new listing with an older market.

## What it costs

One credit per market, plus the market lists. Candles cost 1 credit per 10,000 rows, with a minimum of 1 per request ([credits](https://docs.0xarchive.io/credits)). For yesterday alone, run `--days 1`. It takes as many requests as 29 days, because every market needs one request either way.

## More

- [Hyperliquid OHLCV data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-ohlcv-data)
- [Candles to CSV](../hyperliquid-candles-to-csv/): one market at intervals from 1 minute to 1 week
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep the CSVs local.
