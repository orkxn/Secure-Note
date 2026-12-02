"""Course subscriptions and the e-mails they cause.

Users follow courses (by course key, app/courses.py). When a note is published in one of
them, a row is put into the `notifications` outbox. A background loop collects each user's
rows for NOTIFY_DELAY_MINUTES and then sends one e-mail listing all of them, so several
uploads in a row cause one message, and a note taken down at once is never announced.

E-mail goes to confirmed addresses only: the owner must open a link sent to the address.
"""

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import mailer
from app.config import get_settings
from app.courses import course_key, fold, normalize_course
from app.db import SessionLocal
from app.models import (
    CourseSubscription,
    Document,
    Notification,
    User,
    UserStatus,
    utcnow,
)
from app.security import sign, unsign

logger = logging.getLogger("uvicorn.error")

MAX_SUBSCRIPTIONS = 30
VERIFY_LINK_LIFETIME = timedelta(hours=48)
# A message that failed this often is given up (the relay keeps refusing it).
MAX_ATTEMPTS = 5
# Longer lists are cut; the e-mail links to the course pages anyway.
MAX_NOTES_PER_MAIL = 30
SEND_INTERVAL_SECONDS = 60


# --- Links in e-mails ---------------------------------------------------------


def _url(path: str) -> str:
    return f"{get_settings().public_base_url}{path}"


def _email_tag(email: str) -> str:
    # The link stops working when the address changes, without putting the address in it.
    return hashlib.sha256(email.encode()).hexdigest()[:16]


def verify_token(user: User, now: float | None = None) -> str:
    issued = int(time.time() if now is None else now)
    return sign("verify-email", f"{user.id}-{issued}-{_email_tag(user.email)}")


def user_for_verify_token(db: Session, token: str, now: float | None = None) -> User | None:
    value = unsign("verify-email", token[:200])
    if value is None:
        return None
    try:
        user_id, issued, tag = value.split("-")
        user_id_int, issued_int = int(user_id), int(issued)
    except ValueError:
        return None
    age = (time.time() if now is None else now) - issued_int
    if not 0 <= age <= VERIFY_LINK_LIFETIME.total_seconds():
        return None
    user = db.get(User, user_id_int)
    if user is None or user.is_closed or _email_tag(user.email) != tag:
        return None
    return user


def unsubscribe_token(user: User) -> str:
    # No expiry: the link in an old e-mail must still work.
    return sign("unsubscribe", str(user.id))


def user_for_unsubscribe_token(db: Session, token: str) -> User | None:
    value = unsign("unsubscribe", token[:200])
    if value is None or not value.isdigit():
        return None
    return db.get(User, int(value))


# --- Subscriptions ------------------------------------------------------------


@dataclass(frozen=True)
class CourseChoice:
    key: str
    label: str
    followed: bool


def subscriptions(db: Session, user: User) -> list[CourseSubscription]:
    return list(
        db.scalars(select(CourseSubscription).where(CourseSubscription.user_id == user.id))
    )


def course_choices(db: Session, user: User, labels: dict[str, str]) -> list[CourseChoice]:
    """Every course with notes, plus followed courses that have none yet, sorted by name."""
    followed = {s.course_key: s.course for s in subscriptions(db, user)}
    names = dict(labels)
    for key, label in followed.items():
        names.setdefault(key, label)
    return sorted(
        (CourseChoice(key, label, key in followed) for key, label in names.items()),
        key=lambda choice: fold(choice.label),
    )


class SubscriptionError(ValueError):
    """The message is shown to the user."""


