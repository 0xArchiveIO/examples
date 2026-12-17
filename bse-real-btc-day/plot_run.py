"""Plot one BTC offset CSV and the trade tape from a default BSE.py run."""

import argparse
from pathlib import Path

import pandas as pd
from matplotlib.figure import Figure
from matplotlib.ticker import MaxNLocator, StrMethodFormatter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("offset", nargs="?", type=Path, default="offset_BTC_HL_20261112.csv")
    parser.add_argument("--tape", type=Path, default="bse_d001_i10_0001_tape.csv")
    args = parser.parse_args()
    for path in (args.offset, args.tape):
        if not path.is_file():
            parser.error(f"Missing {path}. Run the converter and BSE.py first.")

    btc = pd.read_csv(args.offset, usecols=["Date", "Close"], thousands=",")
    btc.index = pd.to_datetime(btc["Date"], utc=True)
    day = btc.index[0].normalize()
    # Restore empty slots so the line breaks at missing closes.
    closes = btc["Close"].asfreq("5min")
    hours = (closes.index - day).total_seconds() / 3600

    tape = pd.read_csv(args.tape, header=None, usecols=[0, 1, 2], skipinitialspace=True)
    trades = tape[tape[0] == "TRD"]
    if trades.empty:
        parser.error(f"No TRD records in {args.tape}.")
    venue = {"HL": "Hyperliquid", "Lighter": "Lighter"}.get(
        args.offset.stem.removeprefix("offset_BTC_").split("_")[0], ""
    )
    fig = Figure(figsize=(5.6, 5.9), facecolor="white")
    top, bottom = fig.subplots(2, 1)
    fig.subplots_adjust(left=0.19, right=0.96, top=0.90, bottom=0.17, hspace=0.9)
    top.plot(hours, closes, color="#007454", linewidth=1.9)
    top.yaxis.set_major_formatter(StrMethodFormatter("${x:,.0f}"))
    bottom.scatter(trades[1] / 3600, trades[2], s=1.2, linewidths=0, color="#b84a12", alpha=0.12)

    for ax, title, label in [
        (top, f"{venue} BTC · 5-minute closes", f"{day:%d %b %Y} · UTC hour"),
        (bottom, "BSE · trade prices in cents", "Session hour"),
    ]:
        ax.set_title(title, loc="left", fontsize=15, weight="bold", pad=10, color="#202724")
        ax.set_xlabel(label, fontsize=13, color="#394541")
        ax.margins(y=0.13)
        ax.set_xlim(-0.1, 24.1)
        ax.set_xticks(range(0, 25, 4))
        ax.yaxis.set_major_locator(MaxNLocator(4, integer=True, steps=[1, 2, 4, 5, 10]))
        ax.tick_params(length=0, labelsize=13, colors="#394541", pad=6)
        ax.spines[:].set_visible(False)
        ax.set_axisbelow(True)
        ax.grid(axis="y", color="#dce3df")
    fig.text(0.5, 0.035, "Sources: 0xArchive and BSE trade tape", ha="center",
             fontsize=12, color="#505c57")
    fig.savefig("btc_vs_bse.png", dpi=160)
    print(f"btc_vs_bse.png: {len(btc):,} BTC closes, {len(trades):,} BSE trades "
          f"(first {trades[2].iloc[0]}, last {trades[2].iloc[-1]} cents)")


if __name__ == "__main__":
    main()
