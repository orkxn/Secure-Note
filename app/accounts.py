"""Account life cycle: password reset links and closing accounts (KVKK deletion requests)."""

import hashlib
import secrets
from datetime import timedelta

from sqlalchemy import delete, exists, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    CourseSubscription,
    Document,
    Download,
    Notification,
    PasswordReset,
    User,
    UserStatus,
    utcnow,
)
from app.security import end_all_sessions

RESET_LINK_LIFETIME = timedelta(hours=24)
# Registrations whose address was never confirmed are deleted after this long.
UNVERIFIED_REGISTRATION_LIFETIME = timedelta(days=7)
# Links requested by e-mail ("Şifremi unuttum") are short-lived: mailboxes are often read later
# on shared or lost devices.
MAIL_RESET_LINK_LIFETIME = timedelta(hours=1)
# Never a valid argon2 hash, so no password matches it.
_UNUSABLE_PASSWORD = "!closed"  # noqa: S105 (not a password: a marker that never verifies)


def needs_email_verification(user: User) -> bool:
    """New accounts confirm their address before an admin can approve them (when e-mail
    works). Accounts approved before that rule existed are not affected."""
    return (
        get_settings().mail_enabled
        and user.status == UserStatus.PENDING
        and not user.email_verified
    )


def remove_second_factors(user: User) -> None:
    """Turn off two-factor authentication (lost phone, closed account)."""
    user.totp_secret = user.totp_pending = None
    user.totp_last_step = None


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_reset_token(
    db: Session,
    user: User,
    admin: User | None,
    lifetime: timedelta = RESET_LINK_LIFETIME,
) -> str:
    """A new one-time reset token for `user`; earlier unused ones stop working. Caller commits.

    `admin` is the administrator who made the link, or None when the user asked by e-mail.
    """
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    token = secrets.token_urlsafe(32)
    now = utcnow()
    db.add(
        PasswordReset(
            token_hash=_hash(token),
            user_id=user.id,
            created_by=admin.id if admin else None,
            created_at=now,
            expires_at=now + lifetime,
        )
    )
    return token


def find_reset(db: Session, token: str) -> PasswordReset | None:
    if not token or len(token) > 100:
        return None
    reset = db.scalar(select(PasswordReset).where(PasswordReset.token_hash == _hash(token)))
    if reset is None or reset.expires_at <= utcnow() or reset.user.is_closed:
        return None
    return reset


def close_account(db: Session, user: User) -> None:
    """Close an account at once. Caller commits.

    Login data (e-mail, password, 2FA) and followed courses are wiped and the account can no
    longer be used.
    Name and student number stay only while download records still refer to the account
    (they are evidence for RETENTION_DAYS); `purge_closed_accounts` deletes the row after that.
    """
    now = utcnow()
    user.closed_at = now
    user.status = UserStatus.BLOCKED
    user.email = f"closed-{user.id}@closed.invalid"
    user.password_hash = _UNUSABLE_PASSWORD
    remove_second_factors(user)
    end_all_sessions(db, user.id)
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    user.email_verified_at = None
    db.execute(delete(CourseSubscription).where(CourseSubscription.user_id == user.id))
    db.execute(delete(Notification).where(Notification.user_id == user.id))
    # Their name is no longer shown on notes they shared.
    db.execute(update(Document).where(Document.uploaded_by == user.id).values(show_uploader=False))


def purge_unverified_registrations(db: Session) -> int:
    """Delete applications whose e-mail address was not confirmed in time. Caller commits.

    Only while e-mail works: without it nobody can confirm, and every application waits for
    an admin as before. Such accounts never logged in, so nothing refers to them.
    """
    if not get_settings().mail_enabled:
        return 0
    cutoff = utcnow() - UNVERIFIED_REGISTRATION_LIFETIME
    ids = db.scalars(
        select(User.id).where(
            User.status == UserStatus.PENDING,
            User.email_verified_at.is_(None),
            User.created_at < cutoff,
            ~exists().where(Download.user_id == User.id),
        )
    ).all()
    if ids:
        db.execute(delete(User).where(User.id.in_(ids)))
    return len(ids)


def purge_closed_accounts(db: Session) -> int:
    """Delete closed accounts that no download record refers to any more. Caller commits."""
    has_downloads = exists().where(Download.user_id == User.id)
    ids = db.scalars(select(User.id).where(User.closed_at.is_not(None), ~has_downloads)).all()
    if ids:
        db.execute(delete(User).where(User.id.in_(ids)))
    return len(ids)
