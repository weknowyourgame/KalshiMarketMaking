"""Kalshi API-key request signing.

Every request carries ``KALSHI-ACCESS-KEY`` (key id), ``KALSHI-ACCESS-TIMESTAMP`` (ms since the
epoch) and ``KALSHI-ACCESS-SIGNATURE``: base64 of a signature over
``timestamp + METHOD + path``, where ``path`` includes the ``/trade-api/v2`` prefix and
excludes the query string. RSA keys sign with PSS (MGF1-SHA256, salt = digest length) over
SHA-256; Ed25519 keys sign the message directly. The websocket handshake signs
``GET /trade-api/ws/v2``.
"""

from __future__ import annotations

import base64
import time
from collections.abc import Callable, Generator
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

PrivateKey = rsa.RSAPrivateKey | ed25519.Ed25519PrivateKey


def load_private_key(path: str | Path, password: bytes | None = None) -> PrivateKey:
    key = serialization.load_pem_private_key(Path(path).read_bytes(), password=password)
    if not isinstance(key, (rsa.RSAPrivateKey, ed25519.Ed25519PrivateKey)):
        raise TypeError("Kalshi keys must be RSA or Ed25519")
    return key


def signing_path(url_or_path: str) -> str:
    """Path component used in the signature: no scheme/host, no query string."""
    return urlsplit(url_or_path).path or "/"


def sign_message(key: PrivateKey, message: bytes) -> str:
    if isinstance(key, ed25519.Ed25519PrivateKey):
        sig = key.sign(message)
    else:
        sig = key.sign(
            message,
            padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.DIGEST_LENGTH),
            hashes.SHA256(),
        )
    return base64.b64encode(sig).decode("ascii")


class KalshiSigner:
    def __init__(
        self, key_id: str, key: PrivateKey, clock: Callable[[], float] = time.time
    ) -> None:
        if not key_id:
            raise ValueError("key_id is required")
        self.key_id = key_id
        self._key = key
        self._clock = clock

    @classmethod
    def from_file(cls, key_id: str, path: str | Path) -> KalshiSigner:
        return cls(key_id, load_private_key(path))

    def headers(self, method: str, url_or_path: str) -> dict[str, str]:
        ts = str(int(self._clock() * 1000))
        message = (ts + method.upper() + signing_path(url_or_path)).encode()
        return {
            "KALSHI-ACCESS-KEY": self.key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": sign_message(self._key, message),
        }


class KalshiAuth(httpx.Auth):
    """httpx auth hook that signs each outgoing request."""

    def __init__(self, signer: KalshiSigner) -> None:
        self.signer = signer

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response, None]:
        request.headers.update(self.signer.headers(request.method, request.url.path))
        yield request
