from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from media_platform.db.base import Base, TimestampMixin, UuidPkMixin


class User(UuidPkMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # Stored lowercased (enforced in the service layer) so uniqueness is
    # case-insensitive without a Postgres-only citext dependency.
    email: Mapped[str] = mapped_column(String(320), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
