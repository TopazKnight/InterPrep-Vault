"""Password hashing, JWT session cookies, and user authentication dependencies."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from uuid import UUID

import bcrypt
import jwt
from fastapi import HTTPException, Request, Response, status

JWT_ALGORITHM = "HS256"
COOKIE_NAME = "access_token"
MIN_PASSWORD_BYTES = 8
MAX_PASSWORD_BYTES = 72
MIN_JWT_SECRET_BYTES = 32
PLACEHOLDER_JWT_SECRET = "replace-with-at-least-32-random-bytes-hex"


def get_jwt_secret() -> str:
    """Load JWT_SECRET strictly from the server environment."""
    secret = os.getenv("JWT_SECRET", "").strip()
    if not secret:
        raise RuntimeError("JWT_SECRET environment variable is required")
    if secret == PLACEHOLDER_JWT_SECRET:
        raise RuntimeError("JWT_SECRET must be changed from the .env.example placeholder")
    if len(secret.encode("utf-8")) < MIN_JWT_SECRET_BYTES:
        raise RuntimeError(
            f"JWT_SECRET must be at least {MIN_JWT_SECRET_BYTES} UTF-8 bytes"
        )
    return secret


def _get_expire_minutes() -> int:
    raw = os.getenv("JWT_EXPIRE_MINUTES", "10080").strip()
    try:
        minutes = int(raw)
    except ValueError as exc:
        raise RuntimeError("JWT_EXPIRE_MINUTES must be an integer") from exc
    if minutes <= 0:
        raise RuntimeError("JWT_EXPIRE_MINUTES must be positive")
    return minutes


def _is_cookie_secure() -> bool:
    return os.getenv("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"}


def validate_password_bytes(password: str) -> bytes:
    """Validate bcrypt's 8-72 UTF-8 byte constraints."""
    encoded = password.encode("utf-8")
    if len(encoded) < MIN_PASSWORD_BYTES:
        raise ValueError(f"Password must be at least {MIN_PASSWORD_BYTES} bytes")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password must not exceed {MAX_PASSWORD_BYTES} UTF-8 bytes")
    return encoded


def hash_password(password: str) -> str:
    """Hash a plaintext password using bcrypt."""
    raw = validate_password_bytes(password)
    hashed = bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12))
    return hashed.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against a stored bcrypt hash."""
    if not password or not password_hash:
        return False
    raw = password.encode("utf-8")
    if len(raw) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(raw, password_hash.encode("utf-8"))
    except ValueError:
        return False


def create_access_token(user_id: UUID | str, email: str) -> str:
    """Mint a signed HS256 JWT for the authenticated user."""
    now = datetime.now(timezone.utc)
    expire_minutes = _get_expire_minutes()
    payload = {
        "sub": str(user_id),
        "email": email,
        "iat": now,
        "exp": now + timedelta(minutes=expire_minutes),
    }
    return jwt.encode(payload, get_jwt_secret(), algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """Verify signature and expiration of a JWT access token."""
    return jwt.decode(token, get_jwt_secret(), algorithms=[JWT_ALGORITHM])


def set_auth_cookie(response: Response, token: str) -> None:
    """Attach the JWT as an HTTP-only SameSite=Lax cookie."""
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(),
        path="/",
        max_age=_get_expire_minutes() * 60,
    )


def clear_auth_cookie(response: Response) -> None:
    """Remove the authentication cookie."""
    response.delete_cookie(
        key=COOKIE_NAME,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(),
        path="/",
    )


def _extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(COOKIE_NAME, "").strip()
    return cookie_token or None


async def get_current_user(request: Request) -> dict:
    """FastAPI dependency returning the authenticated user record or HTTP 401."""
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
    token = _extract_token(request)
    if not token:
        raise unauthorized

    try:
        payload = decode_access_token(token)
        user_id = UUID(str(payload.get("sub", "")))
    except (jwt.PyJWTError, ValueError) as exc:
        raise unauthorized from exc

    email = payload.get("email")
    if not isinstance(email, str) or not email.strip():
        raise unauthorized

    return {"id": user_id, "email": email}
