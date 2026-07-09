from datetime import timedelta
from uuid import uuid4

import pytest

from media_platform.core import security

SECRET = "unit-test-secret-0123456789abcdef0123456789"


def test_password_hash_roundtrip() -> None:
    hashed = security.hash_password("correct horse battery staple")
    assert hashed != "correct horse battery staple"
    assert security.verify_password("correct horse battery staple", hashed)
    assert not security.verify_password("wrong password", hashed)


def test_token_roundtrip() -> None:
    user_id = uuid4()
    token = security.create_access_token(
        user_id=user_id, secret=SECRET, algorithm="HS256", ttl=timedelta(minutes=5)
    )
    assert security.decode_access_token(token, secret=SECRET, algorithms=["HS256"]) == user_id


def test_expired_token_rejected() -> None:
    token = security.create_access_token(
        user_id=uuid4(), secret=SECRET, algorithm="HS256", ttl=timedelta(seconds=-1)
    )
    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(token, secret=SECRET, algorithms=["HS256"])


def test_wrong_secret_rejected() -> None:
    token = security.create_access_token(
        user_id=uuid4(), secret=SECRET, algorithm="HS256", ttl=timedelta(minutes=5)
    )
    with pytest.raises(security.InvalidTokenError):
        security.decode_access_token(
            token, secret="another-secret-0123456789abcdef01234567", algorithms=["HS256"]
        )
