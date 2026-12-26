# Backtest Freqtrade on Hyperliquid's past prices

[Freqtrade](https://github.com/freqtrade/freqtrade) trades on Hyperliquid but can't download its history: `freqtrade download-data` stops with "Historic data not available for Hyperliquid". Hyperliquid's own API serves only [the most recent 5,000 candles](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) at each timeframe.

This script downloads longer history from [0xArchive](https://docs.0xarchive.io/rest-api/candles) and the hourly funding rates from Hyperliquid, and saves both where Freqtrade's backtester reads them. The files use Freqtrade's default folder and Feather format, so your futures config and strategy need no changes.

| Timeframe | Hyperliquid's API | Free 0xArchive key |
| --- | ---: | ---: |
| 1m | 3.5 days | 29 days |
| 5m | 17 days | 29 days |
| 15m | 52 days | 29 days |
| 1h | 208 days | 29 days |

The [Build plan or higher](https://0xarchive.io/pricing) reaches back to March 2025 at every timeframe. A Free key reads the most recent 30 days, and after your account's first 30 days that leaves out the current UTC day.

## Run it

You need [Freqtrade](https://www.freqtrade.io/en/stable/installation/) and an [0xArchive key](https://0xarchive.io/signup). A free one is enough for these steps. In Freqtrade's Python environment:

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/freqtrade-hyperliquid-history
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key
freqtrade create-userdir --userdir user_data
python download.py user_data
freqtrade backtesting --config config.json --userdir user_data --strategy SampleStrategy
```

This saves 29 full days of 5-minute candles for BTC and ETH. In our test it took a few seconds and 4 [credits](https://docs.0xarchive.io/credits); the Free plan includes 50,000 a month. `SampleStrategy` comes with Freqtrade.

If you already use Freqtrade, pass your own `user_data` folder and config instead. If you run Freqtrade in Docker, install `requirements.txt` in any Python 3.11 or later, run `download.py` there and point it at the `user_data` folder you mount.

## Choose pairs, timeframes and dates

```bash
python download.py user_data --pairs SOL/USDC:USDC KPEPE/USDC:USDC --timeframes 1m 15m
python download.py user_data --days 365     # Build plan or higher
```

This only downloads. Set the same pairs in `pair_whitelist` and the same `timeframe` in your config, or the backtest keeps using the old ones.

- **Pairs:** any core perp on Hyperliquid today, by its Freqtrade name.
- **Timeframes:** 1m, 5m, 15m, 30m, 1h, 4h and 1d. The 1h candles are always saved too, because Freqtrade needs them to work out funding. With 1m candles saved for every pair and a strategy on a longer timeframe, you can add `--timeframe-detail 1m` to a backtest. `SampleStrategy` needs 200 candles before it can start, so 29 days are too short for it at 4h and 1d.
- **Dates:** full UTC days, ending yesterday unless you set `--end`, which is the day to stop before. The first full day is March 23, 2025. For a coin listed later, the script tells you the most `--days` you can use.

A later download adds to the files from an earlier one, as long as the dates touch. The script won't change files it didn't write.

## A 21-month run

With a paid key, we downloaded BTC, ETH, SOL and HYPE from March 23, 2025 to December 24, 2026 (UTC) into an empty folder:

```bash
python download.py user_data --days 642 --end 2026-12-25 \
  --pairs BTC/USDC:USDC ETH/USDC:USDC SOL/USDC:USDC HYPE/USDC:USDC
```

It took 103 seconds and 214 credits, and saved at least 184,875 five-minute candles per coin. We added SOL and HYPE to `pair_whitelist`, and Freqtrade 2026.11 ran `SampleStrategy` with 50 USDC per trade:

| | Trades | Net funding paid (USDC) |
| --- | ---: | ---: |
| With the funding files | 1,439 | 14.84 |
| Without them | 1,447 | 0.00 |

Without a funding file, Freqtrade logs a warning and charges no funding. The number of trades changes too, because funding counts toward the profit a trade must reach before it closes.

## How funding is worked out

Hyperliquid settles funding every hour, and the script saves the rate it settled each time. Freqtrade multiplies that rate by the size of the position and the opening price of the 1h candle. Hyperliquid uses its oracle price instead of the candle, so a backtest estimates funding and won't match an account to the cent.

We also tried Hyperliquid's mark prices, recorded about once a minute, in place of the 1h candles. Over 29 days and 117 trades in four coins, total funding changed by less than 0.01 USDC and no trade changed, so this example leaves them out.

## Missing candles

A coin can go a few minutes without a trade, and then there is no candle. Freqtrade fills those with the last price and no volume. Before saving, the script checks that nothing traded there. It compares the hour's trade count with Hyperliquid's own, or looks at 0xArchive's trades for those minutes when Hyperliquid no longer has the count. If it finds an order book trade, it stops.

Three known moments are let through. On June 21 and 28, 2025, a few trades have only one side on record, and the script tells you when it meets them. On May 30, 2026, a transfer between vaults was recorded as a trade but never reached the order book.

The script also stops if Hyperliquid returns no funding rate for an hour, because Freqtrade would charge nothing for it.

## Limits

- Core perps only. Spot, HIP-3 and delisted markets aren't covered.
- Hyperliquid's own candles leave liquidation prices out of the open, high, low and close. Ours [include them](https://docs.0xarchive.io/rest-api/candles#how-candles-are-built), so highs and lows can reach further in a crash.
- Hyperliquid limits how fast funding rates can be read, so a long download can pause for up to a minute or two.
- Tested on Linux with Python 3.12 and Freqtrade 2026.11.

## Files

- `download.py`: downloads, checks and saves the data
- `config.json`: a minimal dry-run config for the backtest above, with no exchange keys
- `oxa.py`: requests to 0xArchive and Hyperliquid
- `test_download.py`: offline tests, run with `python -m unittest -v`
- `output/summary.json`: the figures from the 21-month run

For CSV files, see [candles to CSV](../hyperliquid-candles-to-csv/). For Jesse, see [Hyperliquid history for Jesse](https://github.com/0xArchiveIO/0xarchive-quant/tree/main/examples/jesse-hyperliquid-history).

[Backtest Hyperliquid in Freqtrade, NautilusTrader or Jesse](https://docs.0xarchive.io/recipes/backtest-hyperliquid-freqtrade-nautilus-jesse) shows what each tool can download by itself and what our scripts add.
