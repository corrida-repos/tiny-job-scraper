"""Stage the public Pages site and the dashboard's fixed browser assets."""
import argparse
import json
import os
from pathlib import Path
import re
from shutil import copyfile
import subprocess


ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = Path('site/investment')
DASHBOARD_FILES = {'index.html', 'app.js', 'imports.js', 'style.css'}
READER_FILES = (
    'reader.js', 'worker.min.js',
    'core/tesseract-core.wasm.js', 'core/tesseract-core-lstm.wasm.js',
    'core/tesseract-core-simd.wasm.js', 'core/tesseract-core-simd-lstm.wasm.js',
    'languages/eng.traineddata.gz', 'languages/por.traineddata.gz',
    'licenses/ExcelJS.txt', 'licenses/Tesseract.js.txt', 'licenses/Tesseract-core.txt',
)


def stage(root, output, url, key):
    if not re.fullmatch(r'https://[a-z0-9]+\.supabase\.co', url):
        raise ValueError('Missing public Supabase URL.')
    if not re.fullmatch(r'sb_publishable_[A-Za-z0-9_-]+', key):
        raise ValueError('Only a Supabase publishable key is allowed in the dashboard.')
    tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', 'site/'], cwd=root).split(b'\0')
    files = {Path(os.fsdecode(path)) for path in tracked if path}
    paths = {path for path in files if not path.is_relative_to(DASHBOARD)}
    paths.update(DASHBOARD / name for name in DASHBOARD_FILES)
    paths.update(DASHBOARD / 'reader-assets' / name for name in READER_FILES)
    for path in sorted(paths):
        source = root / path
        if not source.is_file() or source.resolve() != source:
            raise ValueError(f'Cannot stage Pages asset {path}.')
    output.mkdir(parents=True)
    for path in sorted(paths):
        target = output / path.relative_to('site')
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(root / path, target)
    (output / 'investment/settings.json').write_text(json.dumps({'url': url, 'key': key}), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    try:
        stage(ROOT, args.output, os.environ.get('PUBLIC_URL', ''), os.environ.get('PUBLIC_KEY', ''))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == '__main__':
    main()
