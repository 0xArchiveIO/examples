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
    # Recover days missing from the Hyperliquid public archive

    Fetch Hyperliquid core perpetuals from the 0xArchive REST API. The
    default starts after the last reported archive day ([issue #192](
    https://github.com/hyperliquid-dex/node/issues/192)) and ends at today's
    UTC midnight, exclusive. Change the dates or symbols below. No S3
    requests are made. Install with `pip install -r requirements.txt`, then
    set `OXARCHIVE_API_KEY` in your environment or this folder's `.env`.

    These are **0xArchive observations, not the original archive bytes**.
    The context CSV uses the archive's column order. Time is exported to
    UTC seconds for the importer, after the exact millisecond join. The L2
    JSONL uses the inner `l2Book` shape plus `source`. `venue` identifies the
    venue-message lineage; `node` identifies the node-derived 500 ms grid.
    The API does not return the original outer time, version, or channel.
    Keep recovered files local; API access does not grant redistribution.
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
    COINS = ["BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE"]
    BOOK_COINS = ["BTC"]
    BOOK_DAYS = None  # None = whole window; integer = most recent N days
    PLAN = "free"  # Set "paid" with a paid key for older retained history.
    CREDIT_LIMIT = 2500  # Stop before another page; None removes this cap.

    check_parameters(START, END, COINS, BOOK_COINS, BOOK_DAYS, PLAN)
    '''),
    md('''
    ## Fetch, validate, and write archive-like data

    Open interest and funding are polled near UTC minute +5 seconds.
    Join them on the exact `(symbol, timestamp)`, not the minute bucket.
    Unmatched counts are printed and a mismatch stops the run. Funding
    here is an observation, not an hourly settlement.

    Pages use inclusive wire end `end - 1 ms` and send `start - 1 ms` to
    include observations exactly at the requested start. Validate bounds,
    count, cursor progress, and row shape before publishing files under
    `data/`. For L2, resume one millisecond before the returned timestamp
    cursor and re-read its entire last group: a node and venue row can
    share a timestamp. Nothing is interpolated. For missing context
    minutes, query trades over the same half-open interval and count
    distinct `trade_id` values, not both fill legs.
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

    A green cell means at least one observation in each of the 1,440 UTC
    minutes, not uninterrupted 500 ms coverage or every venue event.
    Amber labels count missing minutes. The JSON summary also reports
    the largest inter-row gap, book source counts, merged gaps above
    1,500 ms, and the largest gap between venue-sourced rows. No trade
    rows are shown or committed. A zero count for a context gap reports
    what the API returned; it does not identify the cause of a pause.
    '''),
    code('''
    plot(summary, Path("coverage.png"))
    write_summary(Path("summary.json"), summary)
    display(Image(filename="coverage.png", width=780))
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
