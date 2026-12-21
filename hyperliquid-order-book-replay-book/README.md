# Rebuild a Hyperliquid order book from the free sample

A short [Jupyter Book](https://jupyterbook.org) that rebuilds one hour of the Hyperliquid BTC perpetual order book, order by order: it starts from a snapshot of every resting order at 14:00 UTC on November 10, 2026, applies 4,302,699 recorded changes in block and sequence order, and compares the result with the 15:00 snapshot. All 60,922 orders match by ID, side, price and size, and the rebuilt best bid and ask match the sample's 10-second top-of-book series at all 360 marks.

Read it online: [0xarchiveio.github.io/examples/hyperliquid-order-book-replay-book](https://0xarchiveio.github.io/examples/hyperliquid-order-book-replay-book/)

<img alt="Hyperliquid BTC perpetual mid price and spread, rebuilt every second from order changes, 14:00 to 15:00 UTC on November 10, 2026" src="thumbnail.png" width="560">

## Run it

No account or API key. The notebook downloads four Parquet files (about 38 MB) from a fixed revision of the [free market data sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample).

```bash
git clone https://github.com/0xArchiveIO/examples
cd examples/hyperliquid-order-book-replay-book
python -m pip install -r requirements.txt
jupyter-book build --html --execute
```

Jupyter Book 2 also needs Node.js. The built site is in `_build/html`. Tested with Python 3.12.

## What the checks show

The rebuilt book matches the 15:00 snapshot on every order, and its best bid and ask match the 10-second series at every mark. They do not prove that every intermediate state matches the exchange between those checkpoints.

## More

- [L4 Book at a Chosen Time](../l4-book-at-a-chosen-time/) rebuilds the book at any recent moment through the 0xArchive API.
- [Order Book Features](../orderbook-features/) builds spread, depth and imbalance tables from the same sample.

Code: [MIT](../LICENSE). Data: [0xArchive Data License](https://0xarchive.io/policies/data-license).
