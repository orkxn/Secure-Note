"""ORM models. See MIMARI.md section 5."""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, UTCDateTime


def utcnow() -> datetime:
    # All timestamps are stored in UTC; conversion to local time happens in the UI.
    return datetime.now(UTC)


class UserRole(enum.StrEnum):
    ADMIN = "admin"
    USER = "user"


class UserStatus(enum.StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    BLOCKED = "blocked"


def _str_enum(enum_cls: type[enum.Enum], name: str) -> Enum:
    # native_enum=False -> VARCHAR + CHECK constraint, which behaves the same on SQLite and
    # PostgreSQL.
    return Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=16,
        values_callable=lambda members: [m.value for m in members],
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    student_no: Mapped[str | None] = mapped_column(String(50), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(_str_enum(UserRole, "user_role"), default=UserRole.USER)
    status: Mapped[UserStatus] = mapped_column(
        _str_enum(UserStatus, "user_status"), default=UserStatus.PENDING
    )
    kvkk_accepted_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Set when the account is closed (by its owner or an admin). Login data is wiped at once;
    # the row itself is deleted once no download record refers to it any more.
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Two-factor authentication (TOTP). `totp_pending` holds a secret during setup only.
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    totp_pending: Mapped[str | None] = mapped_column(String(64))
    # Last accepted time step, so one code cannot be used twice.
    totp_last_step: Mapped[int | None] = mapped_column(Integer)
    # Set when the owner opened a confirmation link sent to `email`; cleared when it changes.
    # Notification e-mails go to confirmed addresses only.
    email_verified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    downloads: Mapped[list["Download"]] = relationship(back_populates="user")

    @property
    def is_admin(self) -> bool:
        return self.role == UserRole.ADMIN

    @property
    def is_active(self) -> bool:
        return self.status == UserStatus.ACTIVE

    @property
    def is_closed(self) -> bool:
        return self.closed_at is not None

    @property
    def has_2fa(self) -> bool:
        return self.totp_secret is not None

    @property
    def email_verified(self) -> bool:
        return self.email_verified_at is not None

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r} role={self.role} status={self.status}>"


class Document(Base):
    __tablename__ = "documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    course: Mapped[str] = mapped_column(String(100), index=True)
    # Derived from title/course/description (app/courses.py); stored so SQLite can group,
    # filter and search without loading every document.
    course_key: Mapped[str] = mapped_column(String(100), index=True, server_default="")
    search_text: Mapped[str] = mapped_column(Text, server_default="")
    # original_filename is display-only; it is never used to build a filesystem path.
    original_filename: Mapped[str] = mapped_column(String(255))
    original_path: Mapped[str] = mapped_column(String(500))
    master_pdf_path: Mapped[str] = mapped_column(String(500))
    page_count: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # The uploader decides whether other users see their name on the note.
    show_uploader: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # True when the uploader took the note down themselves; only then may they republish it.
    withdrawn: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    uploader: Mapped[User | None] = relationship()
    downloads: Mapped[list["Download"]] = relationship(back_populates="document")

    def __repr__(self) -> str:
        return f"<Document id={self.id} title={self.title!r}>"


class Download(Base):
    __tablename__ = "downloads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    # RESTRICT: download records are evidence, a user/document with downloads must not vanish.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="RESTRICT"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    ip_address: Mapped[str | None] = mapped_column(String(45))  # 45 = max IPv6 text length
    user_agent: Mapped[str | None] = mapped_column(String(512))

    user: Mapped[User] = relationship(back_populates="downloads")
    document: Mapped[Document] = relationship(back_populates="downloads")

    def __repr__(self) -> str:
        return f"<Download code={self.code} user_id={self.user_id} document_id={self.document_id}>"


class UserSession(Base):
    """Server-side login session. Only a hash of the cookie token is stored."""

    __tablename__ = "sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)

    user: Mapped[User] = relationship()


class PasswordReset(Base):
    """One-time password reset link created by an admin. Only a hash of the token is stored."""

    __tablename__ = "password_resets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)

    user: Mapped[User] = relationship(foreign_keys=[user_id])


class AuditEvent(Base):
    """Who did what: admin actions, investigations and account security events."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    action: Mapped[str] = mapped_column(String(50), index=True)
    target_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    target_document_id: Mapped[int | None] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    detail: Mapped[str | None] = mapped_column(String(500))
    ip_address: Mapped[str | None] = mapped_column(String(45))

    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])
    target_user: Mapped[User | None] = relationship(foreign_keys=[target_user_id])
    target_document: Mapped[Document | None] = relationship()


class CourseSubscription(Base):
    """A course a user follows: they are e-mailed when a note is published in it."""

    __tablename__ = "course_subscriptions"
    __table_args__ = (UniqueConstraint("user_id", "course_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    # Grouping key (app/courses.py); `course` is the spelling shown when no note exists yet.
    course_key: Mapped[str] = mapped_column(String(100), index=True)
    course: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Notification(Base):
    """A note a user is to be told about (outbox). One row per user and note, ever, so nobody
    hears about the same note twice. `sent_at` stays empty until the e-mail went out."""

    __tablename__ = "notifications"
    __table_args__ = (UniqueConstraint("user_id", "document_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    document_id: Mapped[int] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    # Failed delivery attempts; after a few the row is given up (sent_at stays empty).
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    user: Mapped[User] = relationship()
    document: Mapped[Document] = relationship()
