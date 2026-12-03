"""Authenticated envelopes for private investment research inputs."""
import hmac
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_SIZE = 12
TAG_SIZE = 16


def envelope_limit(domain, capacity):
    return len(domain) + NONCE_SIZE + TAG_SIZE + capacity


def encrypt_payload(payload, key, domain, capacity):
    if not payload or len(payload) > capacity:
        raise ValueError('Private research payload is empty or exceeds its size limit')
    nonce = os.urandom(NONCE_SIZE)
    cipher = AESGCM(hmac.digest(key, domain, 'sha256'))
    return domain + nonce + cipher.encrypt(nonce, payload, domain)


def decrypt_payload(encrypted, key, domain, capacity):
    minimum = envelope_limit(domain, 0)
    if not encrypted.startswith(domain) or not minimum < len(encrypted) <= envelope_limit(domain, capacity):
        raise ValueError('Invalid encrypted research envelope')
    nonce_end = len(domain) + NONCE_SIZE
    cipher = AESGCM(hmac.digest(key, domain, 'sha256'))
    try:
        return cipher.decrypt(encrypted[len(domain):nonce_end], encrypted[nonce_end:], domain)
    except InvalidTag:
        raise ValueError('Encrypted research authentication failed') from None


def write_private(path, payload):
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(payload)


def download_headers(token):
    return {'Authorization': 'Bearer ' + token} if token else None
