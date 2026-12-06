"""Measure clusters of reported liquidation fills on Hyperliquid core perpetuals within the requested window.

A cluster is a run of reported fills with no gap longer than --gap-seconds. It is not
proof of a completed cascade: the window edges can split one.

    python liquidation_cascades.py
    python liquidation_cascades.py --coins BTC ETH --days 7
    python liquidation_cascades.py --gap-seconds 30 --threshold-usd 1000000
    python liquidation_cascades.py --coins SOL --days 5
    python liquidation_cascades.py --coins SOL --days 5 --end 2026-12-01   # dated: Build key once older than 30 days

Set OXARCHIVE_API_KEY before running. Run from the repository directory.
"""
import argparse
import json
import math
import time
from pathlib import Path

import numpy as np
import pandas as pd

import oxa

DIRECTIONS = {
    "Close Long": "Long", "Liquidated Cross Long": "Long", "Liquidated Isolated Long": "Long",
    "Close Short": "Short", "Liquidated Cross Short": "Short", "Liquidated Isolated Short": "Short",
}
COLORS = {"Long": oxa.RED, "Short": oxa.GREEN, "Unclassified": oxa.MUTED, "Tie": oxa.INK}
MINUTE = pd.Timedelta(minutes=1)
BUDGET = 2_500


class BudgetClient(oxa.Client):
    def __init__(self):
        super().__init__()
        self.session.hooks["response"].append(lambda response, *args, **kwargs: time.sleep(0.08))

    def get(self, path, params=None, kind="rows"):
        # Both paged routes use at most one credit per page at the limits below.
        if self.credits >= BUDGET:
            raise SystemExit("Credit cap reached. Use fewer coins or a shorter window.")
        return super().get(path, params, kind)


def liquidation_fills(client, coin, start, end):
    fields = ["timestamp", "trade_id", "price", "size", "side", "direction", "tx_hash", "liquidated_user"]
    rows = client.pages(f"/v1/hyperliquid/liquidations/{coin}",
                        {"start": start, "end": end - 1, "limit": 1_000}, kind="rows")
    fills = pd.DataFrame.from_records(rows, columns=fields, coerce_float=False)
    if fills[["timestamp", "trade_id", "price", "size"]].isna().any().any():
        raise ValueError(f"A {coin} liquidation fill is missing its timestamp, trade ID, price or size")
    fills["timestamp"] = pd.to_datetime(fills["timestamp"], utc=True, format="ISO8601")
    for column in ("tx_hash", "liquidated_user"):
        fills[column] = fills[column].astype("string").str.lower()
    in_window = fills["timestamp"].between(pd.to_datetime(start, unit="ms", utc=True),
                                           pd.to_datetime(end, unit="ms", utc=True), inclusive="left")
    returned = len(fills)
    fills = fills.loc[in_window].copy()
    # Exact repeats of a row (for example across page boundaries) are dropped and counted.
    key = fills[fields].astype(str)
    repeats = key.duplicated()
    fills = fills.loc[~repeats].copy()
    # Remaining rows that share a trade ID must agree on price and size.
    values = fills[["price", "size"]].astype(float).assign(trade_id=fills["trade_id"].astype(str))
    conflicts = values.groupby("trade_id")[["price", "size"]].nunique()
    conflicting = conflicts.index[(conflicts > 1).any(axis=1)]
    if len(conflicting):
        example = oxa._token(conflicting[0]) or "not printable"
        raise SystemExit(f"{coin}: trade IDs on rows with different price or size: {len(conflicting):,} "
                         f"(first: {example}). Stopping rather than counting both rows.")
    quality = {"rows_returned": returned, "rows_outside_window": int(returned - in_window.sum()),
               "exact_duplicate_rows_dropped": int(repeats.sum()),
               "trade_ids_on_multiple_rows": int(fills["trade_id"].astype(str).duplicated(keep=False).sum())}
    fills["price"] = fills["price"].astype(float)
    fills["notional"] = fills["price"] * fills["size"].astype(float)
    if not (np.isfinite(fills[["price", "notional"]]) & (fills[["price", "notional"]] > 0)).all().all():
        raise ValueError(f"Non-positive or invalid liquidation price/size for {coin}")
    fills["position"] = fills["direction"].map(DIRECTIONS).fillna("Unclassified")
    return fills.sort_values(["timestamp", "trade_id"], kind="stable"), quality


