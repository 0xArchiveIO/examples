# Backtest BTC perpetuals in LumiBot

[Open the executed notebook](backtest.ipynb) to compare the same six-hour and 24-hour moving averages on Hyperliquid and Lighter. Only the data source’s venue setting changes.

## Run it

Use Python 3.12. [Get a Free key](https://www.0xarchive.io/signup?utm_source=lumibot&utm_medium=devtool&utm_campaign=devtools-2026-12) and set `OXARCHIVE_API_KEY` in the environment that starts Jupyter. No exchange account is needed.

```bash
cd examples/lumibot-btc-perpetuals
python -m pip install -r requirements.txt
jupyter notebook backtest.ipynb
```

The two requests read 168 hourly BTC candles each, ending just before midnight UTC today. Free covers the last 30 days. After your first 30 days, Free history runs through yesterday UTC. Build and higher include the full archive.

## Saved run

December 14 to 20, 2026 (UTC): eight fills on each venue. At the last hourly open, 10,000 USDC had become 9,958.85 on Hyperliquid and 9,960.62 on Lighter. The first 24 hours warm up the signal. Both runs model linear perpetuals without fees, slippage or funding. The example checks data and order timing, not profitability.

[Code license](../LICENSE) · [Data license](https://0xarchive.io/policies/data-license)
