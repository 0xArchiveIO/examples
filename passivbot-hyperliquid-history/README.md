# Backtest Passivbot on months of Hyperliquid history

[Passivbot](https://github.com/enarjord/passivbot) backtests on one-minute candles. Hyperliquid's API serves only [the most recent 5,000](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/info-endpoint) of them, about three and a half days. That is too short for the two example strategies that ship with Passivbot 9.0.0: they read weeks of prices as warm-up before their first simulated trade.

This example downloads the longer history from [0xArchive](https://docs.0xarchive.io/rest-api/candles), saves it in the folder layout Passivbot reads, and writes a config that points one of those strategies at it. Downloading 120 days of BTC, ETH, SOL and HYPE took 22 seconds and 72 [credits](https://docs.0xarchive.io/credits).

## Run it

You need:

- Python 3.12 or later, and Passivbot 9.0.0 installed with its `[full]` profile ([its guide](https://github.com/enarjord/passivbot/blob/v9.0.0/docs/installation.md))
- an 0xArchive key on the [Build plan or higher](https://0xarchive.io/pricing), because the Free plan reads the most recent 30 days and both strategies need more

In Passivbot's Python environment:

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/passivbot-hyperliquid-history
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key
python export_candles.py --days 120
python make_config.py ~/passivbot
```

`make_config.py` uses Passivbot's trailing martingale example unless you choose the other one, EMA anchor. It prints the backtest command with your own paths. Run that next. It looks like this:

```bash
(cd ~/passivbot && passivbot backtest /path/to/passivbot-hyperliquid-history/config.json)
```

With a [free key](https://0xarchive.io/signup), run `python export_candles.py` with no options. It saves the last 29 full days, enough to check the files or test a strategy of your own with a shorter warm-up.

## What we ran

One export, `python export_candles.py --days 120 --end 2026-12-24`, with both strategies as they ship. It covers August 26 to December 23, 2026 (UTC).

| Strategy | Minutes simulated per coin | Shortest export to simulate a week |
| --- | ---: | ---: |
| Trailing martingale | 117,359 | 46 days |
| EMA anchor | 106,559 | 54 days |

The export holds 172,800 minutes per coin. Most of the ones not simulated are warm-up, and the backtest ends at the start of the last day. The shortest exports assume no gaps in the candles. For EMA anchor, run:

```bash
python make_config.py ~/passivbot --example ema_anchor_long
```

## Minutes with no trades

Now and then a minute passes with no trades in a coin, and our API has no candle for it. That happened 38 to 45 times per coin in these 120 days. It matters because Passivbot uses only the longest unbroken stretch of candles. With those minutes left out, it kept 21,673 of the 171,323 BTC minutes it had loaded and stopped:

```text
ValueError: HLCV data has no tradable candles after warmup
```

So the export fills each one with a candle at the previous closing price and zero volume, which is [what Hyperliquid's own API returns](https://docs.0xarchive.io/rest-api/candles) for a minute without trades. Before filling a minute, it looks for signs of missing trades:

- **Last 5,000 hours, about 208 days:** for the hour around the empty minute, our trade counts must add up to the count in Hyperliquid's own hourly candle. This costs no credits. If Hyperliquid sends no counts, the export says so and uses the check below.
- **Older dates, or an hour where the counts differ:** it looks for trades in the 0xArchive API, at one credit or more for each empty stretch. If it finds an order book trade, the export stops.

For older dates, a coin that trades rarely costs more: BTC and SUI from March 23 to April 19, 2025 took 626 credits, because SUI had 633 empty minutes.

Minutes before a coin's first candle stay empty. If a coin has no trades for more than a day at the end of your dates, the export stops, because the coin may be delisted.

The filled minutes are listed in `data/gaps.json`. To leave them empty, add `--leave-gaps`, which brings back the problem above.

## Use your own strategy

`make_config.py` changes five settings and leaves the strategy alone. To do the same in your own config:

```json
{
  "backtest": {
    "exchanges": ["hyperliquid"],
    "start_date": "2026-08-26",
    "end_date": "2026-12-23",
    "ohlcv_source_dir": "/path/to/passivbot-hyperliquid-history/data"
  },
  "bot": {"global": {"universe": {"approved_coins": ["BTC", "ETH", "HYPE", "SOL"]}}}
}
```

Set `end_date` to the last day you exported. Passivbot stops at 00:00 on that date and needs a Bitcoin price there. With an end date one day later, our run tried to fetch that price from Binance.

Choose other coins and dates with:

```bash
python export_candles.py --coins BTC SUI --start 2026-06-01 --end 2026-12-01
```

The export stops just before the `--end` date, so this one's last day is November 30. Use the names Hyperliquid gives its core perps, such as `BTC` or `kPEPE`. The first full day in the archive is March 23, 2025. A coin listed later can have a partial first day.

## Limits

- Hyperliquid's own candles leave liquidation prices out of the open, high, low and close. Ours [include them](https://docs.0xarchive.io/rest-api/candles#how-candles-are-built), because those trades fill resting orders too. In a crash our highs and lows can reach further, so a resting order can fill in this backtest at a price Hyperliquid's candle would not show.
- On June 21 and 28, 2025, a few trades have only one side on record. They have no candle, so the export treats those minutes as empty and tells you.
- These files hold prices and volume only, not funding.
- `make_config.py` supports the two examples in Passivbot 9.0.0. The days they need could change in a later release.
- Tested on Linux with Python 3.12.
- Each run downloads everything again and replaces the last export in `data`.

## Files

- `export_candles.py`: downloads the candles, checks the empty minutes and writes one file per coin and day
- `make_config.py`: writes `config.json` from a Passivbot example
- `oxa.py`: requests to 0xArchive and Hyperliquid
- `test_export.py`: offline tests, run with `python -m unittest -v`
- `output/summary.json`: candle counts, credits and backtest results

For other formats, see [candles to CSV](../hyperliquid-candles-to-csv/).

[Backtest Hyperliquid in Freqtrade, NautilusTrader or Jesse](https://docs.0xarchive.io/recipes/backtest-hyperliquid-freqtrade-nautilus-jesse) shows what each tool can download by itself and what our scripts add.
