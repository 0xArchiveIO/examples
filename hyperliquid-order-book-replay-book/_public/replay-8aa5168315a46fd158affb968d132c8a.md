---
kernelspec:
  name: python3
  display_name: Python 3
---

# One hour, order by order

## Download the files

The replay uses three files: the book at 14:00 UTC, the book at 15:00 UTC and every recorded change in between. A fourth file holds the day's top 10 price levels every 10 seconds, which we use to check the rebuilt quotes.

```{code-cell} python
import pathlib, urllib.request
import pandas as pd

REVISION = "419da4378045b1669db4564db0197e014396fdec"  # fixed sample revision
BASE = ("https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample"
        f"/resolve/{REVISION}/hyperliquid")
FILES = {
    "start":   "l4_orderbook/BTC/2026-11-10T1400Z.parquet",
    "end":     "l4_orderbook/BTC/2026-11-10T1500Z.parquet",
    "changes": "l4_order_changes/BTC/2026-11-10T1400Z-1500Z.parquet",
    "top10":   "orderbook_top10_10s/BTC/2026-11-10.parquet",
}
data = pathlib.Path("data")
data.mkdir(exist_ok=True)
paths = {}
for name, rel in FILES.items():
    dest = data / rel.replace("/", "_")
    if not dest.exists():
        urllib.request.urlretrieve(f"{BASE}/{rel}", dest)
    paths[name] = dest

start = pd.read_parquet(paths["start"])
end = pd.read_parquet(paths["end"])
changes = pd.read_parquet(paths["changes"]).sort_values(["block_number", "seq"], kind="stable")
print(f"14:00 book: {len(start):,} orders")
print(f"15:00 book: {len(end):,} orders")
print(f"changes:    {len(changes):,}")
```

## What a row looks like

Each snapshot row is one resting order: its order ID, side (`B` bid, `A` ask), price and size. Each change row adds an order (`new`), changes its price or size (`update`) or takes it off the book (`remove`). We apply changes in ascending `block_number`, then `seq`.

```{code-cell} python
cols = ["oid", "side", "price", "size"]
display(start[cols].head(3))
display(changes[["block_number", "seq", "timestamp", "oid", "side", "price", "diff_type", "new_size"]].head(5))
changes["diff_type"].value_counts().rename("rows").to_frame()
```

Before replaying, check the assumptions the replay relies on: known event types, unique order IDs in each snapshot, and change timestamps that stay inside the hour and never go backwards in block order.

```{code-cell} python
hour_start = pd.Timestamp("2026-11-10T14:00:00Z")
hour_end = hour_start + pd.Timedelta(hours=1)
ts = pd.to_datetime(changes["timestamp"], utc=True, format="ISO8601")

assert changes["diff_type"].isin(["new", "update", "remove"]).all()
assert start["oid"].is_unique and end["oid"].is_unique
assert ts.notna().all() and ((ts >= hour_start) & (ts < hour_end)).all()
assert ts.is_monotonic_increasing
second = ((ts - hour_start) // pd.Timedelta(seconds=1)).astype(int)
print("assumptions hold")
```

## Apply every change

The book is a dictionary from order ID to side, price and size. A `new` adds an order, an `update` replaces its price and size, a `remove` deletes it. We also count orders at each price level, so the highest bid and lowest ask are available at any moment. At each second boundary we record the quote after every change stamped before that boundary.

