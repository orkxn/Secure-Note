"""Deletes records whose retention period is over (stated in the privacy notice, /kvkk).

Only download records and expired sessions are deleted. User accounts and documents stay.
After a download record is gone, its code can no longer be traced to anyone.
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models import Download, UserSession, utcnow

logger = logging.getLogger("uvicorn.error")  # shows up in the server log

PURGE_INTERVAL_SECONDS = 60 * 60


@dataclass(frozen=True)
class PurgeResult:
    downloads: int
    sessions: int


def purge_expired(db: Session) -> PurgeResult:
    now = utcnow()
    cutoff = now - timedelta(days=get_settings().retention_days)
    downloads = db.execute(delete(Download).where(Download.created_at < cutoff)).rowcount
    sessions = db.execute(delete(UserSession).where(UserSession.expires_at <= now)).rowcount
    db.commit()
    return PurgeResult(downloads, sessions)


def _purge_once() -> None:
    with SessionLocal() as db:
        result = purge_expired(db)
    if result.downloads or result.sessions:
        logger.info(
            "retention: deleted %s download records and %s expired sessions",
            result.downloads,
            result.sessions,
        )


async def purge_periodically() -> None:
    """Runs at startup and then every hour, for as long as the server runs."""
    while True:
        try:
            await asyncio.to_thread(_purge_once)
        except Exception:  # a failed run must not end the loop; the next one retries
            logger.exception("retention: purge failed")
        await asyncio.sleep(PURGE_INTERVAL_SECONDS)
