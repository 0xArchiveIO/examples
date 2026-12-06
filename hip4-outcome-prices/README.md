# Historical HIP-4 outcome contract prices and settlement calibration

In the November 7 through December 5, 2026 (UTC) settlement window, Brier scores using the last fully closed hourly candle by each cutoff were 0.163 at 24 hours (104 sides), 0.187 at 6 hours (195 sides) and 0.140 at 1 hour (207 sides) before settlement. On the same 104 sides scored at all three cutoffs, the scores were 0.163, 0.197 and 0.123. The script downloads hourly candles for HIP-4 outcome markets on Hyperliquid from 0xArchive ([HIP-4 outcome markets data guide](https://0xarchive.io/resources/market-data-guides/hip4-outcome-markets-data)) and joins each side to its recorded settlement payout. Prices are probabilities from 0 to 1.

![Calibration of HIP-4 outcome prices against settlement, November 7 through December 5, 2026 UTC, using the last closed hourly candle by each cutoff: Brier 0.163 on 104 sides at 24 hours, 0.187 on 195 at 6 hours, 0.140 on 207 at 1 hour](output/calibration.png)

These are sampled side-level scores. 18,575 HIP-4 outcomes had a settlement timestamp in the window, peaking at 926 on November 28. With a 2,500-credit planning budget, the run sampled 1,157 of the 18,555 outcomes with complementary 0 and 1 payouts. In the 1-hour 90% to 100% bucket, the mean price was 97.6% and 97.1% of sides paid 1, on 35 observations.

## Run it

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hip4-outcome-prices
python -m pip install -r requirements.txt
export OXARCHIVE_API_KEY=0xa_your_api_key   # free key: https://0xarchive.io/signup
python outcome_calibration.py
```

It writes three charts and `summary.json` to `output/`. An identical rerun reads data/cache and makes no API requests.

## Options

```bash
python outcome_calibration.py --days 7
python outcome_calibration.py --days 2
python outcome_calibration.py --credits 500    # smaller sample
```

- `--credits`: planning limit, 1 to 2,500 estimated credits, default 2,500. Discovery comes first (185 pages in this run), and each sampled outcome reserves two one-page lookups, so this inventory needed 187 to sample one outcome. With less, the command writes no summary or charts: it exits during discovery if the limit is reached while discovery pages still need fetching, otherwise right after discovery. Discovery size changes with inventory.
- `--days`: 1 to 30, default 29. Free keys read the most recent 30 days, measured to the second, and after an account's first 30 days they also cannot read today. On Free, use 29 or fewer with `--end` unset. Build and above read the full retained archive; this script reads at most 30 days per run.
- `--end`: exclusive UTC end date, `YYYY-MM-DD`; the window stops at 00:00 UTC that day. Default today. Dated windows need a Build key once they fall outside the rolling 30 days.

## What you get

`summary.json` holds settlements per UTC day, calibration buckets and Brier scores per cutoff, time from candle end to cutoff, and sample, traded and exclusion counts.

![Daily count of HIP-4 outcomes with a settlement timestamp, November 7 through December 5, 2026 UTC, from 418 on November 7 to a peak of 926 on November 28](output/settlements_by_day.png)

The daily chart counts all dated outcomes, not only the sample. `output/paths_to_settlement.png` illustrates four sides paying 1 and four paying 0, from distinct outcomes, favoring sides with the most observed closes in the final 24 hours. Points are observed closes; connecting lines are not observations.

## What it costs

The default run requests 2,499 API pages, about 2,499 credits from an empty cache: 185 discovery pages plus one candle page per side for the 1,157 sampled outcomes. List pages cost 1 credit each (up to 1,000 rows); candles cost 1 credit per 10,000 rows, minimum 1 per request. Under the same one-page-per-side assumption, querying all 18,555 eligible outcomes would need an estimated 37,295 credits. The Free plan includes 50,000 credits a month, an allowance, not your balance. [Credits explained](https://docs.0xarchive.io/credits).

## Notes on the data

- Settlement lives on the per-side instrument (`settlement_value`, `settlement_at`). Eligibility requires both sides to share one timestamp and carry complementary recorded payouts of 0 and 1.
- Each numeric instrument side is joined to that side's recorded payout, with its coin ID checked against `10 * outcome_id + side`. Only hourly candles with `trade_count > 0` are used; the payout is never added as a trade.
- Median time from candle end to cutoff was 0.73, 0.69 and 0.95 hours at the 24-, 6- and 1-hour cutoffs. The 90th percentiles were 38.01, 11.20 and 8.78 hours. Trade timestamps within those candles were not used.
- Of the 1,157 sampled outcomes, 391 had a traded hourly candle fully closed by settlement on at least one side. 1,912 sides had a traded hourly bucket starting before settlement, but only 665 had one fully closed by settlement; the rest had a traded candle only in the hour containing settlement, within the queried window.
- A side is scored only if a traded hourly candle starting within the window had closed by the cutoff. Earlier history was not queried, which censors settlements near the window start and favors sides with observable prices. The cutoffs use different sides.
- The sample takes outcome IDs in a fixed hash order until the budget runs out. Sides of linked outcomes are not independent.
- Twenty outcomes had only one qualifying side timestamp in the window. Another 14,255 settled registry outcomes last seen in the window had no dated side meeting the script's settled-side filter.
- This run paged the settled-outcome list (61,007 records) and the unfiltered instrument list (122,604 side records), then selected side timestamps locally.

## More

- [HIP-4 outcome markets data guide](https://0xarchive.io/resources/market-data-guides/hip4-outcome-markets-data)
- [HIP-4 markets](https://0xarchive.io/markets/hip-4)
- [API reference](https://docs.0xarchive.io) and [pricing](https://0xarchive.io/pricing)
- Python SDK: `pip install oxarchive` ([sdk-python](https://github.com/0xArchiveIO/sdk-python))
- [All 0xArchive examples](../)

The code is MIT licensed ([LICENSE](../LICENSE)). Data you pull from the API is covered by the
[0xArchive Data License](https://0xarchive.io/policies/data-license); keep raw pages and CSVs local.
