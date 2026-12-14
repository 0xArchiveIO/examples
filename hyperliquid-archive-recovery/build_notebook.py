"""Generate recover_hyperliquid_archive_days.ipynb from readable cells."""

from pathlib import Path
from textwrap import dedent

import nbformat as nb


def md(text):
    return nb.v4.new_markdown_cell(dedent(text).strip())


def code(text):
    return nb.v4.new_code_cell(dedent(text).strip())


cells = [
    md('''
    # Export asset_ctxs and L2 books for the Hyperliquid archive gap

    Export `asset_ctxs` columns and L2 book snapshots for Hyperliquid
    core perps from the 0xArchive API. The window starts the day after
    `ARCHIVE_LATEST_DAY`, the latest archive data day reported in
    [hyperliquid-dex/node#192](
    https://github.com/hyperliquid-dex/node/issues/192), and ends at
    00:00 UTC today, so it grows by a day each midnight. Change the dates or coins in the next cell. The
    notebook makes no S3 requests.

    Install with `pip install -r requirements.txt` and put
    `OXARCHIVE_API_KEY` in this folder's `.env` or your environment.

    The rows come from 0xArchive's API in the archive's layout; they are
    not the original files:

    - the context CSV has the archive's 12 columns in the archive's
      order, with `time` to the second;
    - the book JSONL has the `l2Book` fields plus `source`: `venue`
      for Hyperliquid's own book messages, `node` for snapshots from
      0xArchive's Hyperliquid node on a 500 ms grid, up to 20 levels
      per side;
    - the archive's outer `time`, `ver_num` and channel fields are not
      served.

    Keep exported files local, under the 0xArchive Data License.
    '''),
    code('''
    from datetime import date, datetime, timedelta, timezone
    from pathlib import Path

    from dotenv import load_dotenv
    from IPython.display import Image, display

    from oxa import Client
    from recovery import History, check_parameters, collect, write_summary
    from coverage_chart import plot

    load_dotenv(Path.cwd() / ".env", override=False)

    ARCHIVE_LATEST_DAY = "2026-12-02"
    START = date.fromisoformat(ARCHIVE_LATEST_DAY) + timedelta(days=1)
    END = datetime.now(timezone.utc).date()  # 00:00 UTC, exclusive
    # Published run: END = date(2026, 12, 13)
    COINS = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE"]
    BOOK_COINS = ["BTC"]
    BOOK_DAYS = None  # None = whole window; integer = most recent N days
    PLAN = "free"  # Set "paid" with a paid key for older retained history.
    CREDIT_LIMIT = 2500  # Stop before another page; None removes this cap.

    check_parameters(START, END, COINS, BOOK_COINS, BOOK_DAYS, PLAN)
    '''),
    md('''
    ## Fetch, check and write the files

    0xArchive targets one context row per coin each UTC minute; a minute
    can hold none or several. Open interest and funding rows are
    joined on exact coin and timestamp, and a row without a partner
    stops the run. `funding` is the rate observed that minute, not an
    hourly settlement.

    Every page is checked for window bounds, row count, cursor progress
    and row shape before the CSV and JSONL exports are written. API
    pages are cached in `data/cache`. Book pages
    resume one millisecond before the returned cursor, because a `node`
    row and a `venue` row can share a timestamp. Nothing is
    interpolated. For each market and missing context interval, the
    notebook counts distinct `trade_id` values from the trade API.
    '''),
    code('''
    client = Client(cache_dir="data/cache")
    history = History(client, CREDIT_LIMIT)
    summary = collect(
        history, ARCHIVE_LATEST_DAY, START, END, COINS, BOOK_COINS,
        BOOK_DAYS, PLAN,
    )
    print(client.receipt())
    usage = summary["usage"]
    print(f"This run: {usage['http_attempts']:,} HTTP attempts, "
          f"{usage['credits_this_run']:,} credits by page count.")
    '''),
    md('''
    ## See which minutes have data

    Green: at least one row in every one of the day's 1,440 UTC minutes.
    That is not every book message or every 500 ms snapshot. Amber cells
    show how many minutes have no rows. `summary.json` also lists the
    longest gap between rows, book rows by source, book gaps over 1.5
    seconds and the longest gap between `venue` rows. A zero trade count
    means the trade API returned no trades for that market and interval;
    it does not say why context rows are missing.
    '''),
    code('''
    plot(summary, Path("data/coverage.png"))
    write_summary(Path("data/summary.json"), summary)
    display(Image(filename="data/coverage.png", width=780))
    '''),
]

if __name__ == "__main__":
    metadata = {"kernelspec": {
        "display_name": "Python 3", "language": "python", "name": "python3",
    }}
    notebook = nb.v4.new_notebook(cells=cells, metadata=metadata)
    name = "recover_hyperliquid_archive_days.ipynb"
    target = Path(__file__).with_name(name)
    nb.write(notebook, target)
