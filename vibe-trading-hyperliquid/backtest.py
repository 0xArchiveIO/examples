"""Run the same strategy with default and settled hourly funding."""
import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from install import TARGET, LOADER
from oxarchive_loader import DATA, SUFFIX, read_bars

BASE = dict(source='oxarchive', interval='1H', initial_cash=10_000, position_adjustment='hold',
            maker_rate=.00045, taker_rate=.00045, slippage=.0005, leverage=1, margin_mode='isolated')
RUNNER = 'import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("backtest.runner",run_name="__main__",alter_sys=True)'


def run_mode(clone, folder, data, config, strict):
    (folder / 'code').mkdir(parents=True)
    shutil.copyfile(Path(__file__).with_name('signal_engine.py'), folder / 'code/signal_engine.py')
    if strict:
        config = dict(config, perpetual_strict=True, funding_mode='data', market_risk_source='0xArchive:hyperliquid:openinterest')
    (folder / 'config.json').write_text(json.dumps(config), encoding='utf-8')
    with tempfile.TemporaryDirectory(prefix='home-', dir=folder) as home, (folder / 'runner.log').open('w') as log:
        # An allowlist keeps upstream code away from keys and the user's .env files.
        env = {k: os.environ[k] for k in ('SYSTEMROOT', 'WINDIR') if k in os.environ}
        env.update(HOME=home, USERPROFILE=home, TMPDIR=str(folder), TMP=str(folder), TEMP=str(folder),
                   PYTHON_DOTENV_DISABLED='1', OXARCHIVE_DATA_DIR=str(data), OMP_NUM_THREADS='1',
                   OPENBLAS_NUM_THREADS='1', VIBE_TRADING_ALLOWED_RUN_ROOTS=str(folder),
                   VIBE_GATEWAY_CACHE_DIR=str(folder / '.gateway'), VIBE_GATEWAY_DISK_MB='0')
        task = subprocess.run([sys.executable, '-IB', '-c', RUNNER, str(clone/'agent'), str(folder)],
                              cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
    if task.returncode:
        raise RuntimeError(f'{folder.name} failed ({task.returncode}); see {folder / "runner.log"}')
    return folder / 'artifacts'


def run(clone, coin, data, work):
    target = clone / TARGET / LOADER.name
    if not target.is_file() or target.read_bytes() != LOADER.read_bytes():
        raise ValueError('Install the local loader in this clone first: python install.py <clone>')
    bars = read_bars(data, coin)
    fixed = work / 'fixed-input'
    fixed.mkdir(parents=True)
    bars.drop(columns='funding_rate').to_parquet(fixed / f'{coin.upper()}.parquet', engine='pyarrow')
    config = dict(BASE, codes=[coin.upper()+SUFFIX], start_date=str(bars.index[0]), end_date=str(bars.index[-1]))
    print(f'{coin.upper()} | Funding rates       | Funding paid | Trades')
    for mode, root in [('Flat 0.01%, 3 a day', fixed), ('Settled hourly', data)]:
        art = run_mode(clone, work / ('fixed' if root == fixed else 'strict'), root, config, root != fixed)
        with (art / 'metrics.csv').open(newline='', encoding='utf-8') as stream:
            metrics, = csv.DictReader(stream)
        print(f'    | {mode:19} | {-float(metrics["crypto_funding_pnl"]):12.2f} | {metrics["trade_count"]}')


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('clone', type=Path)
    ap.add_argument('--coin', default='BTC')
    ap.add_argument('--data', default=DATA, type=Path)
    ap.add_argument('--work', type=Path, help='New folder for the run; default run-COIN-...')
    args = ap.parse_args()
    try:
        run(args.clone.resolve(strict=True), args.coin, args.data.resolve(),
            (args.work or Path(tempfile.mkdtemp(prefix=f'run-{args.coin.upper()}-', dir='.'))).resolve())
    except (OSError, ValueError, RuntimeError) as exc:
        ap.exit(1, f'{exc}\n')
