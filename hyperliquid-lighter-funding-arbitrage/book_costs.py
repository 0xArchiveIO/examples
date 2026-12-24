"""Price a fixed-direction funding spread with order book fills on both venues.

    python book_costs.py                    # top 15, $10,000 per leg, 29 full UTC days
    python book_costs.py --coins XMR STRK --notional 25000

The first nonzero settled spread sets the direction: short the venue with the higher rate. The
model enters one hour later and closes just before the window ends. All four fills walk 0xArchive historical order books.
Set OXARCHIVE_API_KEY first. Raw responses go only to data/cache/.
"""
import argparse
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
from urllib.parse import quote

import pandas as pd

import funding_arbitrage as example
import oxa
from settlements import HOUR, Settlements

D = Decimal
HL, LT = example.VENUES
DEPTH = 1000
MAX_BOOK_AGE = 60_000    # ms
MAX_ORACLE_AGE = 180_000  # ms


def ms(value):
    t = pd.Timestamp(value)
    if pd.isna(t) or t.tzinfo is None:
        raise ValueError("missing UTC timestamp")
    return t.value // 1_000_000


def number(value):
    n = D(str(value))
    if not n.is_finite():
        raise ValueError("non-finite number")
    return n


def raw_rows(client, venue, dataset, coin, start, end):
    return client.pages(f"/v1/{venue}/{dataset}/{quote(coin, safe='')}",
                        {"start": start, "end": end - 1, "limit": 1000})


def direction(rates, start, end):
    """+1 is short Hyperliquid/long Lighter; -1 reverses the position."""
    for hour in range(start, end - 2 * HOUR, HOUR):  # Leaves at least one settlement after entry.
        spread = round(rates[HL][hour] - rates[LT][hour], example.SIGN_DECIMALS)
        if spread:
            return hour + HOUR, 1 if spread > 0 else -1
    return None


class Unscored(ValueError):
    pass


@dataclass(frozen=True)
class Book:
    timestamp: int
    mid: Decimal
    bids: tuple
    asks: tuple


def parse_book(data, timestamp):
    try:
        captured = ms(data["timestamp"])
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        raise Unscored("missing or invalid book time") from None
    age = timestamp - captured
    if age < 0:
        raise Unscored(f"book is after trade instant ({-age / 1000:.3f} s)")
    if age > MAX_BOOK_AGE:
        raise Unscored(f"book is stale ({age / 1000:.3f} s old)")
    try:
        sides = [tuple((number(row["px"]), number(row["sz"])) for row in data[side]) for side in ("bids", "asks")]
        bids, asks = sides
        if (not bids or not asks or bids[0][0] > asks[0][0] or
            any(p <= 0 or q <= 0 for side in sides for p, q in side) or
            any(a[0] <= b[0] for a, b in zip(bids, bids[1:])) or
            any(a[0] >= b[0] for a, b in zip(asks, asks[1:]))):
            raise ValueError("empty, crossed, unordered or invalid levels")
    except (KeyError, ValueError, TypeError, InvalidOperation) as exc:
        raise Unscored(f"invalid book levels ({exc})") from None
    return Book(captured, (bids[0][0] + asks[0][0]) / 2, bids, asks)


def book(client, venue, coin, timestamp):
    path = f"/v1/{venue}/orderbook/{quote(coin, safe='')}"
    params = {"timestamp": timestamp}
    if venue == HL:
        path += "/l2"
        params["depth"] = DEPTH
    try:
        data = client.get(path, params, kind="flat")["data"]
    except SystemExit as exc:
        if str(exc).startswith("HTTP 404 "):
            raise Unscored("no archived book (HTTP 404)") from None
        raise
    return parse_book(data, timestamp)


def walk(levels, size):
    """Total quote notional for an exact base quantity, taking levels in order."""
    left, quote_value = size, D(0)
    for price, available in levels:
        take = min(left, available)
        quote_value += take * price
        left -= take
        if not left:
            return quote_value
    raise Unscored("insufficient returned depth")


