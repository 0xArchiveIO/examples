# How long do price gaps between Hyperliquid and Lighter last?

A cross-venue scanner shows a gap when you can sell on one venue for more than you pay on the other. This script measures how often that happens at real order sizes, what is left after fees, and how many seconds it lasts. It uses [historical order books from 0xArchive](https://docs.0xarchive.io/rest-api/order-books), read once a second on both venues.

From December 17 to 23, 2026 (UTC), a $10,000 BTC order could be sold on one venue for more than it cost on the other in 73% of the seconds that could be priced. The gap was bigger than Hyperliquid's 4.5 basis point taker fee in 0.41% of priced seconds, and three in four of those gaps were gone a second later. These are prices in past order books, not trading results.

<img src="output/gaps_after_fees.png" width="480" alt="Share of priced seconds in which prices crossed at $10,000 a side, December 17 to 23, 2026 UTC, before fees, after the fee to open, and after an estimated closing fee as well. BTC: 73.4%, 0.41%, 0.004%. ETH: 79.8%, 2.95%, 0.010%. SOL: 48.9%, 0.36%, 0.002%. HYPE: 97.8%, 55.2%, 2.38%.">

- **Before fees:** the sale on one venue brings in more than the purchase on the other costs.
- **After the fee to open:** it still does after 4.5 basis points on the Hyperliquid fill. Lighter Standard accounts [pay no fee](https://docs.lighter.xyz/trading/trading-fees) on regular perp orders.
- **And the estimated closing fee:** it also covers the fee for closing on Hyperliquid, estimated from what it would cost to close at that second's prices. The real fee and the gain or loss on closing depend on later prices and are not included.

BTC's share after the fee to open ranged from 0.11% on December 23 to 1.31% on December 21. Larger orders found fewer gaps, though each size has its own set of seconds deep enough to price. The table shows the share of priced seconds with a gap after the fee to open:

| Coin | $1,000 | $10,000 | $100,000 |
| --- | ---: | ---: | ---: |
| BTC | 0.55% | 0.41% | 0.14% |
| ETH | 3.76% | 2.95% | 1.19% |
| SOL | 0.69% | 0.36% | 0.10% |
| HYPE | 73.25% | 55.21% | not enough depth |

**HYPE usually had a higher quoted price on Lighter.** Hyperliquid [quotes its HYPE oracle price in USDC](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/contract-specifications) and its BTC, ETH and SOL oracle prices in USDT. On Coinbase, one USDT averaged 0.9991 USDC across 166 hourly closes that week. At that rate, the same HYPE price is a slightly higher number in USDT than in USDC.

Across 168 hours, Lighter's HYPE index averaged 0.07% above Hyperliquid's oracle price and 0.008% below the OKX HYPE-USDT index. For BTC, ETH and SOL, Lighter's index averaged less than 0.01% below Hyperliquid's oracle price.

The script compares order book prices as quoted, without converting currencies. Lighter was the venue to sell on in all but 4 of the 320,757 seconds behind the 55%. The script also takes off the average midpoint difference between the venues over the previous five minutes, in basis points and with its sign. That leaves 0.02% for HYPE, and 0.02% to 0.05% for BTC, ETH and SOL, as shares of the priced seconds with enough history for the average.

## How long they last

<img src="output/survival.png" width="480" alt="Share of BTC gaps bigger than the fee to open that were still open after 0, 1, 2, 5 and 10 seconds, at $10,000 a side. December 17 to 23: 24.7% after 1 second and 4.1% after 5, from 1,436 gaps. Crash of December 4, 22:00 to 24:00: 60.2% after 1 second and 17.6% after 5, from 1,202 gaps.">

Between 22:00 and 24:00 UTC on December 4, BTC's highest midpoint, averaged over the two venues, was 17% above its lowest. In those two hours the gap was bigger than the fee to open in 63% of priced seconds, and covered the estimated closing fee as well in 13%. The typical gap was there for two readings in a row, against one in the December 17 to 23 week. With the average difference over the previous five minutes taken off, the share falls to 3.9% of the priced seconds with enough history.

## Check your clocks

Two feeds that are out of step create gaps that were never there. Pairing each Hyperliquid book with the Lighter book from one second later raised BTC's share for the week from 0.41% to 1.56%. With the Lighter book from one second earlier, it was 0.52%. In the crash window, ETH went from 5% to 25% with the later book and 16% with the earlier one, while BTC stayed between 60% and 63%.

## Run it

Use Python 3.11 or later.

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/perp-spread-lifetime
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python spread_lifetime.py                   # BTC, yesterday (UTC), about 430 credits
```

It writes `summary.json` and both charts to `output/`, replacing the ones on this page. The second chart shows the first coin you choose. The Free plan includes 50,000 [credits](https://docs.0xarchive.io/credits) a month and reads the most recent 30 days.

```bash
python spread_lifetime.py --day 2026-12-23 --coins BTC ETH SOL HYPE
python spread_lifetime.py --hl-fee-bps 3.5 --lighter-fee-bps 2.8
python spread_lifetime.py --published       # reproduce the order book study and both charts, about 12,200 credits
```

- `--day`: a UTC day that has ended. Default yesterday.
- `--coins`: any of BTC, ETH, SOL and HYPE. Default BTC.
- `--hl-fee-bps` and `--lighter-fee-bps`: taker fee per fill, in basis points. Defaults 4.5 and 0. Check the current [Hyperliquid](https://hyperliquid.gitbook.io/hyperliquid-docs/trading/fees) and [Lighter](https://docs.lighter.xyz/trading/trading-fees) rates for your account.
- `--published`: December 17 to 23 for all four coins, plus the two crash hours. It takes about 25 minutes. On Free, it has to finish before 22:00 UTC on January 3, 2027. After that it needs [Build or higher](https://0xarchive.io/pricing), as does any `--day` more than 30 days old.

## How it works

1. **Same second, both venues.** The script loads one order book per venue for every UTC second: Hyperliquid's top 20 price levels and Lighter's top 48 to 96.
2. **Same size on both sides.** The dollar size is divided by the average of the two midpoints. The script then takes price levels in turn until that many coins are filled, once for the sale and once for the purchase, in both directions.
3. **Count gaps.** A gap is a run of consecutive seconds above zero in one direction. Each day is counted on its own, then the days are added together.
4. **Leave out what can't be priced.** A second counts only if both books are present and deep enough for the order, and Lighter's was updated within the last second. For BTC at $10,000, 4,405 of 604,800 seconds were left out. In 3,551 of them, the archived one-second Lighter book had a best bid at or above its best ask, so it could not be used.

5. **Handle gaps that run into a left-out second.** The true end is unknown, so `summary.json` gives a lower and an upper figure for how long each counted gap lasted. For the BTC figures here they differ by less than 0.2 percentage points. A left-out second can also split one gap into two.
6. **Take off the recent difference.** The five-minute test uses the average of Hyperliquid's midpoint minus Lighter's, in basis points, over the 300 seconds before, with at least 240 of them present, and starts again each day. A second counts only if the gap beats the fee both with and without the average taken off.

## Limits

- One reading a second misses gaps that open and close in between, and can't show that a gap stayed open between two readings.
- A gap you can see may be gone before you fill it. Lighter makes Standard accounts' taker orders [wait 300 ms](https://docs.lighter.xyz/trading/trading-fees), and your own order takes time to reach each venue. Funding, transfers and the cost of holding both positions are not included.
- The two venues' timestamps are not synchronized to better than a second here, so the script makes no claim about shorter times.
- At $100,000, 95% of HYPE seconds and 15% of SOL seconds could not be priced, mostly because the books loaded were not deep enough.

## Files

- `spread_lifetime.py`: chooses the windows, runs the study and writes the results
- `books.py`: loads both books and prices an order against them
- `metrics.py`: fees, gap counts and how long they lasted
- `charts.py`: draws both charts
- `oxa.py`: API key, paging and retries
- `test_spread_lifetime.py`: offline tests, run with `python -m unittest -v`

For funding differences between the same two venues, see [Funding Spreads, Hyperliquid vs Lighter](../hyperliquid-lighter-funding-arbitrage/).
