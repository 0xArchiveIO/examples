"""Measure when Hyperliquid HIP-3 equity and index perps trade.

    python stock_perps_hours.py                  # Top eight, last 29 full UTC days
    python stock_perps_hours.py --days 14
    python stock_perps_hours.py --top 4 --days 7
    python stock_perps_hours.py --days 3

The session clock is weekday 09:30 to 16:00 New York time. It does not adjust
for US holidays or early closes. Set OXARCHIVE_API_KEY before running. Raw
responses stay in data/cache/.
"""
import argparse
import json
import math
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import quote
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from requests.adapters import HTTPAdapter

import oxa

HIP3 = "/v1/hyperliquid/hip3"
NY = ZoneInfo("America/New_York")
HOUR = pd.Timedelta(hours=1)
HALF = HOUR / 2
OUTPUT = Path("output")
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
REGIMES = ("US regular hours", "Weekday off-hours", "Weekend")
MOVES = ("sat_open_to_sun_close", "fri_1600_to_mon_0930", "mon_0930_to_1030")
DEPLOYERS = {
    "xyz": "TradeXYZ", "io": "Entropy", "para": "Paragon",
    "km": "Markets by Kinetiq", "mkts": "Markets by Kinetiq", "flx": "Felix",
    "vntl": "Ventuals", "hyna": "HyENA", "cash": "Dreamcash", "abcd": "ABCDEx",
}
# Exact ticker matches for US-listed equities/ADRs, US-listed equity ETFs,
# and US equity indexes. Extend this list when a deployer adds new names.
EQUITIES = set("""
    AAOI AAPL AMAT AMD AMZN ARM ASML AVGO BABA BB BE BMNR BX CAR CBRS CIEN CIFR
    COHR COIN COST CRCL CRDO CRWD CRWV CVX DELL DKNG EBAY GEV GLW GME GOOGL
    GPRO HIMS HOOD IBM ICE INTC IONQ IREN LITE LLY LRCX MELI META MRNA MRVL
    MSFT MSTR MU NBIS NET NFLX NOW NVDA ORCL PANW PLTR QCOM RBLX RDDT RIVN RKLB
    RTX SMCI SNDK SNOW SOFI SPCX STX TER TSLA TSM TTWO TWST UMC USAR VST WDC WULF ZM
""".split())
INDEXES = set("""
    BIOTECH DEFENSE DRAM DRV ENERGY EWJ EWT EWY EWZ GDX GLDMINE GOLDJM IGV
    INFOTECH KORU KSTR KWEB MAG7 MAGS NUCLEAR NVDL ROBOT SEMI SEMIS SILVERJM
    SMALL2000 SMH SOXL SOXS SP500 TQQQ URNM US500 USA100 USA500 USENERGY USTECH
    XBI XLE XYZ100
""".split())


class PacedRequests(HTTPAdapter):
    """Pace real sends, not cache hits, including the helper's retries."""

    def __init__(self, client):
        super().__init__()
        self.client = client
        self.last_send = 0.0

    def send(self, request, **kwargs):
        if self.client.credits >= 2_500:
            raise SystemExit("2,500-credit run limit reached; stopped before the next request.")
        sleep(max(0.0, 0.08 - (monotonic() - self.last_send)))
        self.last_send = monotonic()
        return super().send(request, **kwargs)


def history(client, dataset, symbol, interval, start, end):
    params = {"start": start, "end": end - 1, "interval": interval,  # API ends are inclusive
              "limit": 10_000 if dataset == "candles" else 1_000}
    rows = list(client.pages(f"{HIP3}/{dataset}/{quote(symbol, safe=':')}", params,
                             kind="candles" if dataset == "candles" else "rows"))
    columns = ("open", "close", "quote_volume", "trade_count") if dataset == "candles" else ("funding_rate",)
    if not rows:
        return pd.DataFrame(columns=columns, index=pd.DatetimeIndex([], tz="UTC"), dtype=float)
    table = pd.DataFrame(rows)
    table.index = pd.to_datetime(table["timestamp"], utc=True)
    table = table.loc[(table.index >= utc(start)) & (table.index < utc(end)), list(columns)]
    if table.index.has_duplicates:
        raise ValueError(f"Duplicate {interval} {dataset} for {symbol}")
    if dataset == "candles":
        step = pd.Timedelta(interval.replace("m", "min"))
        off_grid = table.index[(table.index - pd.Timestamp(0, tz="UTC")) % step != pd.Timedelta(0)]
        if len(off_grid):
            raise SystemExit(f"{symbol} {interval} candle at {off_grid[0]:%Y-%m-%d %H:%M:%S} UTC is not on the "
                             f"UTC {interval} grid ({len(off_grid)} off-grid rows); stopping rather than miscounting.")
    table = table.sort_index().apply(pd.to_numeric)
    if not np.isfinite(table.to_numpy()).all():
        raise ValueError(f"Missing or nonfinite {dataset} fields for {symbol}")
    if dataset == "candles":
        if (table[["open", "close"]] <= 0).any().any() or (table["quote_volume"] < 0).any():
            raise ValueError(f"Invalid price or volume for {symbol}")
        zero_trade = table.index[table["trade_count"] <= 0]
        table = table[table["trade_count"] > 0].copy()
        table.attrs["zero_trade_rows"] = len(zero_trade)
        table.attrs["zero_trade_index"] = zero_trade
    return table


