"""Password hashing, JWTs, token encryption and callback signatures."""
import base64
import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta
from uuid import UUID

import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def create_access_token(customer_id: UUID) -> tuple[str, int]:
    s = get_settings()
    expires_in = s.jwt_expires_minutes * 60
    now = datetime.now(UTC)
    payload = {
        "sub": str(customer_id),
        "type": "access",
        "iat": now,
        "exp": now + timedelta(seconds=expires_in),
    }
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm), expires_in


def decode_access_token(token: str) -> UUID:
    """Return the customer id from a valid token; raises jwt.PyJWTError otherwise."""
    s = get_settings()
    payload = jwt.decode(
        token, s.jwt_secret, algorithms=[s.jwt_algorithm], options={"require": ["sub", "exp"]}
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("wrong token type")
    return UUID(payload["sub"])


def _fernet() -> Fernet:
    return Fernet(get_settings().token_encryption_key.encode())


def encrypt_secret(value: str) -> str:
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value: str) -> str:
    try:
        return _fernet().decrypt(value.encode()).decode()
    except InvalidToken as exc:
        raise ValueError("cannot decrypt stored secret") from exc


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def hmac_sign(timestamp: str, raw_body: bytes, secret: str | None = None) -> str:
    key = (secret or get_settings().n8n_callback_secret).encode()
    msg = timestamp.encode() + b"." + raw_body
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def verify_callback_signature(timestamp: str | None, signature: str | None, raw_body: bytes) -> bool:
    if not timestamp or not signature:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    if abs(time.time() - ts) > get_settings().callback_max_skew_seconds:
        return False
    expected = hmac_sign(timestamp, raw_body)
    return hmac.compare_digest(expected, signature.lower())
