# Historical funding spreads on Hyperliquid and Lighter

Across 696 BTC hours from November 7 through December 5, 2026 (UTC), Hyperliquid's funding rate was higher in 372 hours and Lighter's in 324. `funding_arbitrage.py` reads hourly funding for exact-symbol matches on Hyperliquid core perps and Lighter mainnet from the [0xArchive API](https://0xarchive.io/resources/market-data-guides/funding-rate-arbitrage) and computes the spread locally. Over the 695 scored BTC hours, a model that follows the prior hour's sign summed to +29.64 bp before its assumed fees and -1,131.36 bp after them. These are rate-model outputs, not settled payments.

![BTC annualized hourly funding on Hyperliquid and Lighter, November 7 through December 5, 2026 UTC, with the Hyperliquid minus Lighter spread below: Hyperliquid's rate was higher in 372 of 696 hours and Lighter's in 324](output/venue_funding_spread.png)

The script reads `/v1/hyperliquid/funding/{symbol}` and `/v1/lighter/funding/{symbol}`. In this retrospective sample, 94 exact active-symbol matches passed the December 5 daily candle screens, and the script kept the 15 with the largest summed quote volume. That selection was not known at the start of the window. The fixed-direction model had a positive after-fee total in 4 of 15 markets. The prior-sign model was positive before fees and negative after fees in all 15. Pooled across markets, the median run of one venue's rate staying higher was 2 hours, over 2,056 runs; BTC's was 3 hours.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-lighter-funding-arbitrage
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python funding_arbitrage.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python funding_arbitrage.py --top 5 --days 7
python funding_arbitrage.py --coins BTC ETH --days 14
python funding_arbitrage.py --lighter-fee-bps 2.8       # fee sensitivity example
python funding_arbitrage.py --days 7 --end 2026-12-01  # dated; Build key once over 30 days old
```

- `--coins`: exact, case-sensitive symbols active on both venues. They pass the same candle screens; a failure stops the run with a reason per symbol. A symbol that passes the screens but cannot be modeled, for example because of an unpaired hour, is printed and listed with its reason under `markets_not_modeled` in `summary.json`. If no symbol can be modeled, the run stops and names each one with its reason.
- `--top`: pairs to keep, by summed quote volume on the window's last UTC day. Default 15.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`. The default is 00:00 UTC today. The script sends one millisecond before it as the inclusive API end.
- `--hl-fee-bps`, `--lighter-fee-bps`: assumed one-way fee per fill, in basis points: Hyperliquid 4.5; Lighter 0. Override either value to test another assumption. These are not live fee quotes.

## What you get

- `output/venue_funding_spread.png`: both rates and the signed spread, for BTC if selected, else the first modeled symbol.
- `output/carry_gross_vs_net.png`: both models' annualized totals before and after assumed turnover fees.
- `output/spread_persistence.png`: histogram of same-sign run lengths.
- `output/summary.json`: matched symbols, exclusions by reason, and per market the higher-rate, tied and unpaired hours, run lengths, and each model's direction changes, gross bp, fee hurdle and net bp.

![Annualized model totals for 15 pairs before and after assumed turnover fees: prior-sign model negative after fees in all 15; fixed-direction model positive in 4, led by XMR at +11.28%](output/carry_gross_vs_net.png)

## What it costs

The default run requests 220 API pages, about 220 credits from an empty cache: 190 for the two instruments lists and the daily candles of the 94 matched symbols, and 30 for hourly funding. A different roster changes that count. Funding costs 1 credit per 1,000 rows, candles 1 credit per 10,000 rows, and every page at least 1 credit ([credits](https://docs.0xarchive.io/credits)). The Free plan includes 50,000 credits a month ([pricing](https://0xarchive.io/pricing)).

## Notes on the data

- Of 179 active Hyperliquid core perps and 216 active Lighter perps, 94 symbols match exactly. No aliases are inferred, so `kPEPE` and `1000PEPE` stay unmatched. The larger daily close divided by the smaller must be at most 1.10. Matching symbols and similar closes do not prove identical contracts.
- Inputs are archived hourly funding-rate observations. The model treats `funding_rate` as a signed hourly fraction and subtracts Lighter from Hyperliquid. It does not compare them with venue settlements or measure sampling cadence.
- Both models start after the first nonzero spread, so they score 695 of 696 hours. The fixed-direction model keeps its first direction; the prior-sign model takes the previous hour's sign. A spread that rounds to zero at 12 decimals is a tie, and models keep their last direction through it. Markets with an unpaired hour are not modeled. This run had no tied or unpaired hours.
- Annualized values are linear over all 696 elapsed hours. Basis points are per one leg's notional.
- The same-hour bound sums the absolute spread over the scored hours: 38.45 bp for BTC. It uses hindsight, so it is a gross ceiling only.
- The fee hurdle is 2 × (Hyperliquid bp + Lighter bp) × (1 + direction changes). For BTC's prior-sign model that was 1,161 bp over 128 direction changes. The model assumes fixed equal notionals and charges only entry, exit and direction changes. It ignores rebalancing trades, basis P&L, slippage, latency, margin and liquidation risk.
- Lighter mainnet funding starts August 25, 2025; Hyperliquid funding May 20, 2023. Free keys get the most recent 30 days; [Build and above](https://0xarchive.io/pricing) read the retained archive.

## More

- [Funding rate arbitrage data guide](https://0xarchive.io/resources/market-data-guides/funding-rate-arbitrage)
- [Hyperliquid and Lighter funding rates](https://0xarchive.io/tools/funding-rates)
- [API reference](https://docs.0xarchive.io) and [OpenAPI contract](https://0xarchive.io/openapi.json)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [Funding rate scanner notebook](../funding-rate-scanner/): seven days of BTC funding on both venues
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
