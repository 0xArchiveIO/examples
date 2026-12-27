# Backtest Hyperliquid perps in Vibe-Trading with real hourly funding

[Vibe-Trading](https://github.com/HKUDS/Vibe-Trading) is an open-source trading agent with its own backtester. This example adds Hyperliquid perps to it as a data source. You download a market once, and every backtest after that reads the local file, with no API key and no network connection. Prices come from [0xArchive](https://docs.0xarchive.io/rest-api/candles), funding rates from Hyperliquid.

The example also replaces the default funding charge. When a perp's data has no funding rates, Vibe-Trading charges longs 0.01% at 00:00, 08:00 and 16:00 UTC, whatever the coin, unless you set another rate. From November 26 to December 24, 2026 (UTC), that adds up to $87 on a $10,000 long. On Hyperliquid, which settles funding every hour, the same long paid $56.59 on BTC and $5.01 on XRP, and received $261.56 on STRK.

<img src="output/funding_by_coin.png" width="480" alt="Funding paid by a $10,000 long on the ten most traded core perps on Hyperliquid, November 26 to December 24, 2026 UTC. BTC $56.59, ETH $58.50, HYPE $72.54, ZEC $79.41, SOL $40.56, NEAR $58.28, XRP $5.01, ENA $59.43. Longs received $15.57 on XMR and $261.56 on STRK. Vibe-Trading's default charge is $87 for every coin.">

The position is held at $10,000 for all 696 hours, so these figures are funding only: no price changes and no trading fees. The ten coins had the most dollar volume over those dates among the core perps Hyperliquid lists today, which leaves out [HIP-3 markets](https://0xarchive.io/resources/market-data-guides/hyperliquid-hip3-historical-data).

## Run it

You need a source copy of Vibe-Trading and the Python environment you run it with (3.11 or later). Put your own path in place of `~/Vibe-Trading`:

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/vibe-trading-hyperliquid
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python download.py                          # BTC, last 29 full UTC days, 43 credits
python install.py ~/Vibe-Trading            # adds the data source to your copy
python backtest.py ~/Vibe-Trading           # runs one strategy with both funding modes
```

`install.py` adds one file and two lines, following Vibe-Trading's [custom data source guide](https://github.com/HKUDS/Vibe-Trading/blob/main/guides/capabilities.md). The last command below takes them out again.

```bash
python download.py --coins ETH SOL SUI      # core perps with data for every hour
python backtest.py ~/Vibe-Trading --coin SUI
python download.py --top-ten                # ranks core perps, downloads ten, 665 credits
python funding_by_coin.py                   # draws the chart above
python install.py ~/Vibe-Trading --remove
```

For a coin listed less than 29 days ago, ask for fewer with `--days`.

The Free plan includes 50,000 [credits](https://docs.0xarchive.io/credits) a month and reads the most recent 30 days. After an account's first 30 days it can't read the current UTC day, so the download ends with yesterday. To repeat this page's dates, add `--end 2026-12-25` to `download.py` (the end day itself is left out). From December 26, 2026 that needs a key on [Build or higher](https://0xarchive.io/pricing).

## What changes in a backtest

`backtest.py` runs the same strategy twice on the same hourly prices. Starting from $10,000, it buys with half the account when the 6-hour average closing price is above the 24-hour average, and sells when it no longer is. The first run charges Vibe-Trading's flat 0.01%, the second the rates Hyperliquid settled. The runs also differ in when they charge, which price values the position and how they check liquidation. Neither was liquidated.

| Coin | Funding paid, flat rate | Funding paid, settled rates | Trades |
| --- | ---: | ---: | ---: |
| BTC | $17.60 | $13.67 | 15 |
| SUI | $17.38 | $3.22 | 16 |

The second run turns on two Vibe-Trading settings, `perpetual_strict` and `funding_mode: data`. Without them, hourly rates in the data are still charged only three times a day. On the constant $10,000 BTC long from the chart, that used 87 of the 696 rates and came to $6.61 instead of $56.59.

## Use it in your own backtests

`download.py` saves to `~/.vibe-trading/data-bridge/hyperliquid`, a folder that backtests started by Vibe-Trading's agent can also read. Put these settings in the run's `config.json`, with dates inside your download:

```json
{
  "source": "oxarchive",
  "codes": ["BTC-USDT-PERP"],
  "interval": "1H",
  "start_date": "2026-11-26",
  "end_date": "2026-12-24",
  "perpetual_strict": true,
  "funding_mode": "data",
  "market_risk_source": "0xArchive:hyperliquid:openinterest"
}
```

Vibe-Trading recognizes perps by names ending in `-USDT-PERP`, so the example uses that ending. The data is Hyperliquid's USDC-margined market, with no conversion.

## Where the data comes from

- **Prices:** hourly candles from 0xArchive.
- **Mark prices:** 0xArchive's [open interest history](https://docs.0xarchive.io/rest-api/open-interest), which records the mark price about once a minute. The hourly high and low come from those readings, 58 to 60 an hour here, so they can miss a brief spike.
- **Funding rates and margin tiers:** Hyperliquid's public API, which needs no key. The rates are the ones it settled each hour. The margin tiers are today's, since the API has no history for them.

## Limits

- The data source serves one-hour bars only. With settled funding, Vibe-Trading accepts at most one payment per bar.
- The backtest multiplies each rate by the first mark price recorded in the hour. Hyperliquid uses its oracle price, so the totals are estimates, not account records. Using the first recorded oracle price instead changes BTC's $13.67 by less than one cent.
- Tested on Linux with Python 3.12 and Vibe-Trading commit `47e1b89`. `install.py` stops before editing if either line it looks for is missing or repeated, or if a different file is already in its place.

## Files

- `download.py`: fetches the data and writes one Parquet file per coin
- `oxarchive_loader.py`: the data source Vibe-Trading loads
- `install.py`: adds it to your copy of Vibe-Trading, or removes it
- `backtest.py` and `signal_engine.py`: the two runs and their strategy
- `funding_by_coin.py`: the ten-coin comparison and its chart
- `oxa.py`: API key, paging and retries
- `test_example.py`: offline tests, run with `python -m unittest -v`

To look at funding on its own, see [Hyperliquid funding rate history](../hyperliquid-funding-rate-history/).

[Backtest Hyperliquid in Freqtrade, NautilusTrader or Jesse](https://docs.0xarchive.io/recipes/backtest-hyperliquid-freqtrade-nautilus-jesse) shows what each tool can download by itself and what our scripts add.
