"""Seal reviewed research for import by the Actions holdout runner."""

import base64
import hmac
import zlib

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey

from .envelope import decrypt_payload, encrypt_payload


_KEY_DOMAIN = b'corrida-us-review-recipient-v1'
_PACKET_DOMAIN = b'corrida-us-review-handoff-v1'
MAX_DISPATCH_BYTES = 60_000
MAX_REVIEW_BYTES = 16_000_000


def _recipient_private(state_key: bytes) -> X25519PrivateKey:
    return X25519PrivateKey.from_private_bytes(hmac.digest(state_key, _KEY_DOMAIN, 'sha256'))


def recipient_public(state_key: bytes) -> str:
    return _recipient_private(state_key).public_key().public_bytes_raw().hex()


def seal_for_actions(review: bytes, public_hex: str) -> str:
    if not 0 < len(review) <= MAX_REVIEW_BYTES:
        raise ValueError('US review handoff exceeds the permitted review size')
    recipient = X25519PublicKey.from_public_bytes(bytes.fromhex(public_hex))
    sender = X25519PrivateKey.generate()
    public = sender.public_key().public_bytes_raw()
    packet = encrypt_payload(zlib.compress(review), sender.exchange(recipient),
                             _PACKET_DOMAIN + public, MAX_DISPATCH_BYTES)
    encoded = base64.b64encode(packet).decode('ascii')
    if len(encoded) > MAX_DISPATCH_BYTES:
        raise ValueError('US review handoff exceeds the workflow dispatch limit')
    return encoded


def open_from_dispatch(encoded: str, state_key: bytes) -> bytes:
    if not 0 < len(encoded) <= MAX_DISPATCH_BYTES:
        raise ValueError('US review handoff exceeds the workflow dispatch limit')
    packet = base64.b64decode(encoded, validate=True)
    public = packet[len(_PACKET_DOMAIN):len(_PACKET_DOMAIN) + 32]
    sender = X25519PublicKey.from_public_bytes(public)
    compressed = decrypt_payload(packet, _recipient_private(state_key).exchange(sender),
                                 _PACKET_DOMAIN + public, MAX_DISPATCH_BYTES)
    stream = zlib.decompressobj()
    try:
        review = stream.decompress(compressed, MAX_REVIEW_BYTES + 1)
    except zlib.error as error:
        raise ValueError('Invalid compressed US review handoff') from error
    if not stream.eof or stream.unused_data or not 0 < len(review) <= MAX_REVIEW_BYTES:
        raise ValueError('Invalid compressed US review handoff')
    return review
