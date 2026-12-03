"""Build an encrypted research dataset from an encrypted checkpoint and reviewed inputs."""
import argparse
import base64
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from pm_scraper.actions_runner import key_bytes, unseal

from .adjusted_returns import reviewed_series
from .benchmark_workbook import MAX_WORKBOOK
from .envelope import decrypt_payload, download_headers, encrypt_payload, envelope_limit, write_private
from .holdout_transport import seal_holdout
from .observations import read_market_archive
from .pilot_dataset import compile_dataset, serialise_dataset
from .transport import read_url

DOMAIN = b'tiny-job-scraper-xetra-research-input-v1'
MAX_INPUT_BYTES = 150_000_000


def bounded_read(path, capacity):
    with path.open('rb') as stream:
        payload = stream.read(capacity + 1)
    if not payload or len(payload) > capacity:
        raise ValueError('Private research input is empty or over its size limit')
    return payload


def pack_inputs(reviews, executions, workbook, key, *, derive_returns=False):
    packet = {'executions': executions, 'return_series' if derive_returns else 'reviews': reviews}
    if workbook is not None:
        packet['benchmark_workbook'] = base64.b64encode(workbook).decode()
    payload = json.dumps(packet, separators=(',', ':'), allow_nan=False).encode()
    return encrypt_payload(payload, key, DOMAIN, MAX_INPUT_BYTES)


def build_dataset(checkpoint, encrypted_inputs, *, expected, archive_commit, compiler_commit, state_key, holdout_key):
    if (not re.fullmatch(r'[0-9a-f]{64}', expected)
            or not all(re.fullmatch(r'[0-9a-f]{40}', ref) for ref in (archive_commit, compiler_commit))
            or not hmac.compare_digest(sha256(encrypted_inputs).hexdigest(), expected)):
        raise ValueError('Research package or source commits did not match their pins')
    inputs = json.loads(decrypt_payload(encrypted_inputs, holdout_key, DOMAIN, MAX_INPUT_BYTES))
    workbook = inputs.get('benchmark_workbook')
    if workbook is not None:
        workbook = base64.b64decode(workbook, validate=True)
    with TemporaryDirectory(prefix='tiny-xetra-build-') as folder:
        root = Path(folder)
        unseal(checkpoint, root, state_key)
        snapshots = [json.loads(row) for row in read_market_archive(root / 'state.sqlite3')]
        reviews = (reviewed_series(snapshots, inputs['return_series']) if 'return_series' in inputs else inputs['reviews'])
        dataset = compile_dataset(snapshots, reviews, inputs['executions'], benchmark_workbook=workbook)
    dataset['provenance'] = {'archive_commit': archive_commit, 'compiler_commit': compiler_commit,
                             'encrypted_review_sha256': expected}
    raw = serialise_dataset(dataset)
    return seal_holdout(raw, holdout_key), sha256(raw).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest='mode', required=True)
    pack = modes.add_parser('pack', help='Create an encrypted review packet')
    return_source = pack.add_mutually_exclusive_group(required=True)
    return_source.add_argument('--reviews', type=Path)
    return_source.add_argument('--return-series', type=Path)
    pack.add_argument('--execution-evidence', type=Path, required=True)
    pack.add_argument('--benchmark-workbook', type=Path)
    pack.add_argument('--output', type=Path, required=True)
    build = modes.add_parser('build', help='Build from a pinned packet and current encrypted checkpoint')
    build.add_argument('--checkpoint', type=Path, required=True)
    build.add_argument('--archive-commit', required=True)
    build.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        key = key_bytes(os.environ['INVESTMENT_HOLDOUT_ENCRYPTION_KEY'])
        if args.mode == 'pack':
            workbook = bounded_read(args.benchmark_workbook, MAX_WORKBOOK) if args.benchmark_workbook else None
            encrypted = pack_inputs(json.loads(bounded_read(args.reviews or args.return_series, MAX_INPUT_BYTES)),
                                    json.loads(bounded_read(args.execution_evidence, MAX_INPUT_BYTES)), workbook, key,
                                    derive_returns=args.return_series is not None)
            digest = sha256(encrypted).hexdigest()
        else:
            url = os.environ['INVESTMENT_RESEARCH_INPUT_URL']
            packet = read_url(url, hosts={urlsplit(url).hostname}, timeout=60, limit=envelope_limit(DOMAIN, MAX_INPUT_BYTES),
                              headers=download_headers(os.environ.get('INVESTMENT_RESEARCH_INPUT_TOKEN')))
            encrypted, digest = build_dataset(
                args.checkpoint.read_bytes(), packet, expected=os.environ['RESEARCH_INPUT_SHA256'],
                archive_commit=args.archive_commit, compiler_commit=os.environ['GITHUB_SHA'],
                state_key=key_bytes(os.environ['STATE_ENCRYPTION_KEY']), holdout_key=key)
        write_private(args.output, encrypted)
        print(f'SHA-256 {digest}')
    except Exception:
        raise SystemExit('Encrypted Xetra research build could not complete') from None


if __name__ == '__main__':
    main()