def funding_per_base(client, coin, rates, entry, end, sign):
    """Settled spread times the last Hyperliquid oracle price at or before each hour, for both legs."""
    samples = sorted((ms(row["timestamp"]), number(row["oracle_price"])) for row in
                     raw_rows(client, HL, "prices", coin, entry, end) if row.get("oracle_price"))
    times = [t for t, _ in samples]
    total = D(0)
    for hour in range(entry + HOUR, end, HOUR):
        i = bisect_right(times, hour)
        if not i or hour - times[i - 1] > MAX_ORACLE_AGE:
            raise Unscored(f"no oracle price within 3 minutes before {oxa.iso(hour)}")
        total += sign * (number(rates[HL][hour]) - number(rates[LT][hour])) * samples[i - 1][1]
    return total


def amounts(parts, usd):
    result = {}
    for unit, scale in (("usd", D(1)), ("bp", 10000 / usd)):
        values = {k: (v * scale).quantize(D("0.000001")) for k, v in parts.items()}
        values["after_fees_only"] = values["funding"] + values["fees"]
        values["net"] = sum(values[k] for k in parts)
        result[unit] = {k: format(v, "f") for k, v in values.items()}
    return result


def score(books, sign, usd, fees, funding):
    q = usd / ((books["entry", HL].mid + books["entry", LT].mid) / 2)
    fee, cost, gap = D(0), D(0), D(0)
    for when, venue, buy in (("entry", HL, sign < 0), ("entry", LT, sign > 0),
                             ("exit", HL, sign > 0), ("exit", LT, sign < 0)):
        b = books[when, venue]
        try:
            value = walk(b.asks if buy else b.bids, q)
        except Unscored as exc:
            raise Unscored(f"{when} {venue} {'buy' if buy else 'sell'}: {exc}") from None
        fee -= value * fees[venue] / 10000
        cost += (q * b.mid - value) * (1 if buy else -1)
        gap += q * b.mid * (-1 if buy else 1)
    return amounts({"funding": q * funding, "fees": fee, "book_cost": cost, "price_gap": gap}, usd), q