def utc(ms):
    return pd.Timestamp(ms, unit="ms", tz="UTC")


def regime(clock):
    minutes = clock.hour * 60 + clock.minute
    return np.select([clock.day_of_week >= 5, (minutes >= 570) & (minutes < 960)],
                     [REGIMES[2], REGIMES[0]], default=REGIMES[1])


def session_data(hourly, half_hour, funding):
    clock = half_hour.index.tz_convert(NY)
    vol = half_hour.assign(regime=regime(clock)).groupby("regime")["quote_volume"].sum()
    # Returned rows per session, traded or not. A session with none has unknown volume, not zero.
    returned = half_hour.index.append(half_hour.attrs.get("zero_trade_index", pd.DatetimeIndex([], tz="UTC")))
    rows = pd.Series(regime(returned.tz_convert(NY))).value_counts().reindex(REGIMES, fill_value=0)
    vol = vol.reindex(REGIMES, fill_value=0.0).where(rows > 0)
    # The 09:00 candle straddles the 09:30 open. Omit that return rather than
    # assigning it to one session; 30m candles give exact volume splits instead.
    hours = hourly.index.tz_convert(NY)
    adjacent = hourly.index.to_series().diff().eq(HOUR)
    returns = hourly["close"].pct_change().abs().mul(100).where(adjacent)
    match = regime(hours) == regime((hourly.index + HALF).tz_convert(NY))
    returns = returns[match].groupby(regime(hours[match]))
    fund = funding["funding_rate"].abs().mul(10_000).groupby(regime(funding.index.tz_convert(NY)))
    return vol, rows, returns, fund


def weekend_starts(start, end):
    start_date = utc(start).tz_convert(NY).date()
    end_date = utc(end).tz_convert(NY).date()
    for day in pd.date_range(start_date - pd.Timedelta(days=2), end_date, freq="W-SAT"):
        yield day.tz_localize(NY)


def weekend_moves(half_hour, start, end):
    moves = []
    for saturday in weekend_starts(start, end):
        monday = saturday + pd.DateOffset(days=2)
        fri_close = saturday - pd.DateOffset(days=1) + pd.Timedelta(hours=15, minutes=30)
        sunday_last = monday - HALF
        mon_open = monday + pd.Timedelta(hours=9, minutes=30)
        mon_first_hour_end_bar = mon_open + HALF
        if fri_close < utc(start) or mon_first_hour_end_bar + HALF > utc(end):
            continue
        ts = [fri_close, saturday, sunday_last, mon_open, mon_first_hour_end_bar]
        if not all(t in half_hour.index for t in ts):
            continue
        close_fri, start_sat, close_sun, open_mon, close_mon_hour = (
            half_hour.loc[t, col] for t, col in zip(ts, ("close", "open", "close", "open", "close"))
        )
        moves.append([100 * (close_sun / start_sat - 1), 100 * (open_mon / close_fri - 1),
                      100 * (close_mon_hour / open_mon - 1)])
    return moves


def describe_moves(moves):
    result = {"market_weekend_pairs": len(moves)}
    for i, name in enumerate(MOVES):
        result[name] = {
            "average_signed_pct": float(np.mean([row[i] for row in moves])) if moves else None,
            "average_abs_pct": float(np.mean([abs(row[i]) for row in moves])) if moves else None,
        }
    return result


