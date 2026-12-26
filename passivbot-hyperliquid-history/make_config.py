"""Write config.json next to this script from a shipped Passivbot 9.0.0 example."""
import argparse
import json
import shlex
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from export_candles import COIN, midnight

DEFAULT = 'default_trailing_martingale_long'
# Whole UTC shard days needed for >=7 simulated days via the stock v9.0.0
# CLI, which ends at 00:00 UTC on the last shard day. Keep the strategy intact.
MIN_DAYS = {DEFAULT: 46, 'ema_anchor_long': 54}


def make_config(folder, example, data, dest=None):
    if example not in MIN_DAYS:
        raise ValueError('Choose a supported Passivbot 9.0.0 example.')
    data = data.resolve()
    by_coin = {}
    for path in (data / 'hyperliquid/1m').glob('*/*.npz'):
        coin, day = path.parent.name, path.stem
        if not COIN.fullmatch(coin):
            raise ValueError('Invalid coin directory in the export.')
        midnight(day)  # Verify an ISO date before deriving the bounds.
        by_coin.setdefault(coin, set()).add(date.fromisoformat(day))
    need = MIN_DAYS[example]
    if not by_coin:
        raise ValueError(f'{example} needs {need} whole UTC days of export; found no candle files.')
    first = max(min(days) for days in by_coin.values())
    last = min(max(days) for days in by_coin.values())
    days = max(0, (last - first).days + 1)
    if days < need:
        raise ValueError(f'{example} needs {need} whole UTC days to simulate a week; found {days}. '
                         f'Export more with export_candles.py --days {need}.')
    if len({day for day in set.intersection(*by_coin.values()) if first <= day <= last}) != days:
        raise ValueError('The coins must share consecutive daily files in the export.')

    source = folder / 'configs' / 'examples' / f'{example}.json'
    cfg = json.loads(source.read_text(encoding='utf-8'))
    cfg['backtest'].update(exchanges=['hyperliquid'], start_date=first.isoformat(),
                           end_date=last.isoformat(), ohlcv_source_dir=str(data))
    cfg['bot']['global']['universe']['approved_coins'] = sorted(by_coin)
    dest = dest if dest is not None else Path(__file__).resolve().with_name('config.json')
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=dest.parent, delete_on_close=False) as temp:
        temp.write(json.dumps(cfg, indent=2, allow_nan=False) + '\n')
        temp.close()
        Path(temp.name).replace(dest)
    return dest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('passivbot_folder', type=Path)
    parser.add_argument('--example', choices=MIN_DAYS, default=DEFAULT)
    parser.add_argument('--data', type=Path, default=Path('data'))
    args = parser.parse_args()
    try:
        config = make_config(args.passivbot_folder, args.example, args.data)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f'{exc}\n')
    folder = shlex.quote(str(args.passivbot_folder.resolve()))
    print(f'(cd {folder} && passivbot backtest {shlex.quote(str(config))})')


if __name__ == '__main__':
    main()
