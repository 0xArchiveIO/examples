# How often does an order book snapshot overstate what you could fill?

A backtest that fills orders at the depth shown in a snapshot assumes that depth is still there when the order arrives. `snapshot_fills.ipynb` tests that on one hour of Hyperliquid BTC, 14:00 to 15:00 UTC on December 15, 2026. Every 250 ms it simulates immediate-or-cancel orders with limits that would fill them on the latest snapshot. It checks the reconstructed book 250 ms after each decision. With a fresh snapshot, 26.6% of verified $500,000 orders did not fill in full. With 5-second polling, 44.3% fell short. With 30-second polling, 49.3% fell short. The replay uses [L2 checkpoints from the 0xArchive API](https://0xarchive.io/data-types/l2-order-books), block changes and deeper levels from L4. A separate check measures trades between the snapshot and arrival.

<img alt="Verified simulated BTC orders not filled in full with 250 ms latency. For fresh snapshots and polling every 1, 5 and 30 seconds, the rates were 20.7%, 28.6%, 41.1% and 48.0% for $100k, 26.6%, 34.8%, 44.3% and 49.3% for $500k, and 32.2%, 40.7%, 46.7% and 48.3% for $2m. Vertical bars show bounds including unknown outcomes." src="overstatement_by_interval.png" width="560">

The question comes from a [Quant Stack Exchange post](https://quant.stackexchange.com/questions/87985/estimating-executable-fills-and-censoring-when-dex-liquidity-disappears-between) on estimating fills when liquidity can disappear between snapshots. This notebook bounds the share of orders that fail to fill in full at their snapshot limit, not exit prices or losses. If the snapshot or arrival fails the replay checks, the outcome is unknown. A disagreement with a reference best bid or ask at the poll or arrival also makes the outcome unknown. The lower bound counts every unknown as a full fill. The upper bound counts each as less than a full fill.

## Results

Each size and poll interval has 28,800 simulated orders: 14,400 buys and 14,400 sells. Scenarios share decision times and book observations. The table uses only verified orders: 28,310 per size for fresh snapshots, 28,306 for 1-second polling, 28,274 for 5 seconds and 28,114 for 30 seconds.

| Snapshot | $100k not filled in full | $500k not filled in full | $2m not filled in full |
| --- | ---: | ---: | ---: |
| Fresh, 250 ms latency | 20.7% | 26.6% | 32.2% |
| Polled every 1 s | 28.6% | 34.8% | 40.7% |
| Polled every 5 s | 41.1% | 44.3% | 46.7% |
| Polled every 30 s | 48.0% | 49.3% | 48.3% |

- Among the 130,236 verified orders that did not fill in full, **the median fill was 4.23% of the requested BTC.** For $100k orders that fell short with 5-second polling, the median was 0%.
- **Depth also increased.** In 175,239 of 339,012 verified scenarios (51.7%), more BTC was available within the limit at arrival than on the snapshot. This did not change the simulated fill. The snapshot already showed enough BTC to fill the order.
- **Observed trades could cover at most 12.1% of the aggregate shortfall** across verified orders, valued at each order's limit. The data do not identify what caused the rest.
- **The largest difference between either bound and the verified rate was 1.35 percentage points** across the pooled results. For $500k orders polled every 30 seconds, the range is 48.1% to 50.5% not filled in full. Every row's range is in `summary.json`.

<img alt="Simulated $500,000 BTC buy. The 14:18:50 UTC snapshot showed 12.83603 BTC at or below $45,367. The decision was at 14:18:53.500 and arrival at 14:18:53.750. No BTC was available within the limit at arrival." src="example_episode.png" width="560">

Of the 12,528 verified $500,000 orders that fell short with 5-second polling, 12,508 had no flagged interval from the poll through the next 5 seconds, including arrival. The second chart shows the largest shortfall in that group, valued at the order's limit. Ties go to the earliest decision, then the buy. This buy requested 11.02864 BTC. The snapshot showed 12.83603 BTC within the limit. None was available at arrival.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/order-book-snapshot-fills
python -m pip install -r requirements.txt
cp .env.example .env   # add OXARCHIVE_API_KEY; free key: https://0xarchive.io/signup
jupyter notebook snapshot_fills.ipynb
```

The parameters cell sets the hour (`START`, default 14:00 UTC yesterday, and `HOURS = 1`), the poll intervals (`DELTAS`), the order sizes (`SIZES_USD`) and the latency (`LATENCY_MS`). To reproduce the published hour, set `START = "2026-12-15T14:00:00Z"` and `HOURS = 1` before running all cells. With all 2,279 pages in `data/cache`, the repeat run made no API requests. A fresh checkout has no cache. Missing pages require API access. The tests run with `python -m pytest`.

Each successful run saves `summary.json`, `overstatement_by_interval.png` and, if eligible, `example_episode.png` in a new folder under `data/runs/`. The notebook prints the path. `data/current.json` points to the last successful run. Reruns leave the published copies in the example directory unchanged.

Full-depth L2 checkpoints for Hyperliquid BTC start April 1, 2026 at 01:09 UTC. Free includes every route used here. Free keys read the most recent 30 days, measured to the second. After an account's first 30 days they cannot read today. On Free, leave more than two minutes plus the expected download time between the rolling 30-day cutoff and `START`. The notebook fetches the earlier L4 snapshot after downloading the level changes. Both the study and the last arrival must end at least two minutes before midnight UTC at the start of today. Build and above read the full retained archive ([pricing](https://0xarchive.io/pricing)).

## How it works

1. **Rebuild the book at every block.** Start from the last L2 checkpoint at or before the hour. The checkpoints returned the nearest 1,000 levels per side. Add deeper levels from L4 at the same time. Apply changes after each checkpoint through the next, including its timestamp. Each change replaces the size at a price. Size 0 removes it. Compare every returned price, size and order count, plus each side's level count and total BTC. After a match, replace the returned levels and keep the replayed tail. After a failed interval, rebuild from the next checkpoint and L4. The checks do not verify every deeper level individually.
2. **Take snapshots.** For a poll interval of 5 seconds, the snapshot at any decision is the book at the most recent multiple of 5 seconds UTC. The time from poll to arrival includes the age of the snapshot at the decision plus 250 ms of latency. "Fresh" means the snapshot is the book at the decision itself.
3. **Simulate an order.** Size it in BTC at the snapshot's midpoint. Its limit is the worst price it would need to fill on the snapshot. It arrives 250 ms after the decision. Its fill is the smaller of the requested BTC and the reconstructed depth at that price or better. If a valid snapshot is too thin to set a limit, count the order separately and exclude it from the rates and bounds.
4. **Mark what cannot be verified.** Flag checkpoint intervals for a mismatch, duplicate or out-of-order changes, multiple changed blocks at a checkpoint timestamp or a gap over 2 seconds. Each flagged interval includes its start but excludes its end. Check only the poll and arrival for the fill test. A flagged time, empty side or locked or crossed book at either point makes the outcome unknown.

## Checks on the data

- The replay ran from 13:59:04.496 to 15:00:05.061 UTC. Of 61 checkpoint comparisons, 60 matched the returned levels, level counts and total sizes. One bid and two asks differed at the failed comparison. The flagged interval was [14:32:04.490, 14:33:05.287) UTC, or 1.69% of the hour.
- The replay's best bid and ask prices matched all 7,397 reference observations: 7,200 from the node and 197 from the venue. Of these, 7,272 fell outside the flagged interval. This check does not compare sizes or deeper levels.
- The longest gap between blocks with changes was 370 ms.
- From just after 14:00:00 through 15:00:00 UTC inclusive, 95,884 fill records paired into 47,942 distinct trade IDs. Each pair had a buyer and a seller with the same time, price and size, and exactly one taker. This check cannot detect missing trades.

## What it costs

The published run fetched 2,279 pages from an empty cache, about 2,379 credits: 2,248 for the 2,247,528 level changes between the first and last checkpoints, 96 for trades, 26 for two L4 snapshots, 8 for reference snapshots and 1 for checkpoints. Costs depend on the pages and rows returned. See [credits](https://docs.0xarchive.io/credits). The [Free plan](https://docs.0xarchive.io/free-tier) includes 50,000 credits a month.

`BUDGET` defaults to 2,500 estimated credits. Before each lookup the notebook checks the running empty-cache estimate, including cached pages. A page can take the estimate above the target. The notebook then stops before the next lookup and keeps the cached pages. The target does not cap billed credits.

## Notes on the data

- These are what-if orders. They ignore fees, lot sizes, their own impact on the book and ordering within a block. An order fills at the state of the book after the last block at or before its arrival.
- The replay covered 44,364 blocks with recorded changes over 3,660.565 seconds. These results apply only to this window of Hyperliquid BTC. To test other settings, use positive whole hours, nonnegative integer latency in milliseconds and unique positive integer poll intervals and sizes. Align `START` to every poll interval. Use up to three sizes. Keep 5 seconds and $500,000 for the example chart. Other markets or venues require code changes.
- Count each observed trade ID once per scenario, strictly after the poll through arrival. The `crossed` flag identifies the taker. For buys, count buyer-initiated trades at or below the limit. For sells, count seller-initiated trades at or above it. Cap qualifying BTC at each order's missing BTC. Multiply both by the limit and divide the USD totals. The ratio was 12.1% overall and ranged from 2.0% to 45.4% across the pooled groups. Overlapping scenarios can reuse trades. These totals are not realized volume or losses.

## More

- [Hyperliquid slippage guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-slippage)
- [Lighter order book history](../lighter-order-book-history/): depth near mid by UTC hour
- [L4 book at a chosen time](../l4-book-at-a-chosen-time/): the order book at one moment, order by order
- To fill a strategy's orders against stored books, see [hyperliquid-backtest](https://github.com/0xArchiveIO/0xarchive-quant/tree/main/examples/hyperliquid-backtest)
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages local.
