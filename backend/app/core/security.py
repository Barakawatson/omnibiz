"""Passwords (legacy-compatible bcrypt), PINs (Argon2id) and JWTs (EdDSA)."""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import bcrypt
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.core.config import get_settings

_ph = PasswordHasher()
_key: Ed25519PrivateKey | None = None


def utcnow() -> datetime:
    """Naive UTC, matching DATETIME(6) columns (CLAUDE.md: stored UTC)."""
    return datetime.now(UTC).replace(tzinfo=None)


# ---------- passwords -----------------------------------------------------

def hash_password(password: str, cost: int | None = None) -> str:
    cost = cost or get_settings().bcrypt_target_cost
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=cost)).decode()


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a bcrypt hash, including PHP password_hash() output ($2y$).

    $2y$ and $2b$ are the same algorithm; we rewrite the prefix for the comparison only.
    """
    try:
        h = stored_hash
        if h.startswith("$2y$"):
            h = "$2b$" + h[4:]
        return bcrypt.checkpw(password.encode(), h.encode())
    except ValueError:
        return False


def password_needs_rehash(stored_hash: str) -> bool:
    try:
        cost = int(stored_hash.split("$")[2])
    except (IndexError, ValueError):
        return True
    return cost < get_settings().bcrypt_target_cost


def hash_pin(pin: str) -> str:
    return _ph.hash(pin)


def verify_pin(pin: str, stored: str) -> bool:
    try:
        return _ph.verify(stored, pin)
    except (VerifyMismatchError, InvalidHashError):
        return False


# ---------- tokens --------------------------------------------------------

def _dev_key_pem() -> str:
    """Local-development signing key, kept so API restarts do not log everyone out.

    Lives in the user's home (never the app directory or the repo), is created atomically and owner-only, and is
    REFUSED on read if other users can access it. Only reachable when OMNIBIZ_ENV=development is set explicitly.
    """
    path = Path(os.environ.get("OMNIBIZ_DEV_KEY_PATH") or Path.home() / ".omnibiz" / "jwt-dev-key.pem")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    pem = ""
    try:
        gen = Ed25519PrivateKey.generate()
        pem = gen.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)  # fails if it already exists: no overwrite, no race
        with os.fdopen(fd, "w") as f:
            f.write(pem)
    except FileExistsError:
        if os.name != "nt" and path.stat().st_mode & 0o077:  # Windows has no POSIX mode bits; its home dir is per-user
            raise RuntimeError(f"{path} is readable by other users; chmod 600 it or delete it") from None
        pem = path.read_text()
    return pem


def _private_key() -> Ed25519PrivateKey:
    global _key
    if _key is None:
        cfg = get_settings()
        pem = cfg.jwt_private_key_pem
        if not pem and cfg.env == "production":
            # An ephemeral key would sign tokens no other worker (or a restarted one) can verify, logging everyone out.
            raise RuntimeError("OMNIBIZ_JWT_PRIVATE_KEY_PEM is required when OMNIBIZ_ENV=production")
        if not pem and cfg.env == "development":
            pem = _dev_key_pem()
        if pem:
            loaded = serialization.load_pem_private_key(pem.encode(), password=None)
            assert isinstance(loaded, Ed25519PrivateKey)
            _key = loaded
        else:
            _key = Ed25519PrivateKey.generate()  # env=test
    return _key


def create_access_token(claims: dict[str, Any], minutes: int | None = None) -> str:
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=minutes or get_settings().access_token_minutes)
    payload = {**claims, "iat": int(now.timestamp()), "exp": int(exp.timestamp())}
    return jwt.encode(payload, _private_key(), algorithm="EdDSA")


def decode_access_token(token: str) -> dict[str, Any]:
    return jwt.decode(token, _private_key().public_key(), algorithms=["EdDSA"])


def new_refresh_token() -> tuple[str, str]:
    """(raw token to give the client, sha256 hex to store)."""
    raw = secrets.token_urlsafe(48)
    return raw, hash_token(raw)


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()
