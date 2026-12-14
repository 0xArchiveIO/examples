# Hyperliquid archive gap: export asset_ctxs and L2 books for the missing days

On December 13, 2026, [hyperliquid-dex/node#192](https://github.com/hyperliquid-dex/node/issues/192) reported that Hyperliquid's public bucket `s3://hyperliquid-archive` had no new `asset_ctxs` or `market_data` files since December 4, with December 2 as the latest data day. This notebook exports those days for Hyperliquid core perps from the [0xArchive Hyperliquid historical data API](https://0xarchive.io/resources/market-data-guides/hyperliquid-historical-data): one CSV per day with the 12 `asset_ctxs` columns, and L2 book snapshots with up to 20 levels per side as JSONL. The rows come from 0xArchive's API in the archive's layout; they are not the original files.

<img alt="Minutes with data per UTC day, December 3 to December 12, 2026. Contexts for BTC, ETH, SOL, HYPE, XRP and DOGE have rows in all 1,440 minutes on eight days and 1,438 minutes on December 5 and December 12. The BTC book has rows in all 1,440 minutes on every day." src="coverage.png" width="560">

For December 3 through December 12 (UTC), context rows for BTC, ETH, SOL, HYPE, XRP and DOGE cover every minute except 08:40 and 08:41 on December 5 and 08:04 and 08:05 on December 12. The trade API returned no trades for those six markets in those minutes. The BTC book, combining Hyperliquid book messages and snapshots from 0xArchive's node, has at least one snapshot in each of the 14,400 minutes. It has 34 gaps longer than 1.5 seconds; the longest is 12.4 seconds, and 173.4 seconds for Hyperliquid book messages alone.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-archive-recovery
python -m pip install -r requirements.txt
cp .env.example .env   # add your key; free key: https://0xarchive.io/signup
jupyter notebook recover_hyperliquid_archive_days.ipynb
```

The notebook writes the exports, `coverage.png` and `summary.json` to `data/`. The `coverage.png` and `summary.json` in this folder are the published December 3 to December 12 run. API pages are cached in `data/cache`: the notebook reuses cached pages and requests only missing ones, so changing the dates or markets requests new pages.

## Parameters

Set these in the notebook's first code cell.

- `ARCHIVE_LATEST_DAY`: the last data day in the archive. Default `2026-12-02`, the date reported in issue #192. The export starts the next day.
- `END`: exclusive UTC end. Default 00:00 UTC today, so the window grows by a day each midnight. The published results use `END = date(2026, 12, 13)`. Longer windows cost more credits and can pass `CREDIT_LIMIT`; set `BOOK_DAYS` to cut the book history.
- `COINS`: perps for the contexts CSV. Default `BTC ETH SOL HYPE XRP DOGE`.
- `BOOK_COINS`: perps for L2 book snapshots. Default `BTC`.
- `BOOK_DAYS`: `None` exports the book for the whole window; a number exports only the most recent N days.
- `PLAN`: `"free"` checks the window against the Free limit before any request. Set `"paid"` with a Build or higher key.
- `CREDIT_LIMIT`: stops before the next page past this many credits. Default 2,500.

Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. The first request starts 1 ms before the window, so December 3 leaves the Free window at 23:59:59.999 UTC on January 1, 2027; after that, move `ARCHIVE_LATEST_DAY` forward. Build and above read the full retained archive.

## Output files

- `data/asset_ctxs/<YYYYMMDD>.csv`: `time`, `coin`, `funding`, `open_interest`, `prev_day_px`, `day_ntl_vlm`, `premium`, `oracle_px`, `mark_px`, `mid_px`, `impact_bid_px`, `impact_ask_px`, in the archive's column order. Missing optional values are empty fields.
- `data/market_data/<YYYYMMDD>/l2Book_<COIN>.jsonl`: one snapshot per line with `coin`, `time` (Unix milliseconds), `levels` (bids, then asks) and `source`. Each side has up to 20 levels; each level has decimal strings `px` and `sz` and an integer resting-order count `n`.
- `data/coverage.png`: minutes with data per coin, dataset and UTC day.
- `data/summary.json`: daily coverage, missing context intervals, trade counts in those intervals, book rows by source, gap statistics and credit usage calculated from API pages.

## What it costs

For December 3 through December 12, the empty-cache run cost 2,049 credits by the [documented formula](https://docs.0xarchive.io/credits): 1,797 for the BTC book, 120 for open interest, 120 for funding and 12 for trade checks. Each page costs 1 credit per 1,000 rows, rounded up, with a minimum of 1 credit even for an empty page. The repeat run read all 2,049 pages from `data/cache` and made no API requests. The Free plan includes 50,000 credits a month.

## How the exports differ from the archive files

- Contexts come from [open interest](https://docs.0xarchive.io/rest-api/open-interest) and [funding](https://docs.0xarchive.io/rest-api/funding) history. 0xArchive targets one context row per coin each UTC minute; a minute can hold none or several. The notebook joins the two routes on coin and exact millisecond, then writes `time` to the second. `time` is when 0xArchive recorded the row. `funding` is the rate observed that minute, not an hourly settlement.
- Book rows come from [order book history](https://docs.0xarchive.io/rest-api/order-books). `source` is `venue` for Hyperliquid's own book messages (65,827 BTC rows here) or `node` for snapshots built from 0xArchive's Hyperliquid node on a 500 ms grid (1,727,167 rows). Filter on `source` to keep one series.
- The archive's outer `time`, `ver_num` and `raw` wrapper, including `raw.channel`, are not served. Each JSONL line holds the `l2Book` fields plus `source`.
- Missing minutes are reported, not filled. Nothing is interpolated.

## Checks the notebook runs

Before it writes the CSV and JSONL exports, the notebook checks:

- every row falls inside the requested UTC window;
- every open interest row has a funding row with the same coin and timestamp;
- every book side has at most 20 levels, with prices and sizes that parse as finite decimals;
- pagination is consistent (no further page reported without a new cursor).

If a check fails, it stops and writes no exports.

## More

- [Hyperliquid historical data guide](https://0xarchive.io/resources/market-data-guides/hyperliquid-historical-data)
- [API reference](https://docs.0xarchive.io)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the [0xArchive Data License](https://0xarchive.io/policies/data-license); keep exported files local.
