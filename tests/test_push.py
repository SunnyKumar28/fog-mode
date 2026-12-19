import json
import os
import struct

import pytest
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fogmode import push
from fogmode.push import _hkdf, _point, b64u, unb64u


def _browser():
    """What a browser holds for one subscription: its key pair and auth secret."""
    key = ec.generate_private_key(ec.SECP256R1())
    auth = os.urandom(16)
    sub = {
        "endpoint": "https://fcm.googleapis.com/fcm/send/abc123",
        "keys": {"p256dh": b64u(_point(key.public_key())), "auth": b64u(auth)},
    }
    return key, auth, sub


def _decrypt(body: bytes, key, auth: bytes) -> bytes:
    """The browser's side of RFC 8291, written out separately to check ours."""
    salt, (rs, idlen) = body[:16], struct.unpack("!IB", body[16:21])
    as_point = body[21 : 21 + idlen]
    assert rs == 4096
    server = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_point)
    shared = key.exchange(ec.ECDH(), server)
    ua_point = _point(key.public_key())
    ikm = _hkdf(auth, shared, b"WebPush: info\x00" + ua_point + as_point, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


def test_only_the_subscribed_browser_can_read_the_message():
    key, auth, sub = _browser()
    message = json.dumps({"title": "At risk: you may miss 19725"}).encode()
    body = push.encrypt(message, sub["keys"]["p256dh"], sub["keys"]["auth"])
    assert message not in body
    assert _decrypt(body, key, auth) == message
    other, _, _ = _browser()
    with pytest.raises(InvalidTag):
        _decrypt(body, other, auth)


def test_the_vapid_header_is_signed_by_our_key():
    pem = push.new_private_key()
    header = push.vapid_header(
        "https://fcm.googleapis.com/fcm/send/x", pem, "https://example.com", now=1000
    )
    token, k = header.removeprefix("vapid t=").split(", k=")
    head, body, sig = token.split(".")
    claims = json.loads(unb64u(body))
    assert claims == {
        "aud": "https://fcm.googleapis.com",
        "exp": 1000 + 12 * 3600,
        "sub": "https://example.com",
    }
    assert k == push.public_key(pem)
    raw = unb64u(sig)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(k))
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    public.verify(der, f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))  # raises if forged


def test_subscriptions_must_point_at_a_real_push_service():
    _, _, sub = _browser()
    assert push.check_subscription(sub) == sub
    for endpoint in (
        "http://fcm.googleapis.com/fcm/send/x",  # not https
        "https://evil.example.com/fcm.googleapis.com",  # some other host
        "https://fcm.googleapis.com.evil.com/x",  # look-alike host
        "https://169.254.169.254/latest/meta-data",  # the Lambda's own metadata
    ):
        with pytest.raises(ValueError):
            push.check_subscription(sub | {"endpoint": endpoint})
    with pytest.raises(ValueError):
        push.check_subscription(sub | {"keys": {"p256dh": sub["keys"]["p256dh"], "auth": "AAAA"}})
    with pytest.raises(ValueError):
        push.check_subscription({"endpoint": sub["endpoint"]})
    ok_hosts = (
        "https://updates.push.services.mozilla.com/wpush/v2/x",
        "https://web.push.apple.com/x",
        "https://wns2-par02p.notify.windows.com/w/?token=x",
    )
    for endpoint in ok_hosts:
        assert push.check_subscription(sub | {"endpoint": endpoint})["endpoint"] == endpoint
