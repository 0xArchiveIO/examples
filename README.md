<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/readme/hero-dark.png">
  <img alt="0xArchive examples: notebooks that chart the market. Thirty API projects on Hyperliquid and Lighter data: candles, funding, books, liquidations, HIP-3, HIP-4. Real output from the liquidation heatmap, funding scanner, HIP-3 dashboard and Lighter live stream notebooks." src="assets/readme/hero-light.png" width="800">
</picture>

<img alt="Repository baseline: Python 3.10+" src="https://img.shields.io/badge/python_baseline-3.10+-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="notebooks: Jupyter" src="https://img.shields.io/badge/notebooks-Jupyter-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-21C55E?style=flat-square&labelColor=3a3a37"> <img alt="data: Hyperliquid · Lighter" src="https://img.shields.io/badge/data-Hyperliquid_·_Lighter-21C55E?style=flat-square&labelColor=3a3a37">

[Start here](#start-here) · [Projects](#projects) · [Next paths](#choose-your-next-path) · [Docs](https://docs.0xarchive.io)

</div>

Export candles and trades as CSV, compare hourly funding across Hyperliquid and Lighter, and measure historical order book depth. The thirty API projects include nine Jupyter notebooks, twenty command-line scripts and a webhook dashboard. Some examples run on a free data sample. Python 3.10 is the repository baseline. Check each project’s README for its minimum version, run instructions and outputs. Run one as it is, check the output against what you expect, then adapt it into your own pipeline.

## Start Here

Run [BSE on a Real BTC Day](bse-real-btc-day/), [AlphaPilot Turtle](alphapilot-turtle/), [Order Book Features](orderbook-features/), [Order Book Replay Book](hyperliquid-order-book-replay-book/), [Crypto Anomaly Detection](crypto-anomaly-detection/) or [Declustering with pyextremes](pyextremes-declustering/) without an account. For the API projects:

1. Create an account at [0xArchive signup](https://www.0xarchive.io/signup).
2. Copy an API key from the dashboard.
3. Choose the project that matches the dataset you want to inspect.
4. Run it once as it is before adapting it into a pipeline.

For LumiBot, set `OXARCHIVE_API_KEY` before starting Jupyter. Other API notebooks read the key from a `.env` file in their folder (`test -e .env || cp .env.example .env`, then add `OXARCHIVE_API_KEY=0xa_your_api_key`). The command-line scripts read it from the environment:

```bash
export OXARCHIVE_API_KEY=0xa_your_api_key
```

## Projects

| Project | Dataset | Venue scope | Tier | First output |
| --- | --- | --- | --- | --- |
| [Liquidation Heatmap](liquidation-heatmap/) | Liquidation events and price context | Hyperliquid | Any tier; Free covers the most recent 30 days | Heatmap and scatter views of BTC liquidation clusters |
| [Funding Rate Scanner](funding-rate-scanner/) | Funding rates and spread calculations | Hyperliquid and Lighter | Any tier; Free covers the most recent 30 days | Cross-venue funding chart, spread bands, and carry view |
| [HIP-3 Asset Dashboard](hip3-asset-dashboard/) | Funding, open interest, trades | Hyperliquid HIP-3 | Any tier; Free covers the most recent 30 days | Dashboard for builder-perp price, flow, and derivatives context |
| [Lighter Live Stream](lighter-live-stream/) | Live order books and trades over WebSocket | Lighter | Live: Free for an account's first 30 days, then Build; each live message is metered | Top-of-book, spread, depth, and taker-flow views from a short live capture |
| [Webhook Dashboard](webhook-dashboard/) | Webhook deliveries: liquidations, venue health, watched wallets | Hyperliquid and Lighter | Build or higher (webhook delivery starts on Build) | Live dashboard fed by signed webhook deliveries |
| [Daily Volume by Market](daily-volume-by-market/) | Daily candles, one series per market | Hyperliquid perps, HIP-3 and Lighter | Any tier; Free covers the most recent 30 days | USD volume per market and day as CSV, ranked, with the markets inside a volume range |
| [Candles to CSV](hyperliquid-candles-to-csv/) | OHLCV candles, 1m to 1w | Hyperliquid, HIP-3 and Lighter | Any tier; Free covers the most recent 30 days | Candle CSV and chart for the selected window; for 1m candles, a list of minutes with no candle |
| [LumiBot BTC Backtest](lumibot-btc-perpetuals/) | Hourly BTC perpetual candles | Hyperliquid and Lighter | Free key for the last seven complete UTC days | One strategy, two equity curves |
| [Lighter Trades History](lighter-trades-history/) | Trades | Lighter and Lighter on Robinhood Chain | Any tier; Free covers the most recent 30 days | Every trade as CSV, taker buy and sell volume, VWAP |
| [Hyperliquid History for Passivbot](passivbot-hyperliquid-history/) | One-minute candles | Hyperliquid | Build or higher for the included strategies; Free covers the most recent 30 days | Files Passivbot reads for a backtest, and a config that points one of its example strategies at them |
| [Hyperliquid History for Freqtrade](freqtrade-hyperliquid-history/) | Candles from 1 minute to 1 day from 0xArchive; settled funding from Hyperliquid | Hyperliquid | Any tier; Free covers the most recent 30 days | Candle and funding files Freqtrade reads for a backtest, and a config that runs its sample strategy on them |
| [Hyperliquid Perps in Vibe-Trading](vibe-trading-hyperliquid/) | Hourly candles and mark prices from 0xArchive; settled funding from Hyperliquid | Hyperliquid | Any tier; Free covers the most recent 30 days; needs a source copy of Vibe-Trading | A backtest on settled hourly funding rates, and ten coins' funding beside Vibe-Trading's default |
| [Load Trades into NautilusTrader](nautilus-hyperliquid-trades/) | Trades | Hyperliquid | Any tier; Free covers the most recent 30 days; Python 3.13 to 3.15 | A NautilusTrader catalog with one full UTC day of trades, replayed in a backtest |
| [Second Bars from Trades](trades-to-second-bars/) | Trades | Hyperliquid and Lighter | Any tier; Free covers the most recent 30 days | 1s, 5s and 15s OHLCV bars, with seconds that had no trade marked empty |
| [L4 Book at a Chosen Time](l4-book-at-a-chosen-time/) | L4 orders with wallets | Hyperliquid and HIP-3 | Any tier; Free covers the most recent 30 days | The order book at a moment, by price level and by wallet |
| [WebSocket Live and Replay](websocket-live-and-replay/) | Live trades and replay | Hyperliquid and Lighter | Live: Free for an account's first 30 days, then Build. Replay: Free for the most recent 30 days | A live stream or a replayed window on one socket |
| [Perps Dashboard Cold Start](perps-dashboard-cold-start/) | Hourly means of funding observations and open interest | Hyperliquid and Lighter | Any tier for the default window; Python 3.11+ | SQLite history for BTC, ETH and SOL, missing hours and a day-one comparison chart |
| [Funding Rate History](hyperliquid-funding-rate-history/) | Funding rates and open interest | Hyperliquid | Any tier; Free covers the most recent 30 days | Average funding ranked across 25 perps, a daily heatmap, BTC funding against open interest |
| [Funding Spreads, Hyperliquid vs Lighter](hyperliquid-lighter-funding-arbitrage/) | Settled funding rates from the venues; candles, prices and order books from 0xArchive | Hyperliquid and Lighter | Any tier; Free covers the most recent 30 days | Funding spread per market after fees, order book cost and price gap, at three position sizes |
| [Price Gaps, Hyperliquid vs Lighter](perp-spread-lifetime/) | Order books on both venues, one per second | Hyperliquid and Lighter | Any tier; Free covers the most recent 30 days; Python 3.11+ | How often prices cross at $1,000, $10,000 and $100,000 a side, what is left after fees, and how many seconds gaps last |
| [Lighter Order Book History](lighter-order-book-history/) | Historical L2 books | Lighter | Any tier; Free covers the most recent 30 days | Depth within 10, 25 and 50 bps of mid and quoted spread, by UTC hour |
| [L4 Wallet Concentration](hyperliquid-l4-order-book/) | L4 orders with wallets | Hyperliquid | Any tier; Free covers the most recent 30 days | Share of near-mid size from the ten largest wallets, snapshot by snapshot |
| [Liquidation Data and Cascades](hyperliquid-liquidation-data/) | Liquidation fills and candles | Hyperliquid | Any tier; Free covers the most recent 30 days | Daily long and short liquidation notional, cascades and the price move around them |
| [HIP-3 Trading Hours](hip3-market-data/) | HIP-3 candles | Hyperliquid HIP-3 | Any tier; Free covers the most recent 30 days | Volume by hour of week and weekend moves for stock and index perps |
| [Hyperliquid Archive Gap Export](hyperliquid-archive-recovery/) | Asset contexts and L2 books | Hyperliquid | Any tier; Free covers the most recent 30 days | `asset_ctxs` CSVs and `l2Book` snapshots for the days missing from Hyperliquid's public archive, with a coverage chart |
| [HIP-4 Outcome Prices](hip4-outcome-prices/) | Outcome candles and settlements | Hyperliquid HIP-4 | Any tier; Free covers the most recent 30 days | How well outcome prices predicted settlement, as Brier scores and a calibration chart |
| [Snapshot Fills](order-book-snapshot-fills/) | Full-depth L2 checkpoints and diffs, L4, trades | Hyperliquid | Any tier; Free covers the most recent 30 days | How often an order sent on a snapshot fills less than the snapshot showed, by poll interval |
| [BTC Flow and Funding](hyperliquid-btc-flow-and-funding/) | 5-minute taker flow, candles, funding | Hyperliquid | Any tier; Free covers the most recent 30 days; full history from March 2025 needs Build or higher | 5-minute taker buy and sell volume and hourly funding as two aligned CSVs |
| [Order Book Depth Coverage](order-book-depth-coverage/) | L2 checkpoints on both venues; Hyperliquid BTC L4 sample | Hyperliquid and Lighter | Any tier for the default seven whole UTC days | Price levels needed to reach 100, 150 and 450 bps from mid on both sides, and how far up to 20, up to 50 and all returned levels reach |
| [Trade Identity](hyperliquid-trade-identity/) | Hyperliquid fill rows | Hyperliquid | Free: most recent 30 days. Build and above: full retained archive | Trade counts and base-asset volume by trade ID, by matched pairs and by matched pairs with different order IDs |
| [Order Book Features](orderbook-features/) | Top 10 levels per side | Hyperliquid, including HIP-3, and Lighter | Free sample, no API key | One Parquet table of midprices, spreads, depth and imbalance |
| [BSE on a Real BTC Day](bse-real-btc-day/) | BTC candles | Hyperliquid and Lighter | Free sample, no API key | Five-minute BTC closes and simulated BSE trade prices |
| [AlphaPilot Turtle](alphapilot-turtle/) | BTC minute candles rolled into complete hours | Hyperliquid | Free sample, no API key | Daily equity and trading costs |
| [Order Book Replay Book](hyperliquid-order-book-replay-book/) | One hour of L4 snapshots and order changes, top 10 levels | Hyperliquid | Free sample, no API key | A Jupyter Book that rebuilds BTC's book order by order and matches the next snapshot on all 60,922 orders |
| [Crypto Anomaly Detection](crypto-anomaly-detection/) | One-minute BTC candles | Hyperliquid and Lighter | Free sample, no API key; Python 3.11+ | How many planted price moves PySAD catches on each exchange alone, and on the gap between their one-minute returns |
| [Declustering with pyextremes](pyextremes-declustering/) | BTC liquidation fills per minute | Hyperliquid | Free sample, no API key; Python 3.11+ | How many peaks are left as the declustering window grows from 1 minute to 24 hours, with and without de-trending |

To simulate BTC orders against stored 20-level Hyperliquid L2 books, see [hyperliquid-backtest](https://github.com/0xArchiveIO/0xarchive-quant/tree/main/examples/hyperliquid-backtest) in the 0xarchive-quant repo.

## Liquidation Heatmap

<img alt="BTC liquidation events, longs in red and shorts in green, over price" src="assets/readme/liquidation-heatmap.png" width="800">

```bash
cd liquidation-heatmap
pip install -r requirements.txt
test -e .env || cp .env.example .env
jupyter notebook liquidation_heatmap.ipynb
```

Outputs:

- Price-vs-time liquidation heatmap
- Long/short liquidation scatter plot
- Time-of-day and day-of-week views
- Size distribution and P99 cascade detection

## Funding Rate Scanner

<img alt="BTC annualized funding on Hyperliquid and Lighter over 7 days, with the spread below" src="assets/readme/funding-rate-scanner.png" width="800">

```bash
cd funding-rate-scanner
pip install -r requirements.txt
test -e .env || cp .env.example .env
jupyter notebook funding_rate_scanner.ipynb
```

Outputs:

- Hyperliquid vs Lighter funding comparison
- Funding spread with two-standard-deviation bands
- Annualized carry view
- Opportunity window and distribution summaries

## HIP-3 Asset Dashboard

<img alt="xyz:NVDA price, volume and open interest over 29 days" src="assets/readme/hip3-asset-dashboard.png" width="800">

```bash
cd hip3-asset-dashboard
pip install -r requirements.txt
test -e .env || cp .env.example .env
jupyter notebook hip3_asset_dashboard.ipynb
```

Outputs:

- Hyperliquid HIP-3 funding, open interest, and trade-flow views
- Funding distribution and annualized APR view
- Volume, fill-count, and trade-size summaries
- Price, volume, and open-interest overlays

## Lighter Live Stream

<img alt="Lighter BTC top of book, spread and depth from a 60-second live capture" src="assets/readme/lighter-live-stream.png" width="800">

```bash
cd lighter-live-stream
pip install -r requirements.txt
test -e .env || cp .env.example .env
jupyter notebook lighter_live_stream.ipynb
```

Streams `lighter_orderbook` (with `interval_ms`) and `lighter_trades` from `wss://api.0xarchive.io/ws` for a short window (60 seconds by default), using the raw WebSocket protocol.

Outputs:

- Best bid, best ask, and mid from live top-20 books
- Quoted spread in basis points and top-20 size on each side
- Taker buy and sell volume, counting each trade once by `tid`
- Capture summary with book, trade, and volume totals

## Webhook Dashboard

A dependency-free Node receiver plus a live page. It verifies the `0xa-signature` header over the raw body (both secrets are accepted during a rotation), acknowledges before doing any work, deduplicates on the event id, and streams events to the browser over server-sent events.

```bash
cd webhook-dashboard
WEBHOOK_SECRET=whsec_... node server.js
```

Outputs:

- Live event tape with per-type counts and deliveries per minute
- Block-to-server latency split at `observed_at`, and the `late` flag on catch-up deliveries

## Hyperliquid Archive Gap Export

Exports Hyperliquid core perp data from the 0xArchive API for the days after the public archive's last reported data day: CSVs with the 12 `asset_ctxs` columns and L2 book snapshots with up to 20 levels per side. For December 3 to December 12, 2026, the BTC book, combining Hyperliquid book messages and snapshots from 0xArchive's node, has a snapshot in every minute, with 34 gaps longer than 1.5 seconds.

<img alt="Minutes with data per UTC day, December 3 to December 12, 2026. Contexts for six perps have rows in every minute except 2 minutes on each of December 5 and December 12; the BTC book has rows in every minute" src="hyperliquid-archive-recovery/coverage.png" width="400">

```bash
cd hyperliquid-archive-recovery
pip install -r requirements.txt
test -e .env || cp .env.example .env   # add OXARCHIVE_API_KEY
jupyter notebook recover_hyperliquid_archive_days.ipynb
```

Outputs:

- One `asset_ctxs`-style CSV per day and one JSONL of BTC book snapshots per day
- Coverage chart in `data/coverage.png`; daily coverage, missing context intervals and book gap statistics in `data/summary.json`

## Snapshot Fills

Replays one hour of the full Hyperliquid BTC book block by block and sends what-if orders at the depth each snapshot showed. On December 15, 2026, 14:00 to 15:00 UTC, 26.6% of $500,000 orders would have filled less than a fresh snapshot showed after 250 ms of latency, and 49.3% on a 30-second poll.

<img alt="Share of what-if orders that filled less than the snapshot showed, by poll interval, Hyperliquid BTC, December 15, 2026: 26.6% of $500k orders with a fresh snapshot, 49.3% on a 30-second poll" src="order-book-snapshot-fills/overstatement_by_interval.png" width="400">

```bash
cd order-book-snapshot-fills
pip install -r requirements.txt
test -e .env || cp .env.example .env   # add OXARCHIVE_API_KEY
jupyter notebook snapshot_fills.ipynb
```

Outputs:

- Share of orders filled short by poll interval and order size, with ranges for moments the replay could not verify
- The worst case in the hour, and how much of the missing size other traders' orders could account for


## Order Book Depth Coverage

Counts how many distinct prices it takes to reach 100, 150 and 450 bps from mid on both sides of archived books for BTC, ETH, TAO and CASHCAT on Hyperliquid and Lighter. From December 10 to 16, 2026 (UTC), the first 50 levels missed 450 bps on at least one side in more than half the checkpoints in 7 of 8 markets. Hyperliquid BTC is unknown at 450 bps in its 1,000 returned L2 levels; a 28-book L4 sample needed a median of 1,893.5.

<img alt="Price levels needed to reach 100, 150 and 450 bps from mid on both sides, median per checkpoint, December 10 to 16, 2026 UTC. At 450 bps: Hyperliquid BTC unknown past the 1,000 L2 levels returned, 1,893.5 in a 28-book L4 sample; Lighter BTC 968; ETH 600 on Hyperliquid and 421 on Lighter; TAO 190 and 53; CASHCAT 104 and 31" src="order-book-depth-coverage/levels_needed.png" width="400">

```bash
cd order-book-depth-coverage
pip install -r requirements.txt
test -e .env || cp .env.example .env   # add OXARCHIVE_API_KEY
jupyter notebook order_book_depth_coverage.ipynb
```

Outputs:

- Levels needed per market and band on both sides, with medians, 95th percentiles and maximums
- Reach using up to 20, up to 50 and all returned levels per side, with counts of Reached, Short, Book ended and Unknown

## Trade Identity

Compares trade counts and base-asset volume from Hyperliquid BTC and ETH fills, counted by trade ID, by matched pairs, and by matched pairs with different order IDs. On December 20, 2026 (UTC), counting by trade ID and by matched pairs both gave 479,761 trades. Requiring different order IDs excluded 352.45374 BTC and 4,309.9287 ETH: two liquidation trades whose two rows share an order ID. Hyperliquid reports both maker fills as backstop liquidations.

<img alt="Hourly Hyperliquid BTC and ETH volume on December 20, 2026 UTC. Trade-ID and matched-pair volumes agree in every hour. Requiring different order IDs excludes 352.45 BTC and 4,309.93 ETH during the hour starting at 14:00 UTC" src="hyperliquid-trade-identity/volume.png" width="400">

```bash
cd hyperliquid-trade-identity
python -m pip install -r requirements.txt
test -e .env || cp .env.example .env   # add OXARCHIVE_API_KEY
python -m notebook hyperliquid_trade_identity.ipynb
```

Outputs:

- Hourly and daily trade counts and base-asset volume by market and counting rule
- Pass, fail and unverifiable counts for each check, with its unit and limits

## BSE on a Real BTC Day

[Run Dave Cliff's Bristol Stock Exchange](bse-real-btc-day/) with five-minute BTC closes from Hyperliquid or Lighter. Save [BSE.py](https://raw.githubusercontent.com/davecliff/BristolStockExchange/6ebc4155440b07c6102c888040899e6a01383f43/BSE.py) in `bse-real-btc-day/` first.

<img alt="Hyperliquid BTC closes and simulated BSE trade prices for November 12, 2026" src="bse-real-btc-day/btc_vs_bse.png" width="400">

```bash
cd bse-real-btc-day
python3 -m pip install -r requirements.txt
python3 make_offset_csv.py
python3 BSE.py offset_BTC_HL_20261112.csv
python3 plot_run.py
```

## Choose Your Next Path

| If you want... | Go here |
| --- | --- |
| A recurring API loop | [SDK docs](https://docs.0xarchive.io/sdks) |
| Live streams or historical replay | [WebSocket docs](https://docs.0xarchive.io/websocket) |
| A shell or agent workflow | [CLI docs](https://docs.0xarchive.io/cli) |
| Claude Code, ChatGPT Codex, or other coding-agent context | [AI Clients](https://docs.0xarchive.io/ai-clients) |
| File-based historical pulls | [Data Catalog](https://www.0xarchive.io/data) |
| Route, schema, and auth details | [Quick Start](https://docs.0xarchive.io/quickstart), [OpenAPI](https://www.0xarchive.io/openapi.json), [llms.txt](https://www.0xarchive.io/llms.txt) |

## Links

- [API Docs](https://docs.0xarchive.io)
- [Python SDK](https://pypi.org/project/oxarchive/)
- [TypeScript SDK](https://npmjs.com/package/@0xarchive/sdk)
- [Rust SDK](https://crates.io/crates/oxarchive)
- [CLI](https://npmjs.com/package/@0xarchive/cli)
- [MCP Server](https://docs.0xarchive.io/mcp-server)
- [0xArchive agent skills](https://github.com/0xArchiveIO/0xarchive-quant)

## Requirements

- Python 3.10+
- Jupyter Notebook for `.ipynb` files
- An 0xArchive API key except for BSE, AlphaPilot, Order Book Features, the Order Book Replay Book, Crypto Anomaly Detection and Declustering with pyextremes

No notebook should require secrets in source control. Keep API keys in local `.env` files only.
