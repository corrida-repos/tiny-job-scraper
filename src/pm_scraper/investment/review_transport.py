"""Encrypt private Xetra screen evidence for pinned GitHub Actions intake."""
import argparse
from hashlib import sha256
import hmac
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .transport import read_url
from .xetra_live import MAX_REVIEW_BYTES

AAD = b'tiny-job-scraper-xetra-review-v1'
NONCE_SIZE = 12
TAG_SIZE = 16
MAX_ENCRYPTED = len(AAD) + NONCE_SIZE + MAX_REVIEW_BYTES + TAG_SIZE


def review_cipher(key):
    return AESGCM(hmac.digest(key, AAD, 'sha256'))


def encrypt_review(payload, key):
    if not payload or len(payload) > MAX_REVIEW_BYTES:
        raise ValueError('Xetra review is empty or exceeds its size limit')
    nonce = os.urandom(NONCE_SIZE)
    return AAD + nonce + review_cipher(key).encrypt(nonce, payload, AAD)


def fetch_review(expected_sha256, key):
    if not re.fullmatch(r'[a-f0-9]{64}', expected_sha256):
        raise ValueError('Expected the SHA-256 of the encrypted Xetra review')
    url = os.environ.get('INVESTMENT_XETRA_REVIEW_URL')
    if not url:
        raise ValueError('Missing Actions secret: INVESTMENT_XETRA_REVIEW_URL')
    token = os.environ.get('INVESTMENT_XETRA_REVIEW_TOKEN')
    try:
        encrypted = read_url(url, hosts={urlsplit(url).hostname}, limit=MAX_ENCRYPTED,
                             headers={'Authorization': 'Bearer ' + token} if token else None)
    except (ValueError, OSError):
        raise ValueError('Private Xetra review download failed') from None
    if not hmac.compare_digest(sha256(encrypted).hexdigest(), expected_sha256):
        raise ValueError('Encrypted Xetra review digest does not match')
    if not encrypted.startswith(AAD) or not len(AAD) + NONCE_SIZE + TAG_SIZE < len(encrypted) <= MAX_ENCRYPTED:
        raise ValueError('Invalid encrypted Xetra review envelope')
    nonce_end = len(AAD) + NONCE_SIZE
    try:
        return review_cipher(key).decrypt(encrypted[len(AAD):nonce_end], encrypted[nonce_end:], AAD)
    except InvalidTag:
        raise ValueError('Encrypted Xetra review authentication failed') from None


def main():
    from pm_scraper.actions_runner import key_bytes

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('review', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with args.review.open('rb') as stream:
        encrypted = encrypt_review(stream.read(MAX_REVIEW_BYTES + 1), key_bytes(os.environ['STATE_ENCRYPTION_KEY']))
    descriptor = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(encrypted)
    print(sha256(encrypted).hexdigest())


if __name__ == '__main__':
    main()