def render(heat, per_market, top_frame, window, start, end):
    plt = oxa.style()
    from matplotlib.colors import LinearSegmentedColormap
    from matplotlib.ticker import PercentFormatter

    def save(fig, name, detail):
        oxa.source_note(fig, f"{window[0]} to {window[1]}. Source: 0xArchive REST API.\n{detail}")
        fig.tight_layout()
        fig.savefig(OUTPUT / name)
        plt.close(fig)

    n = len(per_market)
    fig, ax = plt.subplots(figsize=(10, 4.4))
    green = LinearSegmentedColormap.from_list("volume", ["#f8fbf9", oxa.GREEN, "#12351e"])
    image = ax.imshow(heat / 1_000_000, cmap=green, aspect="auto", vmin=0)
    scale = fig.colorbar(image, ax=ax, pad=0.02)
    scale.set_label("Quote volume (millions, as served)")
    oxa.thousands(scale.ax)
    ax.set_title(f"Hourly quote volume, top {n} by volume in this HIP-3 equity and index screen", fontsize=13)
    ax.set_xticks(range(0, 24, 2), [f"{h:02d}:00" for h in range(0, 24, 2)])
    ax.set_yticks(range(7), DAYS)
    ax.set_xlabel("Hour of day (New York time)")
    ax.grid(False)
    save(fig, "volume_hour_of_week.png", "Hourly quote volume summed by New York weekday and candle-start hour; not normalized by number of occurrences.\n"
         "Each market counts in its own quote asset, with no currency conversion.")

    fig, ax = plt.subplots(figsize=(10, max(4, n * 0.43 + 1.8)))
    y = list(per_market)
    left = np.zeros(n)
    for label, color in zip(REGIMES, (oxa.GREEN, oxa.AMBER, oxa.MUTED)):
        values = np.array([per_market[symbol]["regimes"][label]["volume_share_pct"] or 0.0 for symbol in y])
        ax.barh(y, values, left=left, height=0.67, color=color, label=label)
        left += values
    ax.invert_yaxis()
    ax.set_title(f"Quote volume share by session, top {n} in this HIP-3 equity and index screen", fontsize=13)
    ax.set_xlabel("Share of market quote volume")
    ax.xaxis.set_major_formatter(PercentFormatter())
    ax.set_xlim(0, 100)
    ax.grid(False, axis="y")
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=3)
    save(fig, "volume_share_by_session.png", "Clock rule: weekdays 09:30 to 16:00 New York time count as US regular hours; Saturday and Sunday as weekend.\nNo adjustment for US holidays or early closes.")

    symbol = y[0]
    fig, ax = plt.subplots(figsize=(10, 4.4))
    complete = top_frame["close"].reindex(pd.date_range(utc(start), utc(end) - HOUR, freq="h"))
    ax.plot(complete.index + HOUR, complete, color=oxa.GREEN, linewidth=1, zorder=3)
    for saturday in weekend_starts(start, end):
        monday = saturday + pd.DateOffset(days=2)
        left, right = max(saturday, utc(start)), min(monday, utc(end))
        if left < right:
            ax.axvspan(left, right, color=oxa.AMBER, alpha=0.15, lw=0)
    ax.set_title(f"{symbol} hourly closes through the weekend")
    ax.set_ylabel("Hourly close (quote units)")
    ax.set_xlabel("Candle end (UTC)")
    ax.set_xlim(utc(start), utc(end))
    oxa.date_axis(ax)
    oxa.thousands(ax)
    save(fig, "top_market_weekends.png", "Shading marks Saturday and Sunday in New York, including partial weekends at the window edges.")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=29, choices=range(1, 31), metavar="1..30")
    parser.add_argument("--end", help="UTC end date YYYY-MM-DD (default: today at 00:00 UTC)")
    parser.add_argument("--top", type=int, default=8, choices=range(1, 13), metavar="1..12")
    args = parser.parse_args()
    start, end = oxa.window(args.days, args.end)
    window = [oxa.iso(start), oxa.iso(end)]
    client = oxa.Client(cache_dir=f"data/cache/{end}")
    client.session.mount("https://", PacedRequests(client))

    instruments = list(client.pages(f"{HIP3}/instruments", kind="flat"))
    symbols = sorted({r.get("symbol") or r["coin"] for r in instruments
                      if r["ticker"] in EQUITIES | INDEXES})
    active = []
    for symbol in symbols:
        hourly = history(client, "candles", symbol, "1h", start, end)
        notional = float(hourly["quote_volume"].sum())
        if notional > 0:
            active.append((notional, symbol, hourly))
    top = sorted(active, key=lambda r: (-r[0], r[1]))[:args.top]
    if not top:
        raise SystemExit("No traded equity/index perps in this window.")

    per_market, all_moves, heat = {}, [], np.zeros((7, 24))
    agg = {r: {"quote_volume": None, "return_count": 0, "abs_return_sum": 0.0} for r in REGIMES}
    for notional, symbol, hourly in top:
        half_hour = history(client, "candles", symbol, "30m", start, end)
        funding = history(client, "funding", symbol, "1h", start, end)
        vol, rows, returns, fund = session_data(hourly, half_hour, funding)
        if not vol.sum() > 0:
            raise SystemExit(f"No 30m quote volume for selected market {symbol}.")
        by_regime = {}
        for r in REGIMES:
            n_returns = int(returns.count().get(r, 0))
            return_sum = float(returns.sum().get(r, 0))
            n_funding = int(fund.count().get(r, 0))
            observed = bool(rows[r] > 0)
            by_regime[r] = {
                "half_hour_rows_returned": int(rows[r]),
                "quote_volume": float(vol[r]) if observed else None,
                "volume_share_pct": float(100 * vol[r] / vol.sum()) if observed else None,
                "hourly_return_count": n_returns, "average_abs_hourly_return_pct": return_sum / n_returns if n_returns else None,
                "hourly_funding_count": n_funding,
                "average_abs_funding_bps": float(fund.mean()[r]) if n_funding else None,
            }
            if observed:
                agg[r]["quote_volume"] = (agg[r]["quote_volume"] or 0.0) + float(vol[r])
            agg[r]["return_count"] += n_returns
            agg[r]["abs_return_sum"] += return_sum
        local = hourly.index.tz_convert(NY)
        np.add.at(heat, (local.day_of_week, local.hour), hourly["quote_volume"])
        moves = weekend_moves(half_hour, start, end)
        all_moves.extend(moves)
        prefix, ticker = symbol.split(":", 1)
        per_market[symbol] = {
            "deployer": DEPLOYERS.get(prefix), "name_classification": "US-listed equity or ADR" if ticker in EQUITIES else "US equity index or US-listed equity ETF/basket",
            "ranking_hourly_quote_volume": notional,
            "hourly_traded_candles": len(hourly), "hours_without_traded_candle": args.days * 24 - len(hourly),
            "hourly_zero_trade_candles_returned": hourly.attrs.get("zero_trade_rows", 0),
            "half_hour_traded_candles": len(half_hour), "half_hours_without_traded_candle": args.days * 48 - len(half_hour),
            "hourly_funding_buckets": len(funding),
            "session_minus_ranking_volume_pct": float(100 * (vol.sum() / notional - 1)),
            "regimes": by_regime, "weekend_moves": describe_moves(moves),
        }

    peak = float(heat.max())
    peak_cells = [{"weekday": DAYS[d], "hour_start_new_york": f"{h:02d}:00", "quote_volume": float(heat[d, h])}
                  for d, h in zip(*np.nonzero(heat == peak))]
    total = sum(x["quote_volume"] or 0.0 for x in agg.values())
    for x in agg.values():
        x["volume_share_pct"] = None if x["quote_volume"] is None else 100 * x["quote_volume"] / total
        x["average_abs_hourly_return_pct"] = x.pop("abs_return_sum") / (x["return_count"] or math.inf)
        if not x["return_count"]:
            x["average_abs_hourly_return_pct"] = None
    summary = {
        "window": window, "deployer_prefixes": DEPLOYERS,
        "ranking": "Descending 1h traded candle quote_volume summed over window, explicit US equity/index/ETF ticker classification",
        "units": "quote_volume is in each market's own quote asset; totals sum those values as served, "
                 "with no currency conversion, and do not imply dollar comparability",
        "session_volume_rule": "a session with no returned half-hour rows reports null volume and share; "
                               "0 means returned rows with zero volume",
        "instruments_returned": len(instruments), "candidate_markets": len(symbols),
        "candidates_with_positive_quote_volume": len(active), "selected_markets": list(per_market),
        "regular_hours": "Weekdays 09:30 to 16:00 America/New_York; holidays and early closes ignored",
        "aggregate_regimes": agg, "total_session_quote_volume": total,
        "outside_regular_hours_share_pct": None if agg[REGIMES[0]]["volume_share_pct"] is None
        else 100 - agg[REGIMES[0]]["volume_share_pct"],
        "weekend_moves": describe_moves(all_moves),
        "weekend_move_definitions": {
            MOVES[0]: "Saturday 00:00 half-hour open to Sunday 23:30 half-hour close, New York time",
            MOVES[1]: "Friday 15:30 half-hour close (16:00 boundary) to Monday 09:30 half-hour open",
            MOVES[2]: "Monday 09:30 half-hour open to Monday 10:00 half-hour close (10:30 boundary)",
            "rule": "fixed clock times, not official cash prints; a pair counts only if all five half-hour bars traded",
        },
        "heatmap_peak_cells": peak_cells, "heatmap_cells_tied_at_peak": len(peak_cells),
        "markets": per_market,
        "usage": client.receipt(),
    }
    OUTPUT.mkdir(exist_ok=True)
    render(heat, per_market, top[0][2], window, start, end)
    (OUTPUT / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    print(f"Selected {len(top)} of {len(active)} traded candidates: {', '.join(per_market)}")
    print(client.receipt())


if __name__ == "__main__":
    main()
