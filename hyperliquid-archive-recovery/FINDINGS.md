# Recovery findings

## Shape and limits

- This is Hyperliquid **core perpetuals** only. `ARCHIVE_LATEST_DAY` defaults
  to the last data day reported in [issue #192][issue], not a check of the
  requester-pays bucket. The notebook did not access S3. The API rows are
  independent observations, not a byte-for-byte replacement for the original
  files. Do not redistribute the recovered rows.
- `asset_ctxs` uses the 12 columns in the backend importer. Both its open
  interest and funding CSV parsers expect `%Y-%m-%dT%H:%M:%SZ`. The code joins
  on exact symbol and millisecond timestamp first, then truncates subsecond
  precision for CSV output. Funding and premium come from `/funding`; the
  other context values come from `/openinterest`. Funding is a context
  observation, not an hourly cash settlement. The output uses `open_interest`,
  not the derived one-sided USD field. Optional API nulls become empty fields.
- `market_data` uses the **inner** `l2Book` shape (`coin`, Unix `time` in ms,
  `[bids, asks]` with string `px`/`sz` and integer `n`), plus `source`.
  The API does not serve the original archive envelope (`time`, `ver_num`,
  `raw`, `raw.channel`). `venue` is the venue-message lineage (live capture
  and imports share this label); `node` is a separate series on a 500 ms grid.
  A full minute cell is not a promise of every message or every grid point.
- [`/orderbook/{symbol}/history`][openapi] documents `symbol`, `start`, `end`,
  `cursor`, `limit`, and `depth`, with a 20-level cap. It documents no interval,
  sampling, or source filter. The example does not use an undocumented
  parameter or swap in the derived full-depth L2 route. `BOOK_DAYS` can narrow
  just the book pull to the most recent chosen days if a larger window or
  more coins would exceed the cap.
- `start - 1 ms` includes observations exactly at a requested start on
  exclusive-start routes. `end - 1 ms` makes the inclusive REST end match our
  half-open window. The notebook rejects anything outside the wire bounds
  and excludes possible pre-roll at `start - 1 ms`. Context/trades follow
  `meta.next_cursor` unchanged. L2's timestamp-only token can cut through
  rows sharing a timestamp; we use the audit's tie-safe continuation, defer
  the terminal group, and start the next page one millisecond before the
  returned cursor. That preserves both sources without an extra query per
  page. Contradictory cursors, duplicates in context join keys, unmatched
  joins, and invalid level shapes stop the run. New raw outputs are staged
  until all the data checks finish.
- `funding-rate-scanner` uses the `oxarchive` SDK. The two comparable
  REST-history projects, `hyperliquid-funding-rate-history` and
  `lighter-order-book-history`, use the same byte-identical `oxa.py`. We use
  that helper unchanged here: the inspected SDK history wrapper returns
  model-decoded rows and the cursor, not the untouched `has_more`/`count`
  envelope needed for the notebook's checks. The helper also already has the
  bounded retry, local page cache, and cold/warm credit tally.

## Free plan and metering

No usable production Free API key was available. The maintained `lane-qa-free`
actor is for a separate private QA deployment, not a production key; no actor
reset, key mint, or new grants were attempted. Production verification used
an internal key, not a customer Free key, with the notebook's Free defaults.
The live [Rate limits][limits] page states:

> Every plan, Free included, can call every route and subscribe to every
> WebSocket channel, with two exceptions: the live `mempool` channel comes
> with the Pro, Scale and Enterprise plans, and five REST datasets, trade
> intent, USDC flows, breadth above the moving average, positioning and
> momentum, come with the Build, Pro, Scale and Enterprise plans.

> Free serves the most recent rolling 30 days, and one request or replay can
> span at most 30 days. After an account’s first 30 days, a Free window must
> end before today (00:00 UTC), and live streams need Build; see Today’s data.

None of the four routes is in the exception list. Guard for the rolling
cutoff including the 1 ms wire pre-roll; the default END is 00:00 UTC and the
last requested millisecond is one tick before it. Use a more recent START
when the fixed Dec 3 start ages out, or a paid key with `PLAN = "paid"` for
older retained history. A user's remaining balance still matters. The
[Credits][credits] page prices all four routes at one credit per 1,000 rows,
rounded up on each page with a minimum of one, even for an empty page. Usage
uses the real `meta.count` on each fetched or cached page after count
reconciliation. The account-wide `x-credits-used` header, when present, is
ancillary; it is not an isolated per-job billing counter.

## Results and reproduction

The default window was `[2026-12-03T00:00:00Z, 2026-12-13T00:00:00Z)`.
The empty-cache run used **2,049 credits by the documented formula**:
1,797 L2 + 120 open interest + 120 funding + 12 trade checks. It made 2,049
HTTP requests, all 200, with no retries. Account-wide `x-credits-used` rose
by 2,053 between the first and last responses; do not attribute that delta
to this run alone. The cache rerun made **0 HTTP requests / 0 fresh credits**
and read all 2,049 pages locally. BTC depth 20 at served cadence fits for all
10 days; `BOOK_DAYS` is not needed for this measured window. The budget will
change as END, the market, or the selected days change.

- **Contexts:** the six markets contributed 86,382 exact joins with no
  unmatched rows. 48 of 60 cells have data in all 1,440 minutes. Every coin
  has 1,438 minutes on Dec 5 and Dec 12; the exact UTC gaps are 08:40–08:42
  and 08:04–08:06 respectively, both end-exclusive. All 12 per-coin trade
  checks returned zero distinct trade IDs. The independent venue-candle
  audit agreed with the API in its tested buckets; neither check establishes
  why the tape went quiet. Two missing minutes are not necessarily the same
  as the row deficit: Dec 12 has 1,439 joined rows per coin because two rows
  can fall in one UTC minute.
- **BTC L2:** all 10 days have at least one snapshot in every UTC minute.
  1,792,994 snapshots were written: 1,727,167 `node`, 65,827 `venue`.
  There were 34 merged inter-row gaps over 1,500 ms. The longest merged gap
  was 12,406 ms; the longest venue-only gap was 173,404 ms. So the all-green
  book row is not a claim of gapless sub-minute capture. `summary.json`
  contains per-day gap bounds, counts, and depth histograms.

A preliminary pull stopped before completion when the offline title-fit test
found clipping. The completed cold run used a new, empty cache; the old
partial cache was kept separately and is not included in the figures above.
The final notebook and PNG were then rendered from the captured pages with a
wider chart label gutter, without additional API calls.

Commands, from `hyperliquid-archive-recovery/` in the isolated worktree.
`managed_storage_job.py run --help` admits only `node` or `cargo` jobs, so
no managed job, Node cache, Postgres fixture, or system install was used.
The uv venv and its package cache live in task scratch. The first offline
install check found no cached `nbconvert`; the venv-only install resolved
packages from PyPI. `OXARCHIVE_API_KEY` is inherited, never put in `.env`.

```sh
base=/data/cache/scratch/hl-archive-recovery
v="$base/venv"
uv venv --offline --python 3.11 "$v"
UV_CACHE_DIR="$base/uv-cache" uv pip install --python "$v/bin/python" \
  nbconvert nbformat ipykernel matplotlib requests python-dotenv \
  fonttools brotli
# In this fresh project directory, with no data/cache and an empty .env:
touch .env
mkdir -p "$base/cold-home" "$base/warm-home"
env -i HOME="$base/cold-home" PATH="$v/bin:/usr/bin:/bin" \
  python build_notebook.py
# Same cache on the second run.
for home in cold-home warm-home; do
  env -i HOME="$base/$home" PATH="$v/bin:/usr/bin:/bin" \
    OXARCHIVE_API_KEY="$OXARCHIVE_API_KEY" \
    jupyter nbconvert --to notebook --execute --inplace \
    --ExecutePreprocessor.timeout=3600 --KernelManager.transport=ipc \
    recover_hyperliquid_archive_days.ipynb
done
env -i HOME="$base/cold-home" PATH="$v/bin:/usr/bin:/bin" \
  python -m unittest -v test_recovery
```

Schema sources inspected read-only with `git show origin/main:<path>` in the
backend checkout: `crates/importer/src/parsers/asset_ctxs.rs`,
`crates/importer/src/parsers/orderbook.rs`, `crates/common/src/types/orderbook.rs`,
`crates/common/src/types/open_interest.rs`, and
`crates/db/src/clickhouse/orderbook.rs`. Live parameter discovery used
`curl --fail --silent --show-error https://0xarchive.io/openapi.json`.

[issue]: https://github.com/hyperliquid-dex/node/issues/192
[openapi]: https://0xarchive.io/openapi.json
[limits]: https://docs.0xarchive.io/rate-limits
[credits]: https://docs.0xarchive.io/credits
