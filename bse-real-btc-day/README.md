# Run BSE on a day of Hyperliquid BTC prices

On November 12, 2026, Hyperliquid's five-minute BTC closes fell from $73,989 to $71,448. In one run of Dave Cliff's [Bristol Stock Exchange (BSE)](https://github.com/davecliff/BristolStockExchange), the first trade was at 159 cents and the last at 110 cents.

BSE maps the day's lowest close to 0 cents and the highest to 75 cents. It adds these offsets to both supply and demand schedules across a 24-hour session. The simulated traders set the trade prices.

<img src="btc_vs_bse.png" width="560" alt="Hyperliquid BTC fell from $73,989 to $71,448. In this BSE session the first trade was at 159 cents and the last at 110 cents.">

## Run it

Save [BSE.py](https://raw.githubusercontent.com/davecliff/BristolStockExchange/6ebc4155440b07c6102c888040899e6a01383f43/BSE.py) in this folder. Run it unchanged from here. [Lines 3219 to 3223](https://github.com/davecliff/BristolStockExchange/blob/6ebc4155440b07c6102c888040899e6a01383f43/BSE.py#L3219-L3223) let you pass a CSV filename in place of the default.

```bash
python3 -m pip install -r requirements.txt
python3 make_offset_csv.py
python3 -I BSE.py offset_BTC_HL_20261112.csv
python3 plot_run.py
```

By default, the converter downloads 1,438 one-minute candles from [0xArchive's free sample on Hugging Face](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample). No account or API key is required. It writes 287 five-minute closes, each labeled by the start of its interval in UTC. The sample lacks the 10:44 candle, so the script skips the close for the interval starting at 10:40.

`plot_run.py` reads the CSV and BSE's trade tape (`bse_d001_i10_0001_tape.csv`) and writes `btc_vs_bse.png`. Each dot is one simulated trade. Trade prices vary from run to run.

For another day, add `--date 2026-11-09` to `make_offset_csv.py`. The sample covers November 9 through 15, 2026. Add `--venue lighter` for Lighter. Pass the new CSV filename to both `BSE.py` and `plot_run.py`.

To compare BSE's spreads and depth with real order books, use the sample's `orderbook_top10_10s` files: the top 10 levels every 10 seconds on both venues.
