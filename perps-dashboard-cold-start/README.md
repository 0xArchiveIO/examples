# Backfill a Hyperliquid or Lighter perps dashboard on day one

Load BTC, ETH and SOL history from Hyperliquid or [Lighter](#load-lighter) into SQLite: 14 days of observed funding rates and eight days of open interest, both as hourly means. Run it tomorrow and it requests only the hours you’re missing.

One day of hourly readings leaves the 24-hour change blank. The backfill showed that BTC open interest on Hyperliquid fell **5.29%** from the 23:00 UTC hour on December 19, 2026 to the same hour on December 20.

<img src="startup.png" width="560" alt="BTC funding observations and open interest: 24 hours each without backfill. Backfill supplies 336 hours of funding observations and 192 hours of open interest, both as hourly means.">

The comparison uses the same [recorded run](summary.json) twice. The gray bars count December 20 alone, as if collection started that morning at midnight UTC. The green bars count funding from December 7 and open interest from December 13, both through December 20. All three markets had every requested hour.

## Run it

Use Python 3.11 or later. From the repository root, set `OXARCHIVE_API_KEY` in your shell with a [0xArchive API key](https://0xarchive.io/signup), then install:

```bash
cd perps-dashboard-cold-start
python -m pip install -r requirements.txt
```

Load Hyperliquid:

```bash
python dashboard.py
```

The default ends at midnight UTC today, excluding today. It works within the [Free plan’s rolling history window](https://docs.0xarchive.io/rate-limits). To select another cutoff, pass `--end YYYY-MM-DD`. Older dates need a plan that covers the full lookback.

## Load Lighter

After [the same setup](#run-it), run:

```bash
python dashboard.py --venue lighter
```

This loads the same three markets and lookbacks from Lighter mainnet. The database, chart and summary go to `data/lighter/`, separate from the Hyperliquid ones.

The [recorded Lighter run](summary-lighter.json) ends at midnight UTC on December 28, 2026, and all three markets had every requested hour. This is their mean open interest, in millions of US dollars, during the 23:00 UTC hour on two days:

| Market | Dec 26 | Dec 27 | Change |
| --- | ---: | ---: | ---: |
| BTC | 98.10 | 115.15 | +17.38% |
| ETH | 69.79 | 70.04 | +0.37% |
| SOL | 6.46 | 6.19 | -4.21% |

- **Open interest is in US dollars and counts one side.** Hyperliquid’s is in coins and counts both. To compare them, [halve Hyperliquid’s figure and multiply by the mark price](https://docs.0xarchive.io/rest-api/open-interest), which this script doesn’t store. A change in dollars includes price moves: BTC’s hourly mean mark price fell 0.16% between those two hours.
- **Funding is a fraction, and positive means longs pay shorts.** As percentages rounded to four decimals, all 1,008 values from December 14 to 27 matched Lighter’s own funding history.

## Check the restart

From the example folder, run these [three commands](incremental.json) in a subshell. They use a new database in a temporary directory and leave your original database intact. Each cutoff is exclusive. Once the fixed dates fall outside Free’s rolling 30-day window, you need historical access on Build or above.

```bash
(
  script="$PWD/dashboard.py"
  demo=$(mktemp -d) || exit 1
  cd "$demo" || exit 1
  python "$script" --end 2026-12-20
  python "$script" --end 2026-12-21
  python "$script" --end 2026-12-21
)
```

| Run | Rows added | Requests |
| --- | ---: | ---: |
| First load | 1,584 | 6 |
| Next UTC day | 144 | 6 |
| Same cutoff again | 0 | 0 |

The update added 24 hours per series per market. Both the initial load and the update cost an estimated **6 credits**: each request returned fewer than [1,000 rows](https://docs.0xarchive.io/credits) and cost the minimum of one credit. Separate gaps need separate requests.

For Lighter, with `--venue lighter` added and cutoffs of December 27, then December 28 twice, the three runs [added 1,584, 144 and 0 rows](incremental-lighter.json) with 6, 6 and 0 requests.

## Read the stored hours

`data/perps.sqlite` keeps earlier rows as the window moves. To read the latest BTC open interest hours, run this query against the database (`data/lighter/perps.sqlite` for Lighter):

```sql
SELECT datetime(hour_ms / 1000, 'unixepoch') AS utc, value
FROM hourly
WHERE symbol = 'BTC' AND series = 'openinterest'
ORDER BY hour_ms DESC;
```

- `hourly` stores decimal strings under a unique `(symbol, series, hour_ms)` key. Each timestamp marks the start of a UTC hour. The script commits each range separately and never overwrites stored values. To pick up historical corrections, start with a new database.
- `data/summary.json` lists missing hours in `missing_utc`. The next run retries gaps still in the window. It never fills them with zeros. The 24-hour change is `null` if either endpoint is absent or the earlier value is zero.
- `data/startup.png` compares the last day with the full windows. Reruns replace the local chart and summary, not the copies above.

## What the hours mean

Both [funding](https://docs.0xarchive.io/rest-api/funding) and [open interest](https://docs.0xarchive.io/rest-api/open-interest) use `interval=1h`. Each value is the mean of available observations that hour. An hour can have a value even when individual minutes are missing.

`funding` stores a fractional rate, not a wallet payment. For Hyperliquid it averages the rates observed during the hour, not the settled rate. For Lighter it is the rate Lighter’s funding history lists for that hour. `openinterest` stores coins counting both sides for Hyperliquid, and US dollars counting one side for Lighter. The percentage change compares two hourly means exactly 24 hours apart.

[More crypto trading data examples](../) · [BTC flow and funding settlements](../hyperliquid-btc-flow-and-funding/) · [MIT code license](../LICENSE) · [0xArchive Data License](https://0xarchive.io/policies/data-license)
