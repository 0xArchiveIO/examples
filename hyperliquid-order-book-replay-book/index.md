# Rebuilding a Hyperliquid order book

An order book is the list of resting bids and asks on a market, and on a busy crypto perpetual it changes many times a second. This short book rebuilds one hour of it from a starting snapshot of every resting order and the recorded changes that follow, then checks the result against a later snapshot.

The data is 0xArchive's capture of the Hyperliquid BTC perpetual book from 14:00 to 15:00 UTC on November 10, 2026, part of a free market data sample on [Hugging Face](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample) and [Kaggle](https://www.kaggle.com/datasets/oxarchive/hyperliquid-lighter-market-data-sample). The notebook downloads four Parquet files (about 38 MB) from a fixed Hugging Face revision, with no account or key.

The chapter shows how to:

- read an order-level snapshot and a stream of order changes
- apply new, update and remove events in block and sequence order
- compare the rebuilt book with the 15:00 snapshot by order ID, side, price and size
- derive the best bid, best ask and spread at every second of the hour
- compare those quotes with the sample's top-10 book, recorded every 10 seconds

To build it yourself, clone [the examples repository](https://github.com/0xArchiveIO/examples/tree/main/hyperliquid-order-book-replay-book), run `pip install -r requirements.txt` in that folder, then `jupyter-book build --html --execute` (tested with Python 3.12; Jupyter Book 2 also needs Node.js).

The sample is published under the [0xArchive Data License](https://0xarchive.io/policies/data-license), which allows research and product use but not republishing the raw files. The code in this book is MIT licensed.
