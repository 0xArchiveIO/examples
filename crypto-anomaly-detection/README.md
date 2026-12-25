# Detect a crypto price move on one exchange with PySAD

[Open the executed notebook](price_gap_detection.ipynb) to see why a small price move on one exchange is easy to miss, and how watching the gap between two exchanges catches it. It runs [PySAD](https://github.com/selimfirat/pysad)'s LODA detector on a week of one-minute BTC data from Hyperliquid and Lighter. No account or key needed.

<img alt="Fifty 0.1% moves planted on Lighter. Watching Lighter alone, all 50 sit among ordinary minutes and none is caught. Watching the gap between Hyperliquid and Lighter, they stand out at roughly 5 to 9 standard deviations and 42 are caught." src="price_gap.png" width="560">

Horizontal position shows how far Lighter's one-minute return (top) or the gap between the two exchanges' returns (bottom) is from its recent average, in standard deviations. Height only separates the dots. The Lighter detector also uses trade count, which isn't shown.

## The result

The moves are planted: we raise Lighter's closing price by 0.1% for one quiet minute, 50 times, then repeat at the same minutes with both exchanges raised. A move counts as caught if the detector alerts in that minute.

| Moved | Watching Hyperliquid | Watching Lighter | Watching the gap |
| --- | --- | --- | --- |
| Lighter only | 0 of 50 | 0 of 50 | **42 of 50** |
| Both exchanges | 0 of 50 | 0 of 50 | 0 of 50 |

The data covers November 9 to 15, 2026 (UTC). After warm-up, the gap detector averages about six alerts a day with nothing planted.

## Run it

Use Python 3.11 or later. The notebook installs PySAD 0.10.1 and downloads the [free sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample). From the root of this repository:

```bash
cd crypto-anomaly-detection
python -m pip install notebook
jupyter notebook price_gap_detection.ipynb
```

[Code license](../LICENSE) · [Data license](https://0xarchive.io/policies/data-license)
