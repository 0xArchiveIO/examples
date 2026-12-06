# Hyperliquid L4 order book data with wallet addresses

Across 116 BTC perp snapshots from November 7 through December 5, 2026 (UTC), the ten largest wallets in each snapshot held a median 72.47% of resting size within 50 bps of mid on Hyperliquid. This script fetches historical point-in-time L4 order book snapshots, where every resting order carries its wallet address, from the [0xArchive L4 order book API](https://0xarchive.io/data-types/l4-order-books) and measures how much near-mid liquidity the largest wallets hold. By default it takes one snapshot every 6 hours for 29 days.

![Share of BTC resting size within 10 and 50 bps of mid held by the 10 largest wallets on Hyperliquid, every 6 hours, November 7 through December 5, 2026 (UTC): medians 70.90% within 10 bps and 72.47% within 50 bps](output/top10_wallet_share.png)

All 116 snapshots returned a usable two-sided book. Across them, the median order count was 53,974 and the median wallet count was 6,006.5. Within 10 bps of mid, the ten largest wallets held a median 70.90%. Across 115 adjacent pairs of snapshots six hours apart, a median of 8 of the top 10 wallets within 50 bps were still in the top 10. Summed over all snapshots, the 15 largest wallets held 195,760.11 BTC of the 256,877.97 BTC resting within 50 bps, 76.21%.

| Band around mid | Median resting size | Median top-1 share | Median top-5 share | Median top-10 share |
|---|---:|---:|---:|---:|
| ±10 bps | 655.69 BTC | 20.30% | 50.11% | 70.90% |
| ±50 bps | 2,191.98 BTC | 17.11% | 56.41% | 72.47% |

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-l4-order-book
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python l4_liquidity.py
```

It writes per-snapshot metrics to `data/snapshots.csv`, plus three charts and `summary.json` in `output/`. None of these contain wallet addresses. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python l4_liquidity.py --days 7 --every-hours 12
python l4_liquidity.py --symbol ETH --days 3
python l4_liquidity.py --days 7
python l4_liquidity.py --at '2026-12-05 06:00'  # dated; use a time your plan covers
```

- `--symbol`: Hyperliquid core perp. Default `BTC`.
- `--every-hours`: hours between snapshots. Default 6.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. Default: 00:00 UTC today.
- `--at`: fetch one snapshot at a UTC time, `YYYY-MM-DD HH:MM`, and print every order grouped by wallet to your terminal. It writes nothing to `output/`, rejects an empty or future time, and cannot be combined with `--days`, `--every-hours` or `--end`.

The script rejects schedules whose estimate exceeds 2,500 credits, using a reserve of 20 credits per snapshot. This is a local check, not a billing cap. Raise `--every-hours` or cut `--days` to fit.

## What you get

- `output/top10_wallet_share.png`: top-10 wallet share within 10 and 50 bps over time
- `output/wallet_rank_near_mid.png`: the 15 largest wallets by resting size within 50 bps, summed across snapshots and labeled Wallet 1 to Wallet 15
- `output/snapshot_depth_by_price.png`: one snapshot's resting size by price, split into the five largest wallets and everyone else
- `output/summary.json`: counts, exclusions by reason, band shares, top-10 retention, the pooled top-15 share and the depth chart snapshot's totals

![Resting BTC size by price within 50 bps of mid on Hyperliquid at 2026-11-21 12:00 UTC: 2,110.59 BTC in the band, 53.04% of it from the five largest wallets in that band](output/snapshot_depth_by_price.png)

## What it costs

The default run requests 116 API pages, about 1,319 credits from an empty cache. L4 books cost 1 credit per 5,000 order rows, rounded up, with a minimum of 1 credit per request. Snapshots held 44,980 to 62,513 orders each. The Free plan includes 50,000 credits a month. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- The script requests each snapshot by timestamp, omits `depth`, and checks that the returned bid and ask arrays match the declared order counts. A snapshot counts only when its returned time equals the requested time and every price and size is finite and positive. None was excluded in this run.
- The analysis uses wallet address, price and size from each order. Best bid and ask come from order prices, not array order.
- A returned book must name the requested coin; a missing or different coin stops the run.
- An order whose `user_address` is missing, empty or not a 0x-prefixed 40-hex-digit address is left out of every wallet statistic and counted by reason in `orders_without_valid_wallet_by_reason`, never pooled as one wallet. No order was left out in this run.
- Shares rank wallets by combined bid and ask resting size in the selected contract's base units, regardless of how many orders a wallet has. The published run uses BTC.
- Top-10 retention counts only pairs of consecutive usable snapshots where both have at least ten ranked wallets in the band.
- Summed sizes count a long-lived order once per snapshot it appears in. They measure sampled resting liquidity, not trading volume. Six-hour snapshots do not show what happened between them.
- A wallet is an address. It does not identify a person, and two addresses are not proof of two owners.
- Wallet 1 to Wallet 15 are ranks within one report, not stable IDs. Wallet 1 sat within 50 bps in 116 of 116 snapshots, 39,755.07 BTC summed.
- Addresses appear only in the gitignored `data/cache` and in `--at` terminal output.
- History: Hyperliquid L4 coverage begins March 11, 2026. Free keys get the most recent 30 days. [Build and above](https://0xarchive.io/pricing) get the full retained archive.

## More

- [Hyperliquid L4 order book data](https://0xarchive.io/data-types/l4-order-books)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [L4 book at a chosen time](../l4-book-at-a-chosen-time/): one moment's book by price level and by wallet
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