def candle_closes(client, coin, start, end):
    rows = client.pages(f"/v1/hyperliquid/candles/{coin}",
                        {"start": start, "end": end - 1, "interval": "1m", "limit": 10_000}, kind="candles")
    frame = pd.DataFrame.from_records(rows, columns=["timestamp", "close"])
    frame["timestamp"] = pd.to_datetime(frame["timestamp"], utc=True, format="ISO8601")
    # Reindexing to the minute grid would silently drop these rows, so stop instead.
    if frame["timestamp"].isna().any():
        raise SystemExit(f"A {coin} candle has no timestamp")
    if frame["timestamp"].ne(frame["timestamp"].dt.floor("min")).any():
        raise SystemExit(f"A {coin} candle timestamp is not on a whole UTC minute")
    frame["close"] = frame["close"].astype(float)
    if (frame.groupby("timestamp")["close"].nunique() > 1).any():
        raise ValueError(f"{coin} candles disagree on the close for the same minute")
    closes = frame.drop_duplicates("timestamp").set_index("timestamp")["close"].sort_index()
    if not (np.isfinite(closes) & (closes > 0)).all():
        raise ValueError(f"Non-positive or invalid {coin} candle close")
    return closes


def sum_by_position(fills):
    return fills.groupby("position")["notional"].sum().reindex(list(COLORS)[:3], fill_value=0.0)


def detect_cascades(fills, closes, coin, gap_seconds, threshold):
    groups = fills["timestamp"].diff().gt(pd.Timedelta(seconds=gap_seconds)).cumsum()
    sizes = fills.groupby(groups)["notional"].sum()
    selected = fills.loc[groups.isin(sizes[sizes > threshold].index)]
    for _, cluster in selected.groupby(groups):
        first, last = cluster.iloc[0], cluster.iloc[-1]
        ended = last["timestamp"]
        by_position = sum_by_position(cluster)
        total = float(by_position.sum())
        share = {k.lower(): float(v / total) for k, v in by_position.items()}
        max_sides = by_position[by_position == by_position.max()].index
        result = {
            "coin": coin, "start": first["timestamp"].isoformat(), "end": ended.isoformat(),
            "duration_seconds": (ended - first["timestamp"]).total_seconds(),
            "fill_count": len(cluster), "notional_usd": total, "notional_share": share,
            "dominant_side": max_sides[0] if len(max_sides) == 1 else "Tie",
            "first_fill_price": float(first["price"]), "last_fill_price": float(last["price"]),
            "move_pct": float((last["price"] / first["price"] - 1) * 100),
            "follow_through": {},
        }
        for mins in (15, 60):
            # Use the last candle that has closed by the target, without looking ahead or filling gaps.
            target = (ended + mins * MINUTE).floor("min") - MINUTE
            price = closes.get(target, np.nan)
            result["follow_through"][f"{mins}m"] = {
                "close_usd": float(price) if math.isfinite(price) else None,
                "move_from_end_pct": float((price / last["price"] - 1) * 100) if math.isfinite(price) else None,
            }
        yield result


def market_summary(fills, quality, days, minutes, threshold, closes, cascades):
    # Hashes and users are lowercased in liquidation_fills before grouping.
    hashes = fills["tx_hash"].fillna("")
    groupable = (hashes.str.fullmatch(r"0x[0-9a-f]{64}").fillna(False).astype(bool)
                 & hashes.ne("0x" + "0" * 64) & fills["liquidated_user"].notna())
    with_hash = fills.loc[groupable]
    trades_per_group = with_hash.groupby(["tx_hash", "liquidated_user"])["trade_id"].nunique()
    sides = fills[["side", "direction"]].fillna("(missing)").value_counts()
    return {
        "fill_count": len(fills),
        **quality,
        "notional_usd": float(fills["notional"].sum()),
        "notional_by_position_usd": {k.lower(): float(v) for k, v in sum_by_position(fills).items()},
        "side_direction_counts": [{"side": str(s), "direction": str(d), "count": int(n)}
                                  for (s, d), n in sides.items()],
        "rows_without_valid_hash_or_user": int((~groupable).sum()),
        "nonzero_hash_victim_groups_with_multiple_trade_ids": int((trades_per_group > 1).sum()),
        "max_distinct_trade_ids_per_nonzero_hash_and_victim": int(trades_per_group.max()) if len(trades_per_group) else 0,
        "days_without_reported_fills": int(len(days.difference(fills["timestamp"].dt.floor("D")))),
        "missing_1m_candles": int(len(minutes.difference(closes.index))),
        "first_close_usd": float(closes.iloc[0]) if len(closes) else None,
        "last_close_usd": float(closes.iloc[-1]) if len(closes) else None,
        "cascade_threshold_usd": threshold,
        "cascade_count": len(cascades),
        "missing_follow_through": {lag: sum(c["follow_through"][lag]["close_usd"] is None for c in cascades)
                                   for lag in ("15m", "60m")},
    }


def daily_notional(fills, days):
    daily = fills.groupby([fills["timestamp"].dt.floor("D"), "position"])["notional"].sum().unstack()
    return daily.reindex(index=days, columns=list(COLORS)[:3]).fillna(0)


