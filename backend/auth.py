"""Password hashing, session tokens, and the authenticated-account dependency."""

from __future__ import annotations

import base64
import binascii
import hmac
import secrets
import threading
from typing import Optional
from uuid import UUID

import jwt
from argon2 import PasswordHasher, extract_parameters
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from fastapi import Depends, Header, HTTPException
from sqlalchemy.orm import Session

import config
from config import JWT_AUDIENCE, JWT_ISSUER, JWT_SECRET, TOKEN_TTL
from db import Account, get_db, utcnow

PASSWORD_HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=2)
PASSWORD_HASH_SLOTS = threading.BoundedSemaphore(3)


def issue_token(account: Account) -> str:
    now = utcnow()
    return jwt.encode(
        {
            "sub": str(account.id),
            "ver": account.token_version,
            "iat": now,
            "exp": now + TOKEN_TTL,
            "iss": JWT_ISSUER,
            "aud": JWT_AUDIENCE,
        },
        JWT_SECRET,
        algorithm="HS256",
    )


def current_account(
    authorization: Optional[str] = Header(default=None), db: Session = Depends(get_db)
) -> Account:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Authentication required", headers={"WWW-Authenticate": "Bearer"})
    token = authorization[7:].strip()
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=["HS256"], issuer=JWT_ISSUER, audience=JWT_AUDIENCE)
        account_id = UUID(claims["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid or expired session", headers={"WWW-Authenticate": "Bearer"})
    account = db.get(Account, account_id)
    if account is None or claims.get("ver") != account.token_version:
        raise HTTPException(status_code=401, detail="Invalid or expired session", headers={"WWW-Authenticate": "Bearer"})
    return account


def verify_password(password: str, encoded: str) -> bool:
    with PASSWORD_HASH_SLOTS:
        try:
            return PASSWORD_HASHER.verify(encoded, password)
        except (VerifyMismatchError, InvalidHashError):
            return False


def hash_password(password: str) -> str:
    with PASSWORD_HASH_SLOTS:
        return PASSWORD_HASHER.hash(password)


DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


def is_pilot_email(email: str) -> bool:
    return bool(config.PILOT_EMAIL) and email.strip().casefold() == config.PILOT_EMAIL


def pilot_hash_matches(configured: str, password: str) -> bool:
    """Checks a password against an Argon2 hash or the first server's "salt_hex:scrypt_hex" format."""
    configured = configured.strip().strip("\"'").strip()
    if not configured:
        return False
    if configured.startswith("$argon2"):
        return verify_password(password, configured)
    try:
        salt_hex, expected = (part.strip().lower() for part in configured.split(":", 1))
        # hashlib.scrypt writes 64 bytes by default; take the length from the stored value in case it differs.
        length = len(expected) // 2
        if length < 16 or len(expected) % 2:
            return False
        derived = Scrypt(salt=bytes.fromhex(salt_hex), length=length, n=2**14, r=8, p=1).derive(password.encode()).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(derived.encode("ascii"), expected.encode("ascii"))


def describe_pilot_hash(configured: str) -> str:
    """Shape of PILOT_PASSWORD_HASH for the logs, without revealing anything about the password."""
    configured = configured.strip().strip("\"'").strip()
    if not configured:
        return "not set"
    if configured.startswith("$argon2"):
        parts = configured.split("$")
        try:
            extract_parameters(configured)
            salt, digest = (len(base64.b64decode(part + "=" * (-len(part) % 4))) for part in parts[4:6])
        except (InvalidHashError, ValueError, binascii.Error):
            return f"argon2, DAMAGED ({len(configured)} chars, expected 97)"
        # check_pilot_hash.py --neu always writes a 16-byte salt and a 32-byte hash (97 chars).
        if len(parts) != 6 or (salt, digest) != (16, 32):
            return f"argon2, DAMAGED or foreign ({len(configured)} chars, salt {salt} B, hash {digest} B; expected 97, 16 B, 32 B)"
        return f"argon2, intact ({len(configured)} chars)"
    if ":" not in configured:
        return f"unknown format ({len(configured)} chars, no ':')"
    salt_hex, expected = (part.strip() for part in configured.split(":", 1))
    hex_ok = all(c in "0123456789abcdefABCDEF" for c in salt_hex + expected)
    return f"scrypt (salt {len(salt_hex)} hex chars, hash {len(expected)} hex chars{'' if hex_ok else ', NOT hex'})"


def pilot_password_ok(email: str, password: str) -> bool:
    """True when email and password match PILOT_EMAIL and PILOT_PASSWORD_HASH (operator sign-in)."""
    if not is_pilot_email(email):
        return False
    ok = pilot_hash_matches(config.PILOT_PASSWORD_HASH, password)
    if not ok:
        print(f"[auth] pilot sign-in rejected: password does not match PILOT_PASSWORD_HASH ({describe_pilot_hash(config.PILOT_PASSWORD_HASH)})", flush=True)
    return ok
