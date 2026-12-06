"""Chart hourly Hyperliquid core perp funding and open interest.

    python funding_history.py                          # top 25, 29 full UTC days
    python funding_history.py --coins BTC ETH SOL      # explicit core symbols
    python funding_history.py --top 10 --days 14
    python funding_history.py --coins kPEPE --days 7

Set OXARCHIVE_API_KEY first. Raw responses go only to data/cache/.
"""
import argparse
import json
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd

import oxa

BASE = "/v1/hyperliquid"
HOUR = 3_600_000
ANNUAL_PERCENT = 24 * 365 * 100
OUTPUT = Path("output")


def client_with_pacing():
    client = oxa.Client()
    get = client.session.get

    def paced_get(*args, **kwargs):
        time.sleep(0.08)  # Applies to network requests and retries, not cache hits.
        return get(*args, **kwargs)

    client.session.get = paced_get
    return client


def rows(client, kind, coin, start, end, interval="1h"):
    path = f"{BASE}/{kind}/{quote(coin, safe='')}"
    params = {"start": start, "end": end - 1, "limit": 1000, "interval": interval}
    return list(client.pages(path, params, kind="candles" if kind == "candles" else "rows"))


def timestamp(ms):
    return pd.Timestamp(ms, unit="ms", tz="UTC")


def series(rows_, field):
    if not rows_:
        return pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
    frame = pd.DataFrame(rows_)
    index = pd.to_datetime(frame["timestamp"], utc=True, format="ISO8601")
    result = pd.Series(pd.to_numeric(frame[field]).to_numpy(dtype=float), index=index)
    if result.index.has_duplicates or np.isinf(result).any():
        raise ValueError(f"Invalid data for {field}: duplicate timestamps or infinite values")
    return result.sort_index()


def hourly(client, kind, coin, field, start, end, index):
    result = series(rows(client, kind, coin, start, end), field)
    if not result.index.isin(index).all():
        raise ValueError(f"Unexpected bucket timestamp for {coin} {kind}")
    return result.reindex(index)


def select_markets(client, coins, top, end):
    instruments = client.get(f"{BASE}/instruments", kind="flat")["data"]
    core = {row["name"]: row["is_active"] for row in instruments if row["instrument_type"] == "perp"}
    if coins:
        unknown = set(coins) - core.keys()
        if unknown:
            raise SystemExit(f"Unknown Hyperliquid core perp(s): {', '.join(sorted(unknown))}")
        return dict.fromkeys(coins), None, []
    volumes, unranked = {}, []
    for coin, active in sorted(core.items()):
        if not active:
            continue
        candle = series(rows(client, "candles", coin, end - oxa.DAY_MS, end, "1d"), "quote_volume")
        value = candle.get(timestamp(end - oxa.DAY_MS))
        if value is None or not np.isfinite(value) or value <= 0:
            unranked.append(coin)
        else:
            volumes[coin] = float(value)
    ranked = sorted(volumes, key=lambda coin: (-volumes[coin], coin))[:top]
    return {coin: volumes[coin] for coin in ranked}, sum(core.values()), unranked


def funding_probe(client, start, end):
    raw = series(rows(client, "funding", "BTC", start, end, None), "funding_rate")
    hourly_ = series(rows(client, "funding", "BTC", start, end), "funding_rate")
    raw_by_hour = raw.groupby(raw.index.floor("h"))
    expected = (end - start) // HOUR
    counts = raw_by_hour.size()
    base = {"window": [oxa.iso(start), oxa.iso(end)], "expected_hours": int(expected), "raw_rows": len(raw),
            "hours_with_raw_rows": len(counts),
            "raw_rows_per_hour_min": int(counts.min()) if len(counts) else 0,
            "raw_rows_per_hour_max": int(counts.max()) if len(counts) else 0,
            "tolerance_fraction": 1e-13}
    compared = pd.concat({"hourly": hourly_, "mean": raw_by_hour.mean(), "last": raw_by_hour.last()}, axis=1).dropna()
    base["complete"] = len(compared) == expected
    if compared.empty:
        return {**base, "compared_hours": 0}
    mean_equal = np.isclose(compared.hourly, compared["mean"], atol=1e-13, rtol=0)
    last_equal = np.isclose(compared.hourly, compared["last"], atol=1e-13, rtol=0)
    return {
        **base, "compared_hours": len(compared),
        "matches_raw_mean": int(mean_equal.sum()), "matches_last_raw_value": int(last_equal.sum()),
        "max_abs_error_vs_raw_mean_fraction": float((compared.hourly - compared["mean"]).abs().max()),
    }


def number(value):
    return float(value) if pd.notna(value) else None


