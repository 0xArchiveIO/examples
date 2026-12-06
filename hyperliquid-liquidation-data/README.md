# Historical Hyperliquid liquidation data and cascade detection

For BTC, ETH, SOL and HYPE on Hyperliquid core perps, the API returned 495,896 liquidation fills totaling $4.591B in notional from November 7 through December 5, 2026 (UTC). Long liquidations accounted for 81.17% of that notional, and the default clustering rule found 1,272 cascades, meaning clusters of reported liquidation fills above each market's threshold. This script reads the reported fills from the [0xArchive liquidations API](https://0xarchive.io/resources/market-data-guides/hyperliquid-liquidations-data), groups them into clusters and measures the price move during and after each one.

![Daily Hyperliquid liquidation notional for BTC, ETH, SOL and HYPE, November 7 through December 5, 2026 (UTC), split into long and short. The largest UTC day across the four markets was December 4, with $824.24M](output/daily_liquidation_notional.png)

Summed across the four markets, the largest UTC day was December 4, 2026: $824.24M, of which $756.82M was long liquidations. BTC alone accounted for $3.468B while its 1-minute close went from $75,835 to $43,095. Among these four markets, the largest cascade started December 4 at 22:45 UTC: 9,787 BTC liquidation fills over 293.028 seconds. Long liquidations accounted for 98.33% of its $176.44M notional. The first fill was $47,311 and the last was $46,175, a 2.40% decline.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-liquidation-data
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python liquidation_cascades.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python liquidation_cascades.py --coins BTC ETH --days 7
python liquidation_cascades.py --gap-seconds 30 --threshold-usd 1000000
python liquidation_cascades.py --coins SOL --days 5
# dated: needs a Build key once outside the rolling 30 days
python liquidation_cascades.py --coins SOL --days 5 --end 2026-12-01
```

- `--coins`: Hyperliquid core perp symbols. Default `BTC ETH SOL HYPE`.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. Default: 00:00 UTC today.
- `--gap-seconds`: the longest pause between fills inside one cascade. Default 60.
- `--threshold-usd`: a fixed cascade size cutoff in USD, replacing the per-coin 99th percentile.

Before each page lookup, the script stops if its cumulative empty-cache estimate has reached 2,500 credits. This is a local limit, not a billing cap.

## What you get

| Market | Liquidation fills | Notional (USD) | Cascade threshold (USD) | Cascades |
| --- | ---: | ---: | ---: | ---: |
| BTC | 331,322 | $3,467,609,062 | $1,548,938 | 352 |
| ETH | 64,077 | $769,630,949 | $82,054 | 306 |
| SOL | 45,072 | $172,140,768 | $43,577 | 319 |
| HYPE | 55,425 | $181,506,601 | $30,626 | 295 |

`summary.json` holds these totals, daily totals across the selected markets, label counts, data checks and the ten largest cascades.

![Table of the ten largest detected cascades by reported notional among BTC, ETH, SOL and HYPE core perps, November 7 through December 5, 2026 (UTC). All ten were long-dominant, led by $176.44M of BTC on December 4 and $168.42M of ETH on November 8](output/largest_cascades.png)

`output/cascade_size_vs_price_move.png` plots all 1,272 cascades by notional against first-to-last fill price move, colored by dominant side.

## What it costs

The default run requests 519 API pages, about 519 credits from an empty cache. Liquidation history costs 1 credit per 1,000 rows and candles cost 1 credit per 10,000 rows, with a minimum of 1 credit per request. The Free plan includes 50,000 credits a month. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- The analysis reads fill timestamp, trade ID, price, size, side and direction. It uses transaction hashes and liquidated-user identifiers only for an aggregate grouping check. The [API reference](https://docs.0xarchive.io) has the full schema.
- Long or short comes from `direction` (`Close Long`, `Liquidated Cross Short` and similar). Unknown labels stay unclassified; none appeared in this run.
- One liquidation can execute as many fills under one transaction hash. Across the four markets, 30,235 groups with a valid nonzero transaction hash and a liquidated user contained multiple distinct trade IDs. The largest had 941 distinct trade IDs on ETH. The script sums fills; it does not count positions.
- The script rejects fills missing a timestamp, trade ID, price or size, and drops exact repeated rows. Rows that share a trade ID but differ in price or size stop the run. Candles with a null or off-minute timestamp also stop the run rather than being dropped. This run had none of these.
- Each of the four markets had at least one reported fill on each of the 29 UTC days. This script does not independently reconcile the reported fills.
- Notional is fill price times size, not realized loss.
- A cascade here is a cluster of reported liquidation fills, not proof of a completed cascade: a run of fills on one coin with no gap longer than 60 seconds, kept when its total exceeds the retrospective 99th percentile of that coin's one-minute notional over the whole window. Minutes with no returned fills count as zero. Markets are not merged, and the window edges can split a cascade.
- The price move uses the first and last fill prices, ordered by timestamp and then trade ID. It is not a candle return or a price impact estimate.
- Follow-through: for targets 15 and 60 minutes after the last fill, the script uses the one-minute bar scheduled to have most recently closed by that time. A missing bar gives null, not a filled price. Each market had 15 to 18 missing 1-minute candles; no cascade had a null.
- The API also serves projected liquidation price-level endpoints, which this example does not use.
- History: Hyperliquid liquidations coverage begins December 22, 2025. This script reads core perps only. Free keys get the most recent 30 days. [Build and above](https://0xarchive.io/pricing) get the full retained archive.

## More

- [Hyperliquid liquidations data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-liquidations-data)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [Liquidation heatmap notebook](../liquidation-heatmap/): price-vs-time heatmap of BTC liquidations
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
