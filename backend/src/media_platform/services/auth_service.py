from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from media_platform.core import security
from media_platform.models.user import User
from media_platform.services.exceptions import (
    EmailAlreadyRegisteredError,
    InvalidCredentialsError,
)


@dataclass
class AuthService:
    session: Session

    def register(self, *, email: str, password: str) -> User:
        normalized = email.strip().lower()
        existing = self.session.scalars(select(User).where(User.email == normalized)).first()
        if existing is not None:
            raise EmailAlreadyRegisteredError("an account with this email already exists")
        user = User(email=normalized, password_hash=security.hash_password(password))
        self.session.add(user)
        self.session.flush()
        return user

    def authenticate(self, *, email: str, password: str) -> User:
        normalized = email.strip().lower()
        user = self.session.scalars(select(User).where(User.email == normalized)).first()
        # Same error for unknown email and wrong password: don't leak which
        # emails have accounts.
        if user is None or not security.verify_password(password, user.password_hash):
            raise InvalidCredentialsError("invalid email or password")
        return user
