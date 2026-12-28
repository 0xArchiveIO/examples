# How the declustering window changes the number of peaks

[Open the executed notebook](declustering.ipynb) to see how many peaks [pyextremes](https://github.com/georgebv/pyextremes) keeps as the declustering window `r` grows, with and without de-trending. It uses one week of Bitcoin liquidation fills on Hyperliquid. No account or key needed.

<img alt="Number of peaks against the declustering window r, from 1 minute to 24 hours. The raw series gives 59 peaks at 5 minutes, 34 at 30 minutes and 2 at 24 hours. The de-trended series gives 58, 36 and 2. Shuffled minutes give a median of 96 peaks at 5 minutes." src="peak_counts.png" width="560">

| Window `r` | Raw | De-trended |
| --- | --- | --- |
| 5 minutes | 59 | 58 |
| 30 minutes | 34 | 36 |
| 24 hours | 2 | 2 |

The table shows peak counts for the full week. Each value in the raw series is the number of liquidation fills in one minute. One liquidation can fill in many parts, so this is not a count of liquidations. The data covers November 9 to 15, 2026 (UTC). One week of one market does not show which `r` is right.

## Run it

Use Python 3.11 or later. The notebook downloads the [free sample](https://huggingface.co/datasets/0xArchive/hyperliquid-lighter-market-data-sample). From the root of this repository:

```bash
cd pyextremes-declustering
python -m pip install -r requirements.txt
jupyter notebook declustering.ipynb
```

[Code license](../LICENSE) · [Data license](https://0xarchive.io/policies/data-license)