def chart(summary, usd):
    plt = oxa.style()
    data = {c: r["bp"] for c, r in summary["sizes"][str(usd)]["markets"].items() if "bp" in r}
    coins = sorted(data, key=lambda c: D(data[c]["net"]))
    fig, ax = plt.subplots(figsize=(6, 2.4 + 0.5 * len(coins)))
    y = range(len(coins))
    fees_only = [float(data[c]["after_fees_only"]) for c in coins]
    net = [float(data[c]["net"]) for c in coins]
    ax.barh([j + 0.24 for j in y], fees_only, height=0.3, color="#9ba19a", label="Funding minus fees")
    ax.barh([j - 0.16 for j in y], net, height=0.42, color=oxa.GREEN, label="Net: book cost and price gap included")
    for j, v in enumerate(net):
        ax.annotate(f"{v:+.0f}".replace("-", "\u2212"), (v, j - 0.2), xytext=(4 if v > 0 else -4, 0), textcoords="offset points",
                    va="center", ha="left" if v > 0 else "right", fontsize=12)
    ax.margins(x=0.14)
    ax.axvline(0, color=oxa.MUTED, lw=0.75)
    ax.grid(False, axis="y")
    ax.grid(True, axis="x", color=oxa.GRID)
    ax.set_axisbelow(True)
    ax.set_yticks(list(y), coins)
    ax.tick_params(labelsize=12.5)
    oxa.thousands(ax, "x")
    ax.set_xlabel("Basis points of one leg", fontsize=12.5)
    ax.set_title(f"Hyperliquid and Lighter funding spread\nafter costs, ${usd:,} per leg", pad=54, fontsize=15)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), borderaxespad=0.2, ncol=1, fontsize=12.5)
    fig.tight_layout()
    start, end = (pd.Timestamp(t) for t in summary["window"])
    last = end - pd.Timedelta(days=1)
    oxa.source_note(fig, f"{start:%b} {start.day} through {last:%b} {last.day}, {last.year} (UTC). Simulated fills on\n"
                         "0xArchive order books; settled rates from venue APIs.")
    fig.savefig(example.OUTPUT / "book_costs.png")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description="Price a fixed-direction funding spread with order book fills.")
    parser.add_argument("--notional", type=int, default=10_000, help="Target USD per leg; 1,000 and 100,000 always run too")
    args = example.parse_args(parser)
    if args.notional <= 0:
        parser.error("--notional must be positive")
    start, end = oxa.window(args.days, args.end)
    client = example.client_with_pacing()
    venues = Settlements(client.cache_dir)
    for name in ("book_costs.json", "book_costs.png"):
        (example.OUTPUT / name).unlink(missing_ok=True)  # A run that stops early must not leave older results.
    markets, _ = example.select_markets(client, args.coins, args.top, end)
    if not markets:
        raise SystemExit("No exact pairs with positive day volume and comparable closes.")
    sizes = sorted({1_000, args.notional, 100_000})
    fees = dict(zip(example.VENUES, map(number, (args.hl_fee_bps, args.lighter_fee_bps))))
    summary = {
        "window": [oxa.iso(start), oxa.iso(end)], "fee_bps_per_fill": {v: str(f) for v, f in fees.items()},
        "position": "equal base size on both legs: USD per leg divided by the average of the two entry mids",
        "books": {HL: f"/v1/hyperliquid/orderbook/{{symbol}}/l2, depth {DEPTH}", LT: "/v1/lighter/orderbook/{symbol}",
                  "max_age_seconds": MAX_BOOK_AGE // 1000, "exit": "1 ms before the window ends"},
        "funding": "settled rates after entry and before the window ends, at the last archived Hyperliquid oracle price",
        "sizes": {str(s): {"markets": {}} for s in sizes},
    }
    for coin in markets:
        rows = {s: summary["sizes"][str(s)]["markets"].setdefault(coin, {}) for s in sizes}
        try:
            rates = venues.rates(coin, start, end)
            missing = [h for h in range(start, end, HOUR) if h not in rates[HL] or h not in rates[LT]]
            if missing:
                raise Unscored(f"no settled rate on both venues at {oxa.iso(missing[0])}")
            signal = direction(rates, start, end)
            if signal is None:
                raise Unscored("no nonzero settled spread early enough to hold a position")
            entry, sign = signal
            books = {(when, v): book(client, v, coin, t) for when, t in (("entry", entry), ("exit", end - 1))
                     for v in example.VENUES}
            funding = funding_per_base(client, coin, rates, entry, end, sign)
        except Unscored as exc:
            for row in rows.values():
                row["reason"] = str(exc)
            continue
        for size, row in rows.items():
            row.update(entry=oxa.iso(entry), settlements=(end - entry) // HOUR - 1, direction="short Hyperliquid, long Lighter" if sign > 0
                       else "long Hyperliquid, short Lighter")
            try:
                row.update(score(books, sign, D(size), fees, funding)[0])
            except Unscored as exc:
                row["reason"] = str(exc)
    for size, info in summary["sizes"].items():
        scored = {c: r["usd"] for c, r in info["markets"].items() if "usd" in r}
        for c, r in info["markets"].items():
            if "reason" in r:
                print(f"Not scored: {c} at ${int(size):,} ({r['reason']})")
        info.update(scored=len(scored), positive_after_fees=sum(D(r["after_fees_only"]) > 0 for r in scored.values()),
                    positive_net=sum(D(r["net"]) > 0 for r in scored.values()))
        print(f"${int(size):,} per leg: {info['positive_net']} of {info['scored']} positive after fees, books and price gap")
    summary["usage"] = client.receipt()
    example.OUTPUT.mkdir(exist_ok=True)
    (example.OUTPUT / "book_costs.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    if summary["sizes"][str(args.notional)]["scored"]:
        chart(summary, args.notional)
    print(summary["usage"])


if __name__ == "__main__":
    main()
