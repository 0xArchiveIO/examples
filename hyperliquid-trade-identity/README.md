# Check Hyperliquid trade identity before counting volume

0xArchive's Hyperliquid trades come as fill rows, one per side, with both rows of a trade sharing a trade ID. To add up volume you turn the rows back into trades. This notebook does that three ways on a whole day of BTC and ETH fills and compares the results: counting each trade ID once, matching the two rows of each trade, and matching them with different order IDs required.

On December 20, 2026 (UTC), the API returned 959,522 rows. Each of the 479,761 trade IDs had exactly two matching rows, so counting by trade ID and counting matched pairs gave the same 54,431.15252 BTC and 355,326.0681 ETH. Requiring different order IDs excluded two pairs, 352.45374 BTC and 4,309.9287 ETH. In each, both rows carried the same order ID and the liquidation flag, and Hyperliquid reports the maker fill as a backstop liquidation.

<img alt="Hourly Hyperliquid BTC and ETH volume on December 20, 2026 UTC. Trade-ID and matched-pair volumes agree in every hour. Requiring different order IDs excludes 352.45 BTC and 4,309.93 ETH during the hour starting at 14:00 UTC" src="volume.png" width="560">

## The matched-pair rule

After identical rows are counted once, rows are grouped by market, event time and trade ID. A group of two rows counts as one trade when:

- one row is the taker (`crossed` true) and the other the maker;
- their sides are opposite;
- price, size and block time are identical strings, and the block numbers are equal;
- their order IDs differ, or both rows carry the liquidation flag.

A group with one row is unverifiable, and one with more than two rows fails. Neither adds to matched-pair volume. Volume is the sum of one fill size per counted trade, in BTC or ETH, added as exact decimals.

## What it checks

| Check | December 20, 2026 | Result |
|---|---|---|
| Each trade ID has one market, one block and one event time | 479,761 trade IDs | all pass |
| Two rows per trade ID that pass the matched-pair rule | 479,761 trade IDs | all pass |
| The taker's `direction` agrees with its side | 479,761 trades | 479,728 pass; 33 have a direction outside the mapping (31 `Net Child Vaults`, 2 `Liquidated Cross Long`) |
| No repeated rows | 959,522 rows | no repeats of the retained fields |
| Both rows have different order IDs | 479,761 trades | 2 do not, both backstop liquidations |
| All trades in the day were returned | one UTC day | not verifiable: a trade missing both rows leaves nothing to check |
| When each row reached a client | | not verifiable: no receipt times |
| The two rows belong to different accounts | | not checked: the notebook does not compare accounts |
| No block was sent twice | | not verifiable: no retransmission history |
| Rows of one transaction can be grouped | 959,522 rows | not tested: the notebook keeps only a flag for all-zero hashes, which 177,916 rows have |

For each fill the local cache keeps market, side, price, size, event time, block number, block time, event index, trade ID, order ID, `crossed`, `direction` and the liquidation flag. It also stores whether the transaction hash is all zeros and whether a TWAP ID is present.

The direction check reads `Open Long`, `Close Short` and `Short > Long` as buys, and `Open Short`, `Close Long` and `Long > Short` as sells. It compares two fields from the same row, so it catches a reversed side convention when the direction labels are unchanged; it does not establish the aggressor independently. As a control, the notebook recounts the cached rows with `A` and `B` swapped: trade counts and volume do not change in any hour, and all 479,728 mapped direction comparisons fail.

## The two excluded pairs

In block 1,264,732,712, during the hour starting at 14:00 UTC, a BTC trade of 352.45374 and an ETH trade of 4,309.9287 each had one order ID on both of its rows and the liquidation flag on both rows. They are 0.65% of the day's matched BTC volume and 1.21% of its ETH volume.

For each one, the notebook reads the maker's account from a fresh 0xArchive response and asks Hyperliquid's API (`userFillsByTime`) for that account's fill at that millisecond. For both, Hyperliquid's maker fill matched the archived trade ID, order ID, price and size, and carried liquidation method `backstop`. The notebook does not check the taker fills against Hyperliquid, and it does not save the account address in the cache or the results.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-trade-identity
python -m pip install -r requirements.txt
python -m pytest -q                      # offline, no key
test -e .env || cp .env.example .env     # add OXARCHIVE_API_KEY
python -m notebook hyperliquid_trade_identity.ipynb
```

The notebook reads December 20, 2026. Free keys read the most recent 30 days, measured to the second (and not the current day once an account is past its first 30 days), so the full published day is readable on Free until January 19, 2027 at 00:00 UTC. After that, set `DAY = None` in the first code cell to use yesterday (UTC); another day gives its own counts. Build and above read the full retained archive.

A run writes `data/volume.png`, `data/summary.json` and the fill cache in `data/cache`. The `volume.png` and `summary.json` in this folder are the published run.

## What it costs

The published day took 97 pages of trades, estimated at 961 credits, plus one fresh page per liquidation compared, 963 in total. Trades cost 1 credit per 1,000 rows, with a minimum of 1 per request ([credits](https://docs.0xarchive.io/credits)). A rerun reads trade pages from the cache and fetches the liquidation pages again: 2 credits for this day. The Hyperliquid lookups need network access but no key. The notebook stops before fetching more than 2,500 credits in one run.

## More

- [Lighter Trades History](../lighter-trades-history/): export Lighter trades to CSV
- [Second Bars from Trades](../trades-to-second-bars/): OHLCV bars from trades
- [Trade data](https://0xarchive.io/data-types/trades) and [API reference](https://docs.0xarchive.io)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages local.
