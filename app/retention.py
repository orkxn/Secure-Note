"""Deletes records whose retention period is over (stated in the privacy notice, /kvkk).

Deleted: download records, expired sessions and reset links, old notification records,
old audit entries, closed accounts that no download record refers to any more, and
registrations whose e-mail address was never confirmed (after 7 days). Open
accounts and documents stay. After a download record is gone, its code can no longer be
traced to anyone.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.accounts import purge_closed_accounts, purge_unverified_registrations
from app.config import get_settings
from app.db import SessionLocal
from app.models import AuditEvent, Download, Notification, PasswordReset, UserSession, utcnow

logger = logging.getLogger("uvicorn.error")  # shows up in the server log

PURGE_INTERVAL_SECONDS = 60 * 60


@dataclass(frozen=True)
class PurgeResult:
    downloads: int
    sessions: int
    audit_events: int = 0
    closed_accounts: int = 0


def purge_expired(db: Session) -> PurgeResult:
    settings = get_settings()
    now = utcnow()
    cutoff = now - timedelta(days=settings.retention_days)
    downloads = db.execute(delete(Download).where(Download.created_at < cutoff)).rowcount
    sessions = db.execute(delete(UserSession).where(UserSession.expires_at <= now)).rowcount
    db.execute(delete(PasswordReset).where(PasswordReset.expires_at <= now))
    # Which notes someone was told about, and outbox rows that were never sent.
    db.execute(delete(Notification).where(Notification.created_at < cutoff))
    audit_cutoff = now - timedelta(days=settings.audit_retention_days)
    audit_events = db.execute(
        delete(AuditEvent).where(AuditEvent.created_at < audit_cutoff)
    ).rowcount
    # After the download records: those were what kept closed accounts.
    closed_accounts = purge_closed_accounts(db)
    closed_accounts += purge_unverified_registrations(db)
    db.commit()
    return PurgeResult(downloads, sessions, audit_events, closed_accounts)


def _purge_once() -> None:
    with SessionLocal() as db:
        result = purge_expired(db)
    if any((result.downloads, result.sessions, result.audit_events, result.closed_accounts)):
        logger.info(
            "retention: deleted %s download records, %s expired sessions, %s audit entries "
            "and %s closed accounts",
            result.downloads,
            result.sessions,
            result.audit_events,
            result.closed_accounts,
        )


async def purge_periodically() -> None:
    """Runs at startup and then every hour, for as long as the server runs."""
    while True:
        try:
            await asyncio.to_thread(_purge_once)
        except Exception:  # a failed run must not end the loop; the next one retries
            logger.exception("retention: purge failed")
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
