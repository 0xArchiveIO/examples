# Hyperliquid and Lighter funding spreads after order book costs

Holding opposite perp positions on Hyperliquid and Lighter earns or pays the difference between their funding rates. These scripts model that difference from the rates each venue settled, then subtract fees and the cost of filling all four trades on [historical order books from 0xArchive](https://docs.0xarchive.io/rest-api/order-books).

From November 25 through December 23, 2026 (UTC), 3 of 15 heavily traded markets listed on both were positive after fees, order book cost and the change in the price gap between venues at $10,000 per leg: STRK (+$145.89), XMR (+$17.38) and ENA (+$7.88). At $100,000 per leg, none were. STRK's funding was worth $2,134 at that size; order book cost took $2,004, fees $129 and the price gap $67. These are simulated fills on past order books, not trading results.

<img src="output/book_costs.png" width="560" alt="Funding spread per market at $10,000 per leg, November 25 through December 23, 2026 UTC, in basis points of one leg. After fees, order book cost and the price gap: STRK +146, XMR +17, ENA +8, and the other 12 markets from -2 for BTC to -86 for LIT">

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-lighter-funding-arbitrage
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python funding_arbitrage.py                 # settled spreads and fees, about 190 credits
python book_costs.py                        # adds order book fills, about 690 more
```

Both default to the 29 full UTC days before today and the 15 shared markets with the most volume on the last day, so your markets and results will differ from the ones here. Together they use about 880 of the Free plan's 50,000 monthly [credits](https://docs.0xarchive.io/credits). Pages are saved in `data/cache`, and an identical rerun uses no credits.

## Results by size

| Target USD per leg | Positive after fees | Positive after fees, order books and price gap |
| ---: | ---: | ---: |
| 1,000 | 3 of 15 | 3 of 15 |
| 10,000 | 3 of 15 | 3 of 15 |
| 100,000 | 3 of 15 | 0 of 15 |

`output/book_costs.json` splits every market's total into four parts that add up to the net:

- `funding`: the short venue's settled rate minus the long venue's, for each hour held, times the position and the price.
- `fees`: 4.5 basis points per Hyperliquid fill and 0 per Lighter fill. Change them with `--hl-fee-bps` and `--lighter-fee-bps`; they are assumptions, not live quotes.
- `book_cost`: the difference between each fill and the middle of its order book, over the four trades.
- `price_gap`: the gain or loss from the price difference between the two venues changing while the position was open.

## Following the previous hour's spread

`funding_arbitrage.py` also tests a model that takes whichever side the previous hour's spread favored. It was positive before fees in all 15 markets and negative after fees in all 15. For BTC, it collected 23 basis points and paid 1,278 basis points in fees, 1,269 of them on 141 direction changes. The same venue's rate stayed higher for a median of 3 hours, counting every run in the 15 markets.

This script keeps the dollar size of the position fixed and leaves out order book cost. `book_costs.py` keeps the number of coins fixed, so when a price moves a lot, as STRK's did, its funding total differs from the one in this chart. It also counts one settlement fewer, 694 instead of 695, because it opens at the hour of the first one.

![Annualized funding spread for 15 markets before and after fees, November 25 through December 23, 2026 UTC: switching on the prior hour is negative after fees in all 15; holding the first direction is positive in STRK, XMR and ENA](output/carry_gross_vs_net.png)

![BTC settled funding on Hyperliquid and Lighter, annualized, November 25 through December 23, 2026 UTC, with the difference below: Hyperliquid's rate was higher in 477 of 696 hours and Lighter's in 219](output/venue_funding_spread.png)

It also writes `output/spread_persistence.png`, a histogram of how long the same venue's rate stayed higher, and `output/summary.json` with the figures for every market.

## Options

```bash
python funding_arbitrage.py --top 5 --days 7
python book_costs.py --coins XMR STRK --notional 25000
python book_costs.py --end 2026-12-24   # the window on this page; needs a Build key from December 25
```

- `--coins`: exact, case-sensitive symbols active on both venues. `--top` is then ignored.
- `--top`: how many markets to keep, by combined volume on the last day. Default 15.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they cannot read today. On Free, use 29 or fewer. [Build and above](https://0xarchive.io/pricing) read the full archive.
- `--end`: UTC end date, not included. Default today.
- `--notional`: target USD per leg for `book_costs.py`. It always runs $1,000 and $100,000 as well.

## How it works

- **Funding.** Rates come from Hyperliquid's `fundingHistory` and Lighter's `/api/v1/fundings`, which are public and need no key. 0xArchive's `interval=1h` rate is an average of the readings within the hour. On Hyperliquid it can differ from the rate settled, so these scripts do not use it.
- **Correction, December 2026.** Earlier versions of this page used that hourly average for Hyperliquid. For November 7 through December 5, 2026, they reported 4 of that window's 15 markets positive after fees with the direction held; settled rates give 5, because PUMP turns positive. Neither count includes order book cost.
- **Direction.** The first nonzero spread sets the direction for the whole window: short the venue with the higher rate, long the other. The position opens an hour later. One hour decides it, so another start date can reverse a market's result.
- **Fills.** Both legs have the same size in coins: the target amount divided by the average of the two entry midpoints. Each trade takes the order book price levels in turn until it is filled, using the last archived book at or before the trade time. A book more than 60 seconds old, or without enough size, leaves the market unscored with the reason in the JSON. The two venues' books can be up to a minute apart.
- **Price for funding.** Both legs use the last archived Hyperliquid oracle price at or before each hour, at most 3 minutes old. The venues may settle on slightly different prices, so these are estimates, not account payments.
- **Market choice.** The scripts start from the perps active when you first run with a given end date. For this page, 177 were active on Hyperliquid core and 215 on Lighter, and 94 symbols matched exactly. Their last daily closes must also be within 10% of each other. Names such as `kPEPE` and `1000PEPE` are not matched. Markets are ranked on the window's last day, which was not known at its start.
- **Not included.** Margin, liquidation, latency, order size rounding, rebalancing, and the effect of these trades on the market.

## More

- [Funding rate arbitrage data guide](https://0xarchive.io/resources/market-data-guides/funding-rate-arbitrage)
- [Hyperliquid and Lighter funding rates](https://0xarchive.io/tools/funding-rates)
- [Order book API reference](https://docs.0xarchive.io/rest-api/order-books)
- [Hyperliquid funding payments per wallet](https://docs.0xarchive.io/rest-api/positions#funding-payments)
- [Funding rate scanner notebook](../funding-rate-scanner/): seven days of BTC funding on both venues
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