def set_subscriptions(
    db: Session, user: User, keys: list[str], other: str, labels: dict[str, str]
) -> None:
    """Replace the followed courses. `keys` come from the checkboxes (known courses only),
    `other` is a course typed by the user. Caller commits."""
    current = {s.course_key: s for s in subscriptions(db, user)}
    wanted: dict[str, str] = {}
    for key in keys:
        if key in labels:
            wanted[key] = labels[key]
        elif key in current:  # followed before any note existed
            wanted[key] = current[key].course
    other = " ".join(other.split())
    if other:
        if len(other) > 100:
            raise SubscriptionError("Ders adı en fazla 100 karakter olabilir.")
        label = normalize_course(other)
        key = course_key(label)
        if not key:
            raise SubscriptionError("Geçerli bir ders adı veya kodu yazın.")
        wanted.setdefault(key, labels.get(key, label))
    if len(wanted) > MAX_SUBSCRIPTIONS:
        raise SubscriptionError(f"En fazla {MAX_SUBSCRIPTIONS} ders takip edebilirsiniz.")
    for key, subscription in current.items():
        if key not in wanted:
            db.delete(subscription)
    for key, label in wanted.items():
        if key not in current:
            db.add(CourseSubscription(user_id=user.id, course_key=key, course=label[:100]))
    # Notes not sent yet for courses no longer followed are dropped by the sender.


def unsubscribe_all(db: Session, user: User) -> None:
    """Stop all notification e-mails for `user`. Caller commits."""
    db.execute(delete(CourseSubscription).where(CourseSubscription.user_id == user.id))
    db.execute(
        delete(Notification).where(Notification.user_id == user.id, Notification.sent_at.is_(None))
    )


# --- Outbox -------------------------------------------------------------------


def _recipients(db: Session, document: Document) -> list[int]:
    already = select(Notification.user_id).where(Notification.document_id == document.id)
    query = (
        select(CourseSubscription.user_id)
        .join(User, User.id == CourseSubscription.user_id)
        .where(
            CourseSubscription.course_key == document.course_key,
            User.status == UserStatus.ACTIVE,
            User.closed_at.is_(None),
            User.email_verified_at.is_not(None),
            CourseSubscription.user_id.not_in(already),
        )
    )
    if document.uploaded_by is not None:  # the uploader knows about their own note
        query = query.where(CourseSubscription.user_id != document.uploaded_by)
    return list(db.scalars(query))


def enqueue(db: Session, document: Document) -> int:
    """Put a published note into the outbox of its course's followers. Caller commits.

    Safe to call again (after an edit of the course, a republish): every user hears about
    a note at most once.
    """
    if not get_settings().mail_enabled or not document.is_active:
        return 0
    user_ids = _recipients(db, document)
    for user_id in user_ids:
        db.add(Notification(user_id=user_id, document_id=document.id))
    return len(user_ids)


def note_published(db: Session, document: Document) -> None:
    """Call after a note became visible or changed course. Never fails the caller."""
    try:
        if enqueue(db, document):
            db.commit()
    except Exception:
        db.rollback()
        logger.exception("notifications: could not queue note %s", document.id)


def _digest(user: User, documents: list[Document], labels: dict[str, str]) -> tuple[str, str]:
    settings = get_settings()
    groups: dict[str, list[Document]] = {}
    for document in documents[:MAX_NOTES_PER_MAIL]:
        groups.setdefault(document.course_key, []).append(document)
    names = {key: labels.get(key, group[0].course) for key, group in groups.items()}

    if len(documents) == 1:
        subject = f"Yeni not: {names[documents[0].course_key]} · {documents[0].title}"
    else:
        subject = f"{len(documents)} yeni not: " + ", ".join(sorted(names.values(), key=fold))
    if len(subject) > 150:
        subject = subject[:149] + "…"

    first_name = user.full_name.split()[0] if user.full_name.split() else ""
    lines = [f"Merhaba {first_name},".replace(" ,", ","), ""]
    lines.append("Takip ettiğiniz derslerde yeni not paylaşıldı:")
    for key in sorted(groups, key=lambda k: fold(names[k])):
        lines += ["", names[key]]
        lines += [f"  - {document.title}" for document in groups[key]]
        lines.append(f"  {_url('/?course=' + key)}")
    if len(documents) > MAX_NOTES_PER_MAIL:
        lines += ["", f"... ve {len(documents) - MAX_NOTES_PER_MAIL} not daha."]
    lines += [
        "",
        "Notları görmek için siteye giriş yapmanız gerekir.",
        "",
        "--",
        f"Bu e-postayı {settings.app_name} sitesinde takip ettiğiniz dersler için aldınız.",
        f"Takip ettiğiniz dersleri değiştirin: {_url('/account/courses')}",
        f"Tüm bildirimlerden çıkın: {_url('/unsubscribe/' + unsubscribe_token(user))}",
    ]
    return subject, "\n".join(lines) + "\n"


