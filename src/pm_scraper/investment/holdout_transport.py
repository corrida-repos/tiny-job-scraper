"""Evaluate a pinned, encrypted frozen holdout without writing its plaintext."""
from datetime import date
import json
import os
import re
from urllib.parse import urlsplit

from pm_scraper.actions_runner import key_bytes

from .backtest import evaluate_frozen
from .envelope import decrypt_payload, download_headers, encrypt_payload, envelope_limit
from .holdout_registration import verify_registration
from .research import XETRA_PILOT_SCOPE
from .transport import read_url

DOMAIN = b'tiny-job-scraper-frozen-holdout-v1'
MAX_DATASET_BYTES = 150_000_000


def seal_holdout(payload, key):
    return encrypt_payload(payload, key, DOMAIN, MAX_DATASET_BYTES)


def evaluate_configured_holdout():
    expected = os.environ['DATASET_SHA256']
    commit = os.environ['GITHUB_SHA']
    if not re.fullmatch(r'[0-9a-f]{64}', expected) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('A pinned dataset and evaluator commit are required')
    start = date.fromisoformat(os.environ['HOLDOUT_START'])
    end = date.fromisoformat(os.environ['HOLDOUT_END'])
    key = key_bytes(os.environ['INVESTMENT_HOLDOUT_ENCRYPTION_KEY'])
    url = os.environ['DATASET']
    encrypted = read_url(url, hosts={urlsplit(url).hostname}, limit=envelope_limit(DOMAIN, MAX_DATASET_BYTES),
                         timeout=60, headers=download_headers(os.environ.get('TOKEN')))
    payload = decrypt_payload(encrypted, key, DOMAIN, MAX_DATASET_BYTES)
    result = evaluate_frozen(payload, expected_sha256=expected, start=start, end=end)
    if result.get('dataset_scope') == XETRA_PILOT_SCOPE:
        result['registration'] = verify_registration(os.environ['GITHUB_REPOSITORY'],
                                                     os.environ['HOLDOUT_REGISTRATION_RUN_ID'],
                                                     os.environ['GITHUB_TOKEN'], result)
    return {**result, 'evaluator_commit': commit}


def main():
    try:
        print(json.dumps(evaluate_configured_holdout(), allow_nan=False))
    except Exception:
        raise SystemExit('Encrypted frozen holdout could not be evaluated') from None


if __name__ == '__main__':
    main()
