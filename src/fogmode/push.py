"""Browser push: a notification that rings the phone, next to each alert email.

Email does not wake a sleeping traveller; a push notification does. This is
Web Push (RFC 8291 encryption, RFC 8292 VAPID signing) written against the
`cryptography` package alone, so the Lambda package stays small.
"""

from __future__ import annotations

import base64
import json
import os
import struct
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

# Browsers' push services. Only these are contacted, so a trip page can't make
# the server send requests anywhere else.
PUSH_HOSTS = (
    "fcm.googleapis.com",  # Chrome, Edge on Android, Samsung Internet
    "push.services.mozilla.com",  # Firefox
    "push.apple.com",  # Safari, iPhone home-screen apps
    "notify.windows.com",  # Edge on Windows
)
MAX_DEVICES = 3  # per trip: the traveller and a couple of family members
TTL_S = 1800  # an alert older than 30 min is not worth showing


class Gone(Exception):
    """The browser unsubscribed or the subscription expired: forget it."""


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


# --- keys -------------------------------------------------------------------


def new_private_key() -> str:
    """A fresh VAPID signing key, as PEM text."""
    key = ec.generate_private_key(ec.SECP256R1())
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _load(pem: str) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(pem.encode(), password=None)
    assert isinstance(key, ec.EllipticCurvePrivateKey)
    return key


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def public_key(pem: str) -> str:
    """The key the browser needs to subscribe (applicationServerKey)."""
    return b64u(_point(_load(pem).public_key()))


# --- subscriptions ------------------------------------------------------------


def check_subscription(sub) -> dict:
    """A browser PushSubscription, checked and reduced to what we store."""
    if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict):
        raise ValueError("Not a push subscription.")
    endpoint, keys = sub.get("endpoint"), sub["keys"]
    if not isinstance(endpoint, str) or len(endpoint) > 1000:
        raise ValueError("Not a push subscription.")
    url = urlsplit(endpoint)
    host = url.hostname or ""
    if url.scheme != "https" or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
        raise ValueError("This browser's push service isn't supported.")
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if not isinstance(p256dh, str) or not isinstance(auth, str):
        raise ValueError("Not a push subscription.")
    point = unb64u(p256dh)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point)  # raises if bad
    if len(unb64u(auth)) != 16:
        raise ValueError("Not a push subscription.")
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}}


# --- encryption (RFC 8291, aes128gcm) -----------------------------------------


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(
    payload: bytes,
    p256dh: str,
    auth: str,
    salt: bytes | None = None,
    server: ec.EllipticCurvePrivateKey | None = None,
) -> bytes:
    """Encrypt `payload` so only the subscribed browser can read it."""
    salt = salt or os.urandom(16)
    server = server or ec.generate_private_key(ec.SECP256R1())
    ua_point = unb64u(p256dh)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_point)
    as_point = _point(server.public_key())

    shared = server.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(unb64u(auth), shared, b"WebPush: info\x00" + ua_point + as_point, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)

    record = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)  # \x02: last record
    header = salt + struct.pack("!IB", 4096, len(as_point)) + as_point
    return header + record


# --- signing (RFC 8292, VAPID) ------------------------------------------------


def vapid_header(endpoint: str, pem: str, subject: str, now: float | None = None) -> str:
    """The Authorization header that proves the push came from this server."""
    url = urlsplit(endpoint)
    claims = {"aud": f"{url.scheme}://{url.netloc}", "exp": int((now or time.time()) + 12 * 3600)}
    claims["sub"] = subject
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    key = _load(pem)
    der = key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{sig}, k={b64u(_point(key.public_key()))}"


# --- sending ------------------------------------------------------------------


def send(sub: dict, message: dict, pem: str, subject: str, urgent: bool = True) -> None:
    """Deliver one notification. Raises Gone if the browser has unsubscribed."""
    data = json.dumps(message, separators=(",", ":")).encode()
    req = urllib.request.Request(
        sub["endpoint"],
        data=encrypt(data, sub["keys"]["p256dh"], sub["keys"]["auth"]),
        method="POST",
        headers={
            "Authorization": vapid_header(sub["endpoint"], pem, subject),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "TTL": str(TTL_S),
            # High urgency gets through a phone's battery saver while it sleeps.
            "Urgency": "high" if urgent else "normal",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=10):
            pass
    except urllib.error.HTTPError as err:
        if err.code in (404, 410):
            raise Gone(sub["endpoint"]) from err
        raise
