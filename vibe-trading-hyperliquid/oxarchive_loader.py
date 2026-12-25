"""Serve only downloaded Hyperliquid Parquet files, with no network fallback."""
import os
from pathlib import Path
import re

import pandas as pd

SUFFIX = '-USDT-PERP'  # Vibe-Trading routing alias, not Hyperliquid collateral.
# Vibe-Trading's agent runs backtests in a sandbox that can still read this folder.
DATA = Path.home() / '.vibe-trading' / 'data-bridge' / 'hyperliquid'


def utc(stamp):
    return pd.to_datetime(stamp, utc=True).tz_localize(None)


def read_bars(folder, coin, start=None, end=None):
    if not re.fullmatch(r'[A-Za-z0-9]+', coin):
        raise ValueError(f'Invalid core coin: {coin!r}')
    path = folder / f'{coin.upper()}.parquet'
    if not path.is_file():
        raise FileNotFoundError(f'{coin}: no local file at {path}; run download.py --coins {coin}')
    bars = pd.read_parquet(path, engine='pyarrow')
    bounds = bars.attrs['window']  # exclusive end, UTC
    first = utc(start if start is not None else bounds[0])
    last = utc(end) if end is not None else utc(bounds[1]) - pd.Timedelta(hours=1)
    if end is not None and len(str(end)) == 10:
        last += pd.Timedelta(hours=23)  # a plain date includes that whole day
    expected = pd.date_range(first, last, freq='h', name='trade_date')
    bars = bars[(bars.index >= first) & (bars.index <= last)].sort_index()
    missing = expected.difference(bars.index)
    if len(missing):
        raise ValueError(f'{coin}: missing local hour {missing[0]} UTC ({len(missing)} missing)')
    if not len(expected) or not bars.index.equals(expected):
        raise ValueError(f'{coin}: expected a unique, aligned 1H grid')
    if not bars.coin.str.upper().eq(coin.upper()).all():
        raise ValueError(f'{coin}: wrong coin in {path}')
    return bars


class OxArchiveLoader:
    name, markets, requires_auth = 'oxarchive', {'crypto'}, False

    def is_available(self):
        return True  # fetch raises rather than returning an incomplete map.

    def fetch(self, codes, start_date, end_date, *, interval='1D', fields=None):
        if interval != '1H':
            raise ValueError('oxarchive requires 1H: each strict bar has one hourly funding settlement')
        folder = Path(os.environ.get('OXARCHIVE_DATA_DIR') or DATA).resolve()
        if any(not code.endswith(SUFFIX) for code in codes):
            raise ValueError(f'Use a COIN{SUFFIX} routing symbol')
        return {code: read_bars(folder, code[:-len(SUFFIX)], start_date, end_date) for code in codes}


if __name__ == 'backtest.loaders.oxarchive_loader':
    from backtest.loaders.registry import register
    register(OxArchiveLoader)