def _can_receive(user: User | None) -> bool:
    return bool(
        user is not None
        and user.status == UserStatus.ACTIVE
        and not user.is_closed
        and user.email_verified
    )


def send_due(db: Session, now: datetime | None = None) -> int:
    """Send every user whose oldest waiting note is older than the delay one e-mail.

    Returns the number of e-mails sent. Rows that should no longer be sent (note taken
    down, course unfollowed, account blocked) are deleted, so a later republish can queue
    them again.
    """
    from app.library import course_labels  # app.library imports this module

    settings = get_settings()
    if not settings.mail_enabled:
        return 0
    now = now or utcnow()
    oldest_due = now - timedelta(minutes=settings.notify_delay_minutes)
    waiting = (Notification.sent_at.is_(None), Notification.attempts < MAX_ATTEMPTS)
    due_users = db.scalars(
        select(Notification.user_id)
        .where(*waiting)
        .group_by(Notification.user_id)
        .having(func.min(Notification.created_at) <= oldest_due)
    ).all()
    if not due_users:
        return 0
    labels = course_labels(db)
    sent = 0
    for user_id in due_users:
        rows = list(
            db.scalars(
                select(Notification)
                .where(Notification.user_id == user_id, *waiting)
                .order_by(Notification.created_at, Notification.id)
            )
        )
        user = db.get(User, user_id)
        followed = {s.course_key for s in subscriptions(db, user)} if user else set()
        keep = [
            row
            for row in rows
            if _can_receive(user) and row.document.is_active and row.document.course_key in followed
        ]
        for row in rows:
            if row not in keep:
                db.delete(row)
        if keep and not mailer.bulk_allowed():
            db.commit()
            logger.warning(
                "notifications: daily e-mail limit reached, the rest go out tomorrow"
            )
            break
        if keep:
            subject, body = _digest(user, [row.document for row in keep], labels)
            unsubscribe = _url("/unsubscribe/" + unsubscribe_token(user))
            try:
                mailer.send(
                    user.email,
                    subject,
                    body,
                    headers={
                        # One-click unsubscribe in mail programs (RFC 2369, RFC 8058).
                        "List-Unsubscribe": f"<{unsubscribe}>",
                        "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
                    },
                    bulk=True,
                )
            except mailer.MailQuotaExceeded:
                db.commit()
                logger.warning(
                    "notifications: daily e-mail limit reached, the rest go out tomorrow"
                )
                break
            except mailer.MailError as exc:
                for row in keep:
                    row.attempts += 1
                logger.warning("notifications: e-mail to user %s failed: %s", user_id, exc)
            else:
                for row in keep:
                    row.sent_at = now
                sent += 1
        db.commit()
    return sent


def send_verification(user: User) -> None:
    """E-mail a confirmation link to the user's current address. Raises mailer.MailError."""
    settings = get_settings()
    link = _url("/verify-email/" + verify_token(user))
    hours = int(VERIFY_LINK_LIFETIME.total_seconds() // 3600)
    body = "\n".join(
        [
            f"{settings.app_name} hesabınız için bu adresi doğrulamak üzere bağlantıyı açın:",
            "",
            link,
            "",
            f"Bağlantı {hours} saat geçerlidir. Bu isteği siz yapmadıysanız e-postayı yok sayın.",
        ]
    )
    mailer.send(user.email, "E-posta adresinizi doğrulayın", body + "\n")


# --- Background loop ----------------------------------------------------------


def _send_once() -> None:
    if not get_settings().mail_enabled:
        return
    with SessionLocal() as db:
        sent = send_due(db)
    if sent:
        logger.info("notifications: sent %s e-mail(s)", sent)


async def send_periodically() -> None:
    """Runs every minute for as long as the server runs."""
    while True:
        try:
            await asyncio.to_thread(_send_once)
        except Exception:  # a failed run must not end the loop; the next one retries
            logger.exception("notifications: sending failed")
        await asyncio.sleep(SEND_INTERVAL_SECONDS)
