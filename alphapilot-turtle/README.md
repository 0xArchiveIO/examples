# Run AlphaPilot’s Turtle strategy on Hyperliquid BTC

[Open the executed notebook](backtest.ipynb) to backtest a week of BTC perpetual candles with no account or key. The example feeds only Hyperliquid prices into `apilot` through its `Bars` interface.

## Run it

Use Python 3.12 and an internet connection for the [free sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample).

```bash
cd examples/alphapilot-turtle
python -m pip install -r requirements.txt
jupyter notebook backtest.ipynb
```

## Saved run

November 9 to 15, 2026 (UTC): 10,076 one-minute candles. Four missing minutes ruled out two hours, leaving 166 complete bars. The strategy uses hourly rather than daily lookbacks. Nine fills cost 9.28 USDC at three basis points per fill. The simulated account ended at 10,975.32 USDC from 10,000, including the value of the open position. The engine fills at the signal bar’s close. Funding is excluded.

For a different window, the last cell shows how to request 14 days of hourly candles with a [Free key](https://www.0xarchive.io/signup?utm_source=alphapilot&utm_medium=devtool&utm_campaign=devtools-2026-12). Free covers the last 30 days, through yesterday UTC after the first 30 days. Build and higher include the full archive.

[AlphaPilot’s Turtle strategy](https://github.com/AlphaPilotHQ/apilot/blob/5df8a4f647e37a00398cf151d2ad64377d9e6106/examples/turtle.ipynb) is reproduced unchanged under [Apache 2.0](LICENSE-apilot). [Other code](../LICENSE) · [Data license](https://0xarchive.io/policies/data-license)
