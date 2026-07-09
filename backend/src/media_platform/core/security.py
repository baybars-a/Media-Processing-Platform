"""Password hashing (Argon2id) and JWT access tokens.

Kept free of FastAPI/DB imports: pure functions over primitives, unit-testable
without any infrastructure.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

_hasher = PasswordHasher()  # library defaults follow current OWASP guidance


class InvalidTokenError(Exception):
    """Token is missing, malformed, expired, or signed with the wrong key."""


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerificationError:
        return False


def create_access_token(*, user_id: UUID, secret: str, algorithm: str, ttl: timedelta) -> str:
    now = datetime.now(UTC)
    claims = {"sub": str(user_id), "iat": now, "exp": now + ttl}
    return jwt.encode(claims, secret, algorithm=algorithm)


def decode_access_token(token: str, *, secret: str, algorithms: list[str]) -> UUID:
    try:
        claims = jwt.decode(token, secret, algorithms=algorithms)
        return UUID(claims["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise InvalidTokenError(str(exc)) from exc