def market_list(coins):
    coins = list(coins)
    return coins[0] if len(coins) == 1 else ", ".join(coins[:-1]) + " and " + coins[-1]


def draw_charts(out, daily, ranked, start, end):
    plt = oxa.style()
    from matplotlib.ticker import FuncFormatter, PercentFormatter

    last_day = end - pd.Timedelta(milliseconds=1)
    period = f"{start:%b %d} through {last_day:%b %d, %Y} UTC"
    source = f"{period}  ·  Data: 0xArchive REST API"
    fig, axes = plt.subplots(len(daily), 1, figsize=(10, max(3.4, 1.8 * len(daily))), sharex=True, squeeze=False)
    for i, (ax, (coin, totals)) in enumerate(zip(axes.flat, daily.items())):
        bottom = np.zeros(len(totals))
        for pos in list(COLORS)[:3]:
            if pos == "Unclassified" and not any(df[pos].any() for df in daily.values()):
                continue
            values = totals[pos].to_numpy() / 1e6
            ax.bar(totals.index + pd.Timedelta(hours=12), values, width=0.85, bottom=bottom,
                   color=COLORS[pos], label=pos, zorder=3)
            bottom += values
        ax.set_title(coin, fontsize=12, pad=5)
        ax.set_ylabel("USD millions", fontsize=10)
        ax.margins(y=0.12)
        if i < len(daily) - 1:
            ax.tick_params(axis="x", bottom=False)
        oxa.thousands(ax)
    handles, labels = axes[0, 0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper left", bbox_to_anchor=(0.013, 0.945), ncol=3, fontsize=10)
    oxa.date_axis(axes[-1, 0])
    axes[-1, 0].set_xlim(start, end)
    fig.suptitle(f"Hyperliquid daily long and short liquidations | {period}", x=0.02, ha="left", fontsize=15, weight="bold")
    fig.tight_layout(rect=(0, 0, 1, 0.88))
    fig.align_ylabels()
    oxa.source_note(fig, source + "  ·  Independent vertical scales")
    fig.savefig(out / "daily_liquidation_notional.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 5.15))
    ax.set_axis_off()
    ax.set_title(f"Largest Hyperliquid liquidation cascades | {period}\n"
                 f"among {market_list(daily)} core perps")
    if ranked:
        cells = [[c["coin"], pd.Timestamp(c["start"]).strftime("%b %d %H:%M"),
                  f"${c['notional_usd'] / 1e6:,.2f}M", f"{c['move_pct']:+.2f}%", c["dominant_side"],
                  f"{c['duration_seconds'] / 60:,.1f}"] for c in ranked[:10]]
        table = ax.table(cellText=cells, colLabels=["Coin", "Start (UTC)", "Notional (USD)", "Fill price move",
                                                   "Dominant side", "Duration (min)"],
                         cellLoc="left", colLoc="left", bbox=[0, 0.02, 1, 0.95])
        table.auto_set_font_size(False)
        table.set_fontsize(11)
        for (row, col), cell in table.get_celld().items():
            cell.set_edgecolor("white")
            cell.set_facecolor(oxa.GRID if row == 0 else "#F5F6F7" if row % 2 == 0 else "white")
            if row == 0:
                cell.set_text_props(weight="bold")
            if col in (2, 3, 5):
                cell.set_text_props(ha="right")
            if row and col == 4:
                cell.set_text_props(color=COLORS[ranked[row - 1]["dominant_side"]])
    else:
        ax.text(0.5, 0.5, "No clusters exceeded the threshold", ha="center", transform=ax.transAxes)
    fig.tight_layout()
    oxa.source_note(fig, source + "  ·  Fill price move from first to last liquidation")
    fig.savefig(out / "largest_cascades.png")
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(10, 4.9))
    for side in COLORS:
        points = [c for c in ranked if c["dominant_side"] == side]
        if points:
            ax.scatter([c["notional_usd"] / 1e6 for c in points], [c["move_pct"] for c in points],
                       s=24, alpha=0.65, color=COLORS[side], label=side)
    ax.set_title(f"Hyperliquid cascade size vs fill price move | {period}")
    ax.axhline(0, color=oxa.GRID, linewidth=1)
    if ranked:
        ax.set_xscale("log")
        ax.legend(title="Dominant side", fontsize=10, loc="best", markerscale=1.3)
    else:
        ax.text(0.5, 0.5, "No clusters exceeded the threshold", ha="center", transform=ax.transAxes)
    ax.xaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:,.4g}"))
    ax.yaxis.set_major_formatter(PercentFormatter(100))
    markets = ", ".join(daily)
    ax.set_xlabel("Cascade notional (USD millions, log scale)" if ranked else "Cascade notional (USD millions)")
    ax.set_ylabel("First-to-last fill price move (%)")
    fig.tight_layout()
    oxa.source_note(fig, source + f"  ·  {markets}  ·  {len(ranked):,} cascades")
    fig.savefig(out / "cascade_size_vs_price_move.png")
    plt.close(fig)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--coins", nargs="+", default=["BTC", "ETH", "SOL", "HYPE"])
    parser.add_argument("--days", type=int, default=29)
    parser.add_argument("--end", help="UTC end date, YYYY-MM-DD, exclusive (default: today at 00:00 UTC)")
    parser.add_argument("--gap-seconds", type=float, default=60)
    parser.add_argument("--threshold-usd", type=float, help="Override the per-coin 99th percentile cutoff")
    args = parser.parse_args()
    if not 1 <= args.days <= 30 or not math.isfinite(args.gap_seconds) or args.gap_seconds <= 0:
        parser.error("use 1 to 30 days and a positive finite gap")
    if args.threshold_usd is not None and (not math.isfinite(args.threshold_usd) or args.threshold_usd < 0):
        parser.error("threshold must be finite and nonnegative")
    coins = list(dict.fromkeys(coin.upper() for coin in args.coins))
    if not all(coin.isascii() and coin.isalnum() for coin in coins):
        parser.error("use core perpetual symbols, such as BTC or ETH")

    start, end = oxa.window(args.days, args.end)
    start_ts, end_ts = pd.to_datetime([start, end], unit="ms", utc=True)
    minutes = pd.date_range(start_ts, end_ts, freq="min", inclusive="left")
    days = pd.date_range(start_ts, end_ts, freq="D", inclusive="left")
    client = BudgetClient()
    markets, daily, cascades = {}, {}, []
    for coin in coins:
        fills, quality = liquidation_fills(client, coin, start, end)
        closes = candle_closes(client, coin, start, end).reindex(minutes).dropna()
        if args.threshold_usd is None:
            minute_usd = fills.groupby(fills["timestamp"].dt.floor("min"))["notional"].sum()
            threshold = float(np.quantile(minute_usd.reindex(minutes, fill_value=0), 0.99))
        else:
            threshold = args.threshold_usd
        selected = list(detect_cascades(fills, closes, coin, args.gap_seconds, threshold))
        markets[coin] = market_summary(fills, quality, days, minutes, threshold, closes, selected)
        daily[coin] = daily_notional(fills, days)
        cascades.extend(selected)
        print(f"{coin}: {len(fills):,} fills; {len(selected):,} cascades")

    ranked = sorted(cascades, key=lambda c: c["notional_usd"], reverse=True)
    # Daily totals summed across every selected market, by UTC day.
    combined = sum(daily.values())
    combined["Total"] = combined.sum(axis=1)
    daily_rows = [{"date": f"{day:%Y-%m-%d}", **{k.lower(): float(v) for k, v in row.items()}}
                  for day, row in combined.iterrows()]
    peak = max(daily_rows, key=lambda r: r["total"]) if daily_rows else None
    total_notional = sum(m["notional_usd"] for m in markets.values())
    long_notional = sum(m["notional_by_position_usd"]["long"] for m in markets.values())
    out = Path("output")
    out.mkdir(exist_ok=True)
    draw_charts(out, daily, ranked, start_ts, end_ts)
    summary = {
        "window": [oxa.iso(start), oxa.iso(end)], "gap_seconds": args.gap_seconds,
        "threshold_method": "fixed_usd" if args.threshold_usd is not None else "per_coin_p99_all_utc_minutes",
        "fill_count": sum(m["fill_count"] for m in markets.values()),
        "notional_usd": sum(m["notional_usd"] for m in markets.values()),
        "notional_by_position_usd": {p.lower(): sum(m["notional_by_position_usd"][p.lower()] for m in markets.values())
                                     for p in list(COLORS)[:3]},
        # Undefined (null) when no fills were reported.
        "long_share_of_notional_pct": 100 * long_notional / total_notional if total_notional > 0 else None,
        "nonzero_hash_victim_groups_with_multiple_trade_ids": sum(
            m["nonzero_hash_victim_groups_with_multiple_trade_ids"] for m in markets.values()),
        "rows_without_valid_hash_or_user": sum(m["rows_without_valid_hash_or_user"] for m in markets.values()),
        "cascade_count": len(cascades),
        "largest_utc_day_all_selected_markets": {"markets": coins, **peak} if peak else None,
        "daily_notional_usd_all_selected_markets": daily_rows,
        "markets": markets, "top_cascades": ranked[:10],
        "usage": client.receipt(),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(client.receipt())


if __name__ == "__main__":
    main()