```{code-cell} python
from collections import Counter

orders = {}
level_count = {"B": Counter(), "A": Counter()}

def add(oid, side, price, size):
    if oid in orders:
        raise ValueError(f"duplicate order ID {oid}")
    orders[oid] = (side, price, size)
    level_count[side][price] += 1

def remove(oid):
    side, price, _ = orders.pop(oid)
    level_count[side][price] -= 1
    if level_count[side][price] == 0:
        del level_count[side][price]

def quote():
    return max(level_count["B"]), min(level_count["A"])

for oid, side, price, size in start[cols].itertuples(index=False):
    add(oid, side, price, size)

quotes = []   # (seconds after 14:00, best bid, best ask)
boundary = 1
for oid, side, price, kind, new_size, sec in zip(
        changes["oid"], changes["side"], changes["price"],
        changes["diff_type"], changes["new_size"], second):
    while boundary <= sec:
        quotes.append((boundary, *quote()))
        boundary += 1
    if kind == "new":
        add(oid, side, price, new_size)
    elif kind == "update":
        remove(oid)
        add(oid, side, price, new_size)
    else:
        remove(oid)
while boundary <= 3600:
    quotes.append((boundary, *quote()))
    boundary += 1

quotes = pd.DataFrame(quotes, columns=["second", "best_bid", "best_ask"])
quotes["time"] = hour_start + pd.to_timedelta(quotes["second"], unit="s")
quotes["mid"] = (quotes["best_bid"] + quotes["best_ask"]) / 2
quotes["spread"] = quotes["best_ask"] - quotes["best_bid"]
print(f"orders resting after the last change: {len(orders):,}")
```

## Check against the 15:00 snapshot

If every change was applied correctly, the rebuilt book equals the sample's 15:00 snapshot on every order: same ID, side, price and size.

```{code-cell} python
rebuilt = pd.DataFrame([(o, *v) for o, v in orders.items()], columns=cols)
check = rebuilt.merge(end[cols], on="oid", how="outer", suffixes=("_rebuilt", "_snapshot"),
                      indicator=True, validate="one_to_one")
same = (
    (check["_merge"] == "both")
    & (check["side_rebuilt"] == check["side_snapshot"])
    & (check["price_rebuilt"] == check["price_snapshot"])
    & (check["size_rebuilt"] == check["size_snapshot"])
)
print(f"orders in rebuilt book:   {len(rebuilt):,}")
print(f"orders in 15:00 snapshot: {len(end):,}")
print(f"identical orders:         {same.sum():,}")
print(f"mismatches:               {(~same).sum():,}")
assert same.all()
```

## Mid price and spread

```{code-cell} python
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

plt.rcParams.update({"font.size": 11})
fig, (top, bottom) = plt.subplots(2, 1, figsize=(9, 5.5), sharex=True, height_ratios=[3, 1.4])
top.plot(quotes["time"], quotes["mid"], lw=1.3, color="#1f1f1f")
top.set_ylabel("mid price, USD")
top.set_title("Hyperliquid BTC perpetual, Nov 10 2026, 14:00 to 15:00 UTC", loc="left", fontsize=12)
bottom.step(quotes["time"], quotes["spread"], where="post", lw=1.0, color="#b4442f")
bottom.set_ylabel("spread, USD")
bottom.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
for ax in (top, bottom):
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", color="#e6e6e6", lw=0.8)
fig.tight_layout()
plt.show()
```

## Check against the 10-second top-of-book series

The sample also includes the top 10 price levels every 10 seconds. At each 10-second mark from 14:00:10 to 15:00:00, its best bid and ask should equal the rebuilt quote.

```{code-cell} python
top10 = pd.read_parquet(paths["top10"])
top10["time"] = pd.to_datetime(top10["timestamp"], utc=True, format="ISO8601")
expected = pd.date_range(hour_start + pd.Timedelta(seconds=10), hour_end, freq="10s")
marks = top10[top10["time"].isin(expected)].sort_values("time").set_index("time")
assert marks.index.equals(expected)
marks["bid"] = [float(levels[0]["px"]) for levels in marks["bids"]]
marks["ask"] = [float(levels[0]["px"]) for levels in marks["asks"]]

at_mark = quotes.set_index("time").loc[expected]
agree = (at_mark["best_bid"] == marks["bid"]) & (at_mark["best_ask"] == marks["ask"])
print(f"10-second marks:        {len(agree)}")
print(f"best bid and ask agree: {agree.sum()}")
assert len(agree) == 360 and agree.all()
```

## What the checks show

The rebuilt book matches the 15:00 snapshot on every order, and its best bid and ask match the 10-second series at every mark. They do not prove that every intermediate state matches the exchange between those checkpoints.

The same snapshot-and-changes format supports work on queue position, order lifetimes and how depth recovers after large trades.
