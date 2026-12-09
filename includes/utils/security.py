from datetime import datetime, timedelta, timezone
import secrets
from typing import Any, Optional
import bcrypt
import jwt

from configs.auth import auth_settings


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    salt = bcrypt.gensalt()
    return bcrypt.hashpw(password.encode("utf-8"), salt).decode("utf-8")


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify a plaintext password against its bcrypt hash."""
    try:
        return bcrypt.checkpw(
            plain_password.encode("utf-8"),
            hashed_password.encode("utf-8"),
        )
    except Exception:
        return False


def create_access_token(
    subject: str,
    expires_delta: Optional[timedelta] = None,
    extra_claims: Optional[dict[str, Any]] = None,
) -> str:
    """Create a signed JWT access token."""
    expire = datetime.now(timezone.utc) + (
        expires_delta
        or timedelta(minutes=auth_settings.access_token_expire_minutes)
    )
    payload: dict[str, Any] = {
        "sub": str(subject),
        "exp": expire,
        "iat": datetime.now(timezone.utc),
    }
    if extra_claims:
        payload.update(extra_claims)

    return jwt.encode(
        payload,
        auth_settings.secret_key,
        algorithm=auth_settings.algorithm,
    )


def decode_access_token(token: str) -> Optional[dict[str, Any]]:
    """Decode and validate a signed JWT access token.

    Returns the payload dictionary if valid, or None if expired/invalid.
    """
    try:
        return jwt.decode(
            token,
            auth_settings.secret_key,
            algorithms=[auth_settings.algorithm],
        )
    except jwt.PyJWTError:
        return None


def generate_secure_token(nbytes: int = 48) -> str:
    """Generate a cryptographically secure URL-safe random string for refresh tokens."""
    return secrets.token_urlsafe(nbytes)


def generate_numeric_otp(digits: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP of given length."""
    return "".join(str(secrets.randbelow(10)) for _ in range(digits))