def market_summary(funding, oi):
    f, o = funding.dropna(), oi.dropna()
    first, last = (o.iloc[0], o.iloc[-1]) if len(o) else (np.nan, np.nan)
    hour = "%Y-%m-%d %H:%M UTC"
    return {
        "funding_hours": len(f), "funding_hours_missing": len(funding) - len(f),
        "positive_funding_hours": int(f.gt(0).sum()),
        "avg_annualized_funding_pct": number(f.mean()),
        "min_annualized_funding_pct": number(f.min()),
        "max_annualized_funding_pct": number(f.max()),
        "share_of_observed_hours_positive": number(f.gt(0).mean()),
        "oi_hours": len(o), "oi_hours_missing": len(oi) - len(o),
        "oi_first_observed_utc": o.index[0].strftime(hour) if len(o) else None,
        "oi_last_observed_utc": o.index[-1].strftime(hour) if len(o) else None,
        "oi_first_usd": number(first), "oi_last_usd": number(last),
        # A change needs two distinct observations and a positive starting value.
        "oi_change_pct": number(100 * (last / first - 1)) if len(o) >= 2 and first > 0 else None,
    }


def charts(funding, oi, focus, start, end, days):
    plt = oxa.style()
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.dates import date2num
    from matplotlib.ticker import MaxNLocator

    last_day = end - pd.Timedelta(days=1)
    source = f"{start:%b %-d} through {last_day:%b %-d, %Y} (UTC) · Source: 0xArchive REST API."

    def save(fig, name, detail):
        fig.tight_layout(rect=(0, 0, 1, 0.98))
        oxa.source_note(fig, source + " " + detail)
        fig.savefig(OUTPUT / name)
        plt.close(fig)

    def dates(ax):
        oxa.date_axis(ax)
        if days < 8:
            from matplotlib.dates import AutoDateLocator, DateFormatter
            ax.xaxis.set_major_locator(AutoDateLocator(minticks=3, maxticks=6))
            ax.xaxis.set_major_formatter(DateFormatter("%b %d" if days > 2 else "%b %d %H:%M"))
        ax.set_xlim(start, end)

    daily = funding.resample("1D").mean().T
    cmap = LinearSegmentedColormap.from_list("funding", [oxa.RED, "#FFFFFF", oxa.GREEN])
    cmap.set_bad("#D1D5DB")
    lim = max(float(np.nanpercentile(np.abs(daily), 95)), 0.01)
    fig, ax = plt.subplots(figsize=(10, max(3.8, 1.8 + 0.23 * len(daily))))
    heat = ax.imshow(daily.to_numpy(), aspect="auto", interpolation="none", cmap=cmap,
                     vmin=-lim, vmax=lim, extent=(date2num(start), date2num(end), len(daily) - 0.5, -0.5))
    ax.set_yticks(range(len(daily)), daily.index, fontsize=9)
    ax.grid(False)
    ax.set_title(f"Hyperliquid daily average funding · {days} days")
    dates(ax)
    scale = fig.colorbar(heat, ax=ax, pad=0.025, extend="both")
    scale.set_label("Annualized funding (%)")
    if lim < 10:
        from matplotlib.ticker import StrMethodFormatter
        scale.ax.yaxis.set_major_formatter(StrMethodFormatter("{x:,.2f}" if lim < 1 else "{x:,.1f}"))
    else:
        oxa.thousands(scale.ax)
    save(fig, "daily_funding_heatmap.png",
         "Cells average the hours observed that day; gray: no observations.\n"
         f"Color limit: the larger of 0.01 and the 95th percentile of absolute daily means ({lim:,.2f}).")

    means = funding.mean().dropna().sort_values()
    fig, ax = plt.subplots(figsize=(10, max(3.8, 1.8 + 0.22 * len(means))))
    ax.barh(means.index, means, color=np.where(means.ge(0), oxa.GREEN, oxa.RED), height=0.72)
    ax.set_title(f"Hyperliquid funding by market · {days}-day averages")
    ax.set_xlabel("Average annualized funding (%)")
    ax.grid(False, axis="y")
    ax.grid(True, axis="x", color=oxa.GRID)
    ax.set_axisbelow(True)
    ax.axvline(0, color=oxa.MUTED, linewidth=0.75)
    oxa.thousands(ax, "x")
    ax.xaxis.set_major_locator(MaxNLocator(integer=True, nbins=7))
    if len(means) <= 3 and means.abs().max() < 2:
        from matplotlib.ticker import StrMethodFormatter
        ax.xaxis.set_major_formatter(StrMethodFormatter("{x:,.2f}"))
        ax.xaxis.set_major_locator(MaxNLocator(nbins=5))
    ax.tick_params(axis="y", labelsize=9)
    save(fig, "ranked_funding.png", "Observed hourly rates × 24 × 365; simple annualization.")

    fig, (ax, bottom) = plt.subplots(2, 1, figsize=(10, 5.8), sharex=True)
    ax.plot(funding.index, funding[focus], color=oxa.GREEN, linewidth=0.9)
    ax.axhline(0, color=oxa.MUTED, linewidth=0.7)
    ax.set_ylabel("Funding\n(% annualized)")
    ax.set_title(f"{focus} funding and open interest on Hyperliquid · {days} days")
    oxa.thousands(ax)
    bottom.plot(oi.index, oi[focus] / 1e6, color=oxa.AMBER, linewidth=1)
    bottom.set_ylabel("One-sided OI\n(USD millions)")
    oxa.thousands(bottom, prefix="$")
    dates(bottom)
    save(fig, "funding_and_open_interest.png", "API hourly (interval=1h) funding and one-sided open interest.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--coins", nargs="+", help="Space- or comma-separated core symbols (case sensitive)")
    ap.add_argument("--top", type=int, default=25, help="Markets by quote volume on the final full UTC day")
    ap.add_argument("--days", type=int, default=29)
    ap.add_argument("--end", help="Exclusive UTC end date, YYYY-MM-DD (default: today)")
    args = ap.parse_args()
    if args.top < 1 or not 1 <= args.days <= 30:
        ap.error("--top must be positive and --days must be between 1 and 30")
    if args.end:
        from datetime import date
        try:
            valid = date.fromisoformat(args.end).isoformat() == args.end
        except ValueError:
            valid = False
        if not valid:
            ap.error("--end must be YYYY-MM-DD")
    coins = [coin.strip() for entry in (args.coins or []) for coin in entry.split(",") if coin.strip()]
    if args.coins and not coins:
        ap.error("--coins needs at least one symbol")

    started = time.monotonic()
    start, end = oxa.window(args.days, args.end)
    index = pd.date_range(timestamp(start), timestamp(end), freq="h", inclusive="left")
    client = client_with_pacing()
    pages = {}

    def stage(name, before):
        pages[name] = client.requests - before

    probe_end = end - oxa.DAY_MS if args.days > 1 else end
    before = client.requests
    probe = funding_probe(client, probe_end - 12 * HOUR, probe_end)
    stage("btc_funding_probe", before)
    if probe["compared_hours"] and probe.get("matches_raw_mean") != probe["compared_hours"]:
        print("Warning: BTC hourly funding did not match the mean of raw samples in all probe hours.")
    before = client.requests
    markets, active, unranked = select_markets(client, coins, args.top, end)
    stage("instruments_and_ranking_candles", before)
    if not markets:
        raise SystemExit("No markets with usable volume in the final full UTC day.")
    print(f"Reading funding and open interest for {len(markets)} markets.", flush=True)
    funding, oi, metrics = {}, {}, {}
    before = client.requests
    for coin, volume in markets.items():
        funding[coin] = hourly(client, "funding", coin, "funding_rate", start, end, index) * ANNUAL_PERCENT
        oi[coin] = hourly(client, "openinterest", coin, "open_interest_one_side_usd", start, end, index)
        metrics[coin] = {"ranking_day_quote_volume_usd": volume, **market_summary(funding[coin], oi[coin])}
    stage("funding_and_open_interest", before)
    f = pd.DataFrame(funding, index=index)
    if f.dropna(how="all").empty:
        raise SystemExit("No hourly funding data in the selected window.")
    focus = "BTC" if "BTC" in markets else next(iter(markets))
    OUTPUT.mkdir(exist_ok=True)
    charts(f, pd.DataFrame(oi, index=index), focus, timestamp(start), timestamp(end), args.days)
    averages = {c: m["avg_annualized_funding_pct"] for c, m in metrics.items()
                if m["avg_annualized_funding_pct"] is not None}
    summary = {
        "venue": "Hyperliquid core perps", "window": [oxa.iso(start), oxa.iso(end)], "expected_hours": len(index),
        "annualization": "fractional hourly rate × 24 × 365 × 100, not compounded",
        "ranking_window": [oxa.iso(end - oxa.DAY_MS), oxa.iso(end)] if not coins else None,
        "active_perps_evaluated": active, "unranked_no_positive_volume": unranked, "focus_market": focus,
        "btc_hourly_funding_probe": probe,
        "highest_average_funding": max(averages, key=averages.get) if averages else None,
        "lowest_average_funding": min(averages, key=averages.get) if averages else None,
        "markets_with_negative_average_funding": sum(v < 0 for v in averages.values()),
        "markets_with_oi_increase": sorted(c for c, m in metrics.items() if (m["oi_change_pct"] or 0) > 0),
        "markets_with_missing_hours": sorted(c for c, m in metrics.items()
                                             if m["funding_hours_missing"] or m["oi_hours_missing"]),
        "markets_without_funding_omitted_from_charts": sorted(c for c, m in metrics.items() if not m["funding_hours"]),
        "pages_by_stage": pages,
        "markets": metrics, "pages_from_empty_cache": client.requests,
        "estimated_credits": client.credits, "estimated_credits_fetched_this_run": client.fresh_credits,
        "runtime_seconds": round(time.monotonic() - started, 3), "usage": client.receipt(),
    }
    (OUTPUT / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(summary["usage"], f"in {summary['runtime_seconds']:.2f}s")


if __name__ == "__main__":
    main()
