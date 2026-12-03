import base64

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa

from kmm.kalshi.auth import KalshiAuth, KalshiSigner, load_private_key, signing_path


@pytest.fixture(scope="module")
def rsa_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_signing_path_strips_host_and_query() -> None:
    assert (
        signing_path("https://h/trade-api/v2/portfolio/orders?ticker=X&status=resting")
        == "/trade-api/v2/portfolio/orders"
    )
    assert signing_path("/trade-api/ws/v2") == "/trade-api/ws/v2"


def test_rsa_pss_signature_verifies(rsa_key) -> None:
    signer = KalshiSigner("key-123", rsa_key, clock=lambda: 1700000000.123)
    h = signer.headers("get", "https://x/trade-api/v2/portfolio/balance?a=1")
    assert h["KALSHI-ACCESS-KEY"] == "key-123"
    assert h["KALSHI-ACCESS-TIMESTAMP"] == "1700000000123"
    msg = b"1700000000123GET/trade-api/v2/portfolio/balance"
    rsa_key.public_key().verify(
        base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]),
        msg,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
        hashes.SHA256(),
    )


def test_ed25519_signature_verifies() -> None:
    key = ed25519.Ed25519PrivateKey.generate()
    signer = KalshiSigner("k", key, clock=lambda: 1.0)
    h = signer.headers("GET", "/trade-api/ws/v2")
    key.public_key().verify(
        base64.b64decode(h["KALSHI-ACCESS-SIGNATURE"]), b"1000GET/trade-api/ws/v2"
    )


def test_load_private_key_from_pem(tmp_path, rsa_key) -> None:
    pem = rsa_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    path = tmp_path / "k.pem"
    path.write_bytes(pem)
    assert isinstance(load_private_key(path), rsa.RSAPrivateKey)
    assert KalshiSigner.from_file("id", path).key_id == "id"
    with pytest.raises(ValueError):
        KalshiSigner("", rsa_key)


def test_httpx_auth_signs_request_path(rsa_key) -> None:
    auth = KalshiAuth(KalshiSigner("id", rsa_key, clock=lambda: 2.0))
    req = httpx.Request("DELETE", "https://h/trade-api/v2/portfolio/events/orders/abc?x=1")
    signed = next(auth.auth_flow(req))
    rsa_key.public_key().verify(
        base64.b64decode(signed.headers["KALSHI-ACCESS-SIGNATURE"]),
        b"2000DELETE/trade-api/v2/portfolio/events/orders/abc",
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=32),
        hashes.SHA256(),
    )
