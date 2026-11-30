"""Download records: unique codes, the hourly limit and the bulk-download flag."""

import threading
from collections import defaultdict, deque
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.codes import generate_code
from app.models import Download, utcnow

DOWNLOAD_LIMIT_PER_HOUR = 30
FLAG_PERIOD = timedelta(days=7)
_LIMIT_WINDOW = timedelta(hours=1)
_CODE_ATTEMPTS = 5

# Makes "count, then insert" atomic within the single server process.
_RECORD_LOCK = threading.Lock()


class DownloadLimitExceeded(Exception):
    pass


def record_download(
    db: Session, user_id: int, document_id: int, ip_address: str | None, user_agent: str | None
) -> Download:
    """Create the record for one download, with a fresh unique code.

    The limit is counted from the database, so it survives restarts.
    """
    with _RECORD_LOCK:
        now = utcnow()
        recent = db.scalar(
            select(func.count())
            .select_from(Download)
            .where(Download.user_id == user_id, Download.created_at > now - _LIMIT_WINDOW)
        )
        if recent >= DOWNLOAD_LIMIT_PER_HOUR:
            raise DownloadLimitExceeded()

        for attempt in range(1, _CODE_ATTEMPTS + 1):
            download = Download(
                code=generate_code(),
                user_id=user_id,
                document_id=document_id,
                created_at=now,
                ip_address=ip_address,
                user_agent=(user_agent or "")[:512] or None,
            )
            db.add(download)
            try:
                db.commit()
                return download
            except IntegrityError:  # the unique constraint caught a code collision
                db.rollback()
                if attempt == _CODE_ATTEMPTS:
                    raise
    raise AssertionError("unreachable")


def bulk_download_user_ids(db: Session) -> set[int]:
    """Users who reached the hourly limit at some point during the last FLAG_PERIOD."""
    since = utcnow() - FLAG_PERIOD
    # Only users with at least the limit in the whole period can have reached it in an hour;
    # usually few, so only their records are read.
    candidates = (
        select(Download.user_id)
        .where(Download.created_at > since)
        .group_by(Download.user_id)
        .having(func.count() >= DOWNLOAD_LIMIT_PER_HOUR)
    )
    rows = db.execute(
        select(Download.user_id, Download.created_at)
        .where(Download.created_at > since, Download.user_id.in_(candidates))
        .order_by(Download.user_id, Download.created_at)
    )
    windows: defaultdict[int, deque] = defaultdict(deque)
    flagged: set[int] = set()
    for user_id, created_at in rows:
        window = windows[user_id]
        window.append(created_at)
        while created_at - window[0] >= _LIMIT_WINDOW:
            window.popleft()
        if len(window) >= DOWNLOAD_LIMIT_PER_HOUR:
            flagged.add(user_id)
    return flagged
