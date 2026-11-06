"""Keys, signatures and user tokens."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time

import jwt

SIGNATURE_TOLERANCE_SECONDS = 300


def new_id(prefix: str, nbytes: int = 8) -> str:
    return f"{prefix}_{secrets.token_hex(nbytes)}"


def new_case_id() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I: easy to read out on a call
    return "UD-" + "".join(secrets.choice(alphabet) for _ in range(7))


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def new_api_key() -> tuple[str, str, str]:
    """Returns (full key shown once to the partner, lookup prefix, hash to store)."""
    prefix = "uk_" + secrets.token_hex(4)
    key = prefix + "." + secrets.token_urlsafe(32)
    return key, prefix, hash_api_key(key)


def hash_api_key(key: str) -> str:
    # API keys are long random strings, so a fast hash is enough (no password stretching needed).
    return hashlib.sha256(key.encode()).hexdigest()


def key_prefix(key: str) -> str:
    return key.split(".", 1)[0]


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()


def signed_headers(secret: str, body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    return {"X-Undo-Timestamp": ts, "X-Undo-Signature": sign(secret, ts, body)}


def verify_signature(secret: str, timestamp: str | None, signature: str | None, body: bytes) -> bool:
    if not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > SIGNATURE_TOLERANCE_SECONDS:
            return False  # replayed or badly skewed
    except ValueError:
        return False
    return hmac.compare_digest(sign(secret, timestamp, body), signature)


class TokenError(Exception):
    pass


def issue_user_token(partner_id: str, secret: str, external_user_id: str, ttl: int = 900) -> str:
    """What a partner's server does to open Undo for a signed-in user (sample implementation)."""
    now = int(time.time())
    return jwt.encode(
        {"iss": partner_id, "sub": external_user_id, "aud": "undo", "iat": now, "exp": now + ttl},
        secret,
        algorithm="HS256",
    )


def read_unverified_issuer(token: str) -> str:
    try:
        return jwt.decode(token, options={"verify_signature": False})["iss"]
    except Exception as e:  # noqa: BLE001
        raise TokenError("Malformed token") from e


def verify_user_token(token: str, secret: str, partner_id: str, max_ttl: int) -> str:
    try:
        claims = jwt.decode(
            token, secret, algorithms=["HS256"], audience="undo", issuer=partner_id,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
    except jwt.PyJWTError as e:
        raise TokenError(str(e)) from e
    if claims["exp"] - claims["iat"] > max_ttl:
        raise TokenError("Token lifetime too long")
    return str(claims["sub"])


STAFF_ROLES = ("agent", "admin")


def issue_staff_token(partner_id: str, secret: str, staff_id: str, role: str = "agent", ttl: int = 3600) -> str:
    """What a partner's SSO does to open the ops console for a support agent (sample implementation)."""
    now = int(time.time())
    return jwt.encode(
        {"iss": partner_id, "sub": staff_id, "aud": "undo-ops", "role": role, "iat": now, "exp": now + ttl},
        secret,
        algorithm="HS256",
    )


def verify_staff_token(token: str, secret: str, partner_id: str, max_ttl: int) -> tuple[str, str]:
    try:
        claims = jwt.decode(
            token, secret, algorithms=["HS256"], audience="undo-ops", issuer=partner_id,
            options={"require": ["exp", "iat", "sub", "iss", "aud", "role"]},
        )
    except jwt.PyJWTError as e:
        raise TokenError(str(e)) from e
    if claims["exp"] - claims["iat"] > max_ttl:
        raise TokenError("Token lifetime too long")
    if claims["role"] not in STAFF_ROLES:
        raise TokenError("Unknown role")
    return str(claims["sub"]), str(claims["role"])
