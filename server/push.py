"""Web Push: a message to a phone or computer the player allowed.

The browser gives each device an address at its maker's push service and two
keys. The message is encrypted for that device (RFC 8291, ``http_ece``), so the
push service carries it without being able to read it, and the request is signed
with this site's own key (VAPID, RFC 8292), made once and kept in the database.
"""

from __future__ import annotations

import base64
import json
import logging
import sqlite3
import time
from typing import Any
from urllib.parse import urlsplit

import http_ece
import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

logger = logging.getLogger("server.push")

#: The push services of the browsers. A device's address comes from the page, so
#: anything else would let a visitor make this server call a host they choose.
HOSTS = ("fcm.googleapis.com", "push.services.mozilla.com", "push.apple.com", "notify.windows.com")
#: An undelivered reminder is worthless the next morning.
KEEP_SECONDS = 4 * 3600
TOKEN_SECONDS = 12 * 3600

#: Seam for tests: ``(url, content, headers) -> status code``.
POST: Any = None

_CURVE = ec.SECP256R1()


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def site_key(connection: sqlite3.Connection) -> ec.EllipticCurvePrivateKey:
    """This site's signing key. Changing it would silence every device."""

    def stored() -> sqlite3.Row | None:
        return connection.execute("SELECT value FROM site_keys WHERE name = 'push'").fetchone()

    row = stored()
    if row is None:
        made = ec.generate_private_key(_CURVE).private_numbers().private_value
        with connection:
            connection.execute(
                "INSERT OR IGNORE INTO site_keys (name, value) VALUES ('push', ?)",
                (_b64(made.to_bytes(32, "big")),),
            )
        row = stored()
    return ec.derive_private_key(int.from_bytes(_unb64(row["value"]), "big"), _CURVE)


def public_key(connection: sqlite3.Connection) -> str:
    return _b64(_point(site_key(connection).public_key()))


def check_device(endpoint: str, p256dh: str, auth: str) -> None:
    """``ValueError`` unless this is a real device at a known push service."""

    url = urlsplit(endpoint)
    host = (url.hostname or "").lower()
    if (
        url.scheme != "https" or url.port not in (None, 443) or url.username or url.password
        or not any(host == h or host.endswith(f".{h}") for h in HOSTS)
    ):
        raise ValueError("This browser’s push service is not supported.")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(_CURVE, _unb64(p256dh))
        good = len(_unb64(auth)) == 16
    except ValueError:
        good = False
    if not good:
        raise ValueError("The browser sent keys that cannot be used.")


def _signature(key: ec.EllipticCurvePrivateKey, endpoint: str, origin: str) -> str:
    """The ``Authorization`` header: who is sending, to whom, and until when."""

    url = urlsplit(endpoint)
    parts = [
        _b64(json.dumps(part, separators=(",", ":")).encode("utf-8"))
        for part in (
            {"typ": "JWT", "alg": "ES256"},
            {"aud": f"{url.scheme}://{url.netloc}", "exp": int(time.time()) + TOKEN_SECONDS, "sub": origin},
        )
    ]
    signed = ".".join(parts).encode("ascii")
    r, s = decode_dss_signature(key.sign(signed, ec.ECDSA(hashes.SHA256())))
    token = f"{'.'.join(parts)}.{_b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"
    return f"vapid t={token}, k={_b64(_point(key.public_key()))}"


def _post(url: str, content: bytes, headers: dict[str, str]) -> int:
    # A push service never redirects; following one would undo ``check_device``.
    return httpx.post(url, content=content, headers=headers, timeout=15, follow_redirects=False).status_code


def send(connection: sqlite3.Connection, device: sqlite3.Row, message: dict[str, str]) -> bool:
    """Deliver to one device. One that is gone for good is forgotten."""

    try:
        body = http_ece.encrypt(
            json.dumps(message, ensure_ascii=False).encode("utf-8"),
            private_key=ec.generate_private_key(_CURVE), dh=_unb64(device["p256dh"]),
            auth_secret=_unb64(device["auth"]), version="aes128gcm",
        )
        status = (POST or _post)(device["endpoint"], body, {
            "Authorization": _signature(site_key(connection), device["endpoint"], device["origin"]),
            "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
            "TTL": str(KEEP_SECONDS), "Urgency": "normal",
        })
    except (httpx.HTTPError, http_ece.ECEException, ValueError, InvalidSignature):
        logger.warning("a reminder could not be sent", exc_info=True)
        return False
    if status in (404, 410):
        with connection:
            connection.execute("DELETE FROM push_devices WHERE id = ?", (device["id"],))
        return False
    if status >= 300:
        logger.warning("the push service answered %s", status)
        return False
    return True


__all__ = ["HOSTS", "check_device", "public_key", "send", "site_key"]
