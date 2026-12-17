# How many order book levels do you need to reach 450 bps?

This notebook counts how many distinct bid and ask prices it takes to reach 100, 150 and 450 basis points from mid on BTC, ETH, TAO and CASHCAT, on Hyperliquid and Lighter. Over 80,374 order book checkpoints from December 10 to 16, 2026 (UTC), the first 50 levels missed 450 bps on at least one side in more than half the checkpoints in 7 of 8 markets. On Hyperliquid BTC, the first 50 levels reached a median of 10.6 bps; reaching 450 bps on both sides took a median of 1,893.5 levels in a sample of 28 L4 books.

<img alt="Price levels needed to reach 100, 150 and 450 bps from mid on both sides, median per checkpoint, December 10 to 16, 2026 UTC. At 450 bps: Hyperliquid BTC unknown past the 1,000 L2 levels returned, 1,893.5 in a 28-book L4 sample; Lighter BTC 968; ETH 600 on Hyperliquid and 421 on Lighter; TAO 190 and 53; CASHCAT 104 and 31" src="levels_needed.png" width="560">

In [proerror77/monday-foundry-solution#57](https://github.com/proerror77/monday-foundry-solution/pull/57), a Bybit pipeline moved 36 symbols from 50-level to 200-level books after the first 50 levels reached only 115 to 143 bps on two mid-caps. This notebook measures the same question on Hyperliquid and Lighter, from the archive, before you choose a depth.

## Levels needed on both sides

At each checkpoint the notebook takes the larger of the bid and ask counts, then reports the median over the week:

| Market | 100 bps | 150 bps | 450 bps |
|---|---:|---:|---:|
| BTC, Hyperliquid | 439 | 652 | unknown in L2; 1,893.5 in L4 sample |
| BTC, Lighter | 462 | 554 | 968 |
| ETH, Hyperliquid | 143 | 210 | 600 |
| ETH, Lighter | 216 | 252 | 421 |
| TAO, Hyperliquid | 91 | 113 | 190 |
| TAO, Lighter | 40 | 46 | 53 |
| CASHCAT, Hyperliquid | 47 | 56 | 104 |
| CASHCAT, Lighter | 10 | 12 | 31 |

Mid is the average of the best bid and best ask. Counting from level 1, a side reaches a band at the first bid at or below mid × (1 − bps/10,000), or the first ask at or above mid × (1 + bps/10,000). A level is one distinct price with resting size. The 95th percentiles, maximums and each side on its own are in `summary.json`.

The first 50 levels reached 450 bps on both sides at every checkpoint only on Lighter CASHCAT. On Lighter TAO they missed on at least one side at 8,129 of 9,985 valid checkpoints (81.4%); on the other six markets, at every valid checkpoint.

## How far up to 20, up to 50 and all returned levels reach

<img alt="Lower of the bid and ask median distances from mid, December 10 to 16, 2026 UTC. Up to 20 levels: 1.1 bps on Lighter BTC to 296 bps on Lighter CASHCAT. Up to 50 levels: 1.8 bps on Lighter BTC, 10.6 on Hyperliquid BTC, 401 on Lighter TAO and 1,642 on Lighter CASHCAT. All returned levels passed 500 bps everywhere except Hyperliquid BTC at 237.6 bps. Both sides of all 28 Hyperliquid BTC L4 books passed 500 bps" src="depth_reach.png" width="560">

For each side of an L2 checkpoint, the notebook uses up to 20 prices, up to 50 prices or all returned prices; if fewer are available, reach is measured to the last one. These views are slices of the same checkpoint, not separate live feeds. For each side, band and view, a checkpoint is counted as one of:

- **Reached:** a price in the view is at or beyond the band.
- **Short:** the view misses the band and leaves out levels the checkpoint returned.
- **Book ended:** the view misses the band and holds every level the venue reported for that side.
- **Unknown:** the view misses the band and holds every level returned, but the venue reported more, or reported no total. Missing depth is never counted as zero.

## Why Hyperliquid BTC is unknown in L2

Hyperliquid [L2 history](https://docs.0xarchive.io/rest-api/order-books) is built from L4 order data and starts April 1, 2026 at 01:09 UTC. The API describes it as full checkpoint depth. In this window, each side returned the smaller of 1,000 levels and the side's reported level count. That cut BTC (median reported 11,458.5 bid and 14,239 ask levels) and ETH (4,226 and 5,615); TAO and CASHCAT came back whole. ETH's first 1,000 levels still passed 450 bps at every checkpoint. BTC's did not, so its 450 bps cell is unknown in L2 at all 10,070 checkpoints.

For BTC the notebook also reads the [L4 order book](https://0xarchive.io/data-types/l4-order-books) at the first valid checkpoint in each six-hour UTC interval, 28 in all, and groups resting orders by price on each side. Every one matched its L2 checkpoint on time, best prices, reported level counts and the first 1,000 prices, and every one reached 450 bps on both sides: median 1,893.5 levels, maximum 1,992. That is a sample of 28 books, not every checkpoint.

## The data

- **Hyperliquid:** L2 checkpoints about once a minute, each with the side's reported level count.
- **Lighter:** L2 checkpoints from `granularity=checkpoint`, nominally one a minute, with every level the route returned. Lighter reports no total level count, so reaching a band does not prove the book was complete.
- **Markets:** BTC and ETH, plus TAO and CASHCAT, ranks 20 and 40 among exact symbol matches between active Hyperliquid core and Lighter perps, by Hyperliquid 24-hour notional observed at 16:05 UTC on December 17, 2026, after the study week. The ranking is saved in `selection.json`, and reruns keep these four.
- **Checkpoints:** each valid returned checkpoint counts once per market and venue; venues are not paired and gaps are not filled. Every market had data in all 168 UTC hours, though some minutes had none and others several. Checkpoints inside a gap the API flags are dropped (one per Lighter market here), and so are empty, crossed or locked books (none).

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/order-book-depth-coverage
python -m pip install -r requirements.txt   # Python 3.10+
test -e .env || cp .env.example .env         # then set OXARCHIVE_API_KEY; free key: https://0xarchive.io/signup
jupyter notebook order_book_depth_coverage.ipynb
```

Run all cells. The notebook reads the seven whole UTC days before today; to request the published week, set `START, END = oxa.window(days=7, end="2026-12-17")`. It writes `data/summary.json`, `data/levels_needed.png` and `data/depth_reach.png`; the copies next to this README are the published results. Set `OFFLINE = True` to read only `data/cache` and stop on a missing page.

## What it costs

From an empty cache, the published week took 594 requests: 566 L2 checkpoint pages and 28 BTC L4 books. Estimated cost was 949 credits, 566 for L2 and 383 for L4: L2 history costs 1 credit per 1,000 rows and L4 1 per 5,000 orders, rounded up per request with a minimum of 1 ([credits](https://docs.0xarchive.io/credits)). Full-depth books are large: the run received about 750 MB and took about 11 minutes. Rerunning with a complete cache made no requests.

The Free plan includes 50,000 credits a month. Free keys read the most recent 30 days, measured to the second, including the 1 ms the notebook reads before its start, and after an account's first 30 days they cannot read today. Build and above read the full retained archive.

## Notes

- This measures where returned levels sit, not what an order could fill. A level far from mid can hold a small resting order.
- Each statistic covers the levels returned by these requests on these dates.

## More

- [Snapshot Fills](../order-book-snapshot-fills/): how often a snapshot shows more than an order could fill
- [Lighter Order Book History](../lighter-order-book-history/): depth within 10, 25 and 50 bps by hour
- [Order book routes](https://docs.0xarchive.io/rest-api/order-books) and [API reference](https://docs.0xarchive.io)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages local.
