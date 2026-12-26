"""Add or remove the two loader registry lines and the local loader file."""
import argparse
from pathlib import Path

TARGET = 'agent/backtest/loaders'
LOADER = Path(__file__).with_name('oxarchive_loader.py')
EDITS = ((b'            "backtest.loaders.local_loader",', b'            "backtest.loaders.oxarchive_loader",'),
         (b'VALID_SOURCES: set[str] = {', b'    "oxarchive",'))


def install(clone, remove=False):
    folder = clone / TARGET
    registry, loader = folder / 'registry.py', folder / LOADER.name
    for path in (registry, loader):
        if path.resolve(strict=False) != path:
            raise ValueError(f'Refusing symlinked install target: {path}')
    text, content = registry.read_bytes(), LOADER.read_bytes()
    lines = text.splitlines(keepends=True)
    if loader.exists() and loader.read_bytes() != content:
        raise ValueError(f'Refusing to overwrite or remove a different loader: {loader}')
    for anchor, added in EDITS:
        indices = [i for i, line in enumerate(lines) if line.rstrip(b'\r\n') == anchor]
        if len(indices) != 1:
            raise ValueError(f'Expected exactly one registry anchor: {anchor.decode().strip()}')
        i = indices[0]
        newline = lines[i][len(anchor):]
        matching = [j for j, line in enumerate(lines) if line.rstrip(b'\r\n') == added]
        if matching and matching != [i + 1]:
            raise ValueError(f'Unexpected existing registry entry: {added.decode().strip()}')
        if remove and matching:
            del lines[i + 1]
        if not remove and not matching:
            lines.insert(i + 1, added + newline)
    if not remove and not loader.exists():
        loader.write_bytes(content)
    if b''.join(lines) != text:
        registry.write_bytes(b''.join(lines))
    if remove:
        loader.unlink(missing_ok=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('clone', type=Path)
    ap.add_argument('--remove', action='store_true')
    args = ap.parse_args()
    try:
        install(args.clone.resolve(strict=True), args.remove)
    except (OSError, ValueError) as exc:
        ap.exit(1, f'{exc}\n')
