# Load historical Hyperliquid trades into NautilusTrader

`load_trades.py` downloads one full UTC day of trades in a Hyperliquid core perpetual from the [0xArchive API](https://docs.0xarchive.io), writes them to a NautilusTrader Parquet catalog as `TradeTick` objects, and replays the day in a backtest. NautilusTrader's own `request_trades` for Hyperliquid reads a snapshot of recent trades and [has no time-range query](https://nautilustrader.io/docs/nightly/integrations/hyperliquid/), so a past day has to come from somewhere else.

For BTC on December 23, 2026, it loaded 447,159 trades totaling 50,421.73353 BTC. The catalog returned every trade unchanged and in order. Grouped into minutes, those trades match 0xArchive's 1-minute candles on open, high, low, close and trade count in all 1,440 minutes. NautilusTrader's own bars match in 1,434; the other six differ because of [trades exactly on the minute](#trades-exactly-on-the-minute).

## Run it

You need Python 3.13, 3.14 or 3.15 and an API key. The [free plan](https://0xarchive.io/signup) covers the most recent 30 days, so any of the last 29 completed UTC days works.

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/nautilus-hyperliquid-trades
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key
python load_trades.py
```

With no options it loads yesterday's BTC trades (UTC). Pick another market or day with:

```bash
python load_trades.py --symbol ETH
python load_trades.py --symbol BTC --day 2026-12-23
```

`--symbol` takes the exact name of a core perpetual that Hyperliquid lists today, such as `BTC` or `kPEPE`. `--day` takes a UTC day that has ended. Older days need the Build plan or higher ([pricing](https://0xarchive.io/pricing)).

## Use the trades in your own backtest

Each day is saved in its own catalog, together with the instrument definition NautilusTrader read from Hyperliquid when you first loaded it. With a `BacktestEngine` whose Hyperliquid venue is already set up:

```python
from backtest import read_catalog

instrument, trades = read_catalog("data/catalog/BTC-2026-12-23")
engine.add_instrument(instrument)
engine.add_data(trades)
```

`replay()` in [backtest.py](backtest.py) shows the full engine setup: a venue with zero fees, bar settings, a small strategy that sends one market order on the first complete bar, and the run. To replay a saved day without downloading anything or repeating the loader's checks, run the command below. It runs two backtests, one with bars that open on the minute and one with bars that open 30 seconds later:

```bash
python backtest.py data/catalog/BTC-2026-12-23 --day 2026-12-23
```

Each `TradeTick` has the traded price and size, the taker's side as `aggressor_side`, Hyperliquid's trade ID, and the trade time as both `ts_event` and `ts_init`. Because `ts_init` is the trade time, the replay adds no network delay.

## Trades in the same millisecond

Trades in the same Hyperliquid block share a timestamp, and the API does not return them in their order within the block. The loader sorts by timestamp, then block number (`bn`), then the smaller `event_index` of the trade's two fills. For BTC on December 23, that order gives our candle's open and close in all 1,440 minutes. Keeping the API's order within each timestamp changed the open or close of 261 of them.

## Trades exactly on the minute

The backtest uses NautilusTrader's default `left-open` bars, which leave out the opening instant and include the closing one. 0xArchive candles do the opposite, so a trade stamped exactly 12:01:00.000 is in NautilusTrader's 12:00 bar and in our 12:01 candle.

On December 23, four BTC trades landed exactly on a minute. NautilusTrader put all four in the bar that was closing. That changed 6 of its 1,440 bars compared with our candles. The other 1,434 matched on prices, on the number of trades the strategy received during the bar, and on volume to within floating-point error. With bars that start 30 seconds past the minute, 13 trades landed on a boundary and went the same way. Changing `time_bars_interval_type` from `left-open` to `right-open` did not move the four trades in 2.0.0rc11, so compare bars before you rely on that setting.

A trade stamped exactly at the day's first midnight goes into the previous day's 23:59 bar. The download stops just before the next midnight, so the last bar of the day cannot include a trade stamped exactly at midnight. With the 30-second offset, the first and last bars each cover only half a minute of the day.

<img alt="BTC trades stamped exactly on a one-minute bar boundary, December 23, 2026 UTC, NautilusTrader 2.0.0rc11. Bars opening on the minute: 4 trades went to the closing bar, 0 to the opening bar. Bars opening 30 seconds past the minute: 13 to the closing bar, 0 to the opening bar" src="minute-boundary.png" width="480">

## What the loader checks

- Every trade must arrive as two fills, buyer and seller, with the same time, block, price and size and exactly one taker. If any trade fails this, the script stops before it writes the catalog.
- Every price and size must fit the instrument's precision without rounding.
- The trades, grouped into minutes, must match 0xArchive's 1-minute candles. If a minute is missing on either side or differs, the script stops before it writes the catalog; `--accept-differences` loads the day anyway. Candle volumes can differ in the last floating-point digits, at most 0.0000000000008 BTC on December 23, and that does not stop the run. Minutes with neither trades nor a candle are counted as `both_empty`, so a gap in both would show there and not as a difference.
- The catalog is read back and compared with the download, trade by trade.
- The strategy must receive every trade once, in order. The prices and volume of NautilusTrader's bars, and the trades received during each bar, must equal the same trades grouped by its own boundary rule, or the script stops.

Backstop liquidations, auto-deleveraging, vault netting and settlement [do not trade against the order book](https://docs.0xarchive.io/rest-api/candles#how-candles-are-built). The loader counts them as `non_book_pairs` and leaves them out of the catalog. BTC had none on December 23. LIT had 63 on December 4, 2026; without them, its trades match our candles in all 1,439 minutes that have one. The other minute has neither an order book trade nor a candle. Ordinary liquidations fill resting orders and are kept.

Reports are saved under `data/reports/`, one folder per market and day. The [summary.json](summary.json) and chart on this page are from the December 23 BTC run.

## Cost and size

The December 23 BTC download was 91 pages, about 896 [credits](https://docs.0xarchive.io/credits): 1 per 1,000 fills, plus 1 for the candles. The free plan includes 50,000 credits a month. A run stops before it could use more than 5,000 credits; change that with `--max-credits`.

The downloaded pages and catalog took 266 MB, and a run used about 1.1 GB of memory. Running the same day again reads the saved pages and uses no credits; it still asks Hyperliquid for the instrument definition. To download a day again, delete its folders in `data/cache`, `data/catalog` and `data/reports`.

## Versions

`requirements.txt` pins NautilusTrader 2.0.0rc11, a release candidate. The scripts do not import on the stable 1.231.0 release.

## More

- [Second Bars from Trades](../trades-to-second-bars/): 1, 5 and 15-second bars as CSV
- [Candles to CSV](../hyperliquid-candles-to-csv/): candles from 1 minute to 1 week
- [Backtest Hyperliquid in Freqtrade, NautilusTrader or Jesse](https://docs.0xarchive.io/recipes/backtest-hyperliquid-freqtrade-nautilus-jesse) shows what each tool can download by itself and what our scripts add.
- [Trades API reference](https://docs.0xarchive.io/rest-api/trades)
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep downloaded trades and catalogs local.
