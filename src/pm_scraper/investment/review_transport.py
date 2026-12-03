"""Encrypt private Xetra screen evidence for pinned GitHub Actions intake."""
import argparse
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from .envelope import decrypt_payload, download_headers, encrypt_payload, envelope_limit, write_private
from .transport import read_url
from .xetra_live import MAX_REVIEW_BYTES

AAD = b'tiny-job-scraper-xetra-review-v1'
MAX_ENCRYPTED = envelope_limit(AAD, MAX_REVIEW_BYTES)


def encrypt_review(payload, key):
    return encrypt_payload(payload, key, AAD, MAX_REVIEW_BYTES)


def fetch_review(expected_sha256, key):
    if not re.fullmatch(r'[a-f0-9]{64}', expected_sha256):
        raise ValueError('Expected the SHA-256 of the encrypted Xetra review')
    url = os.environ.get('INVESTMENT_XETRA_REVIEW_URL')
    if not url:
        raise ValueError('Missing Actions secret: INVESTMENT_XETRA_REVIEW_URL')
    token = os.environ.get('INVESTMENT_XETRA_REVIEW_TOKEN')
    try:
        encrypted = read_url(url, hosts={urlsplit(url).hostname}, limit=MAX_ENCRYPTED,
                             headers=download_headers(token))
    except (ValueError, OSError):
        raise ValueError('Private Xetra review download failed') from None
    if not hmac.compare_digest(sha256(encrypted).hexdigest(), expected_sha256):
        raise ValueError('Encrypted Xetra review digest does not match')
    return decrypt_payload(encrypted, key, AAD, MAX_REVIEW_BYTES)

def main():
    from pm_scraper.actions_runner import key_bytes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('review', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.review.open('rb') as stream:
        encrypted = encrypt_review(stream.read(MAX_REVIEW_BYTES + 1), key_bytes(os.environ['STATE_ENCRYPTION_KEY']))
    write_private(args.output, encrypted)
    print(sha256(encrypted).hexdigest())


if __name__ == '__main__':
    main()
