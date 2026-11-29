"""Document list and watermarked download, for active users."""

import logging
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.db import get_db
from app.downloads import DOWNLOAD_LIMIT_PER_HOUR, DownloadLimitExceeded, record_download
from app.library import stored_path
from app.models import Document, User
from app.security import client_ip, reject_other_sites, require_active_user
from app.templating import templates
from app.watermark import watermark_pdf

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_active_user)])


def _fold(text: str) -> str:
    """Case-insensitive search key that treats I, İ, ı and i alike (SQLite cannot)."""
    return text.replace("İ", "i").casefold().replace("ı", "i")


@router.get("/", response_class=HTMLResponse)
def index(request: Request, q: str = "", db: Session = Depends(get_db)):
    q = q.strip()[:100]
    documents = db.scalars(
        select(Document).where(Document.is_active).options(joinedload(Document.uploader))
    ).all()
    if q:
        needle = _fold(q)
        documents = [
            d
            for d in documents
            if needle in _fold(f"{d.title}\n{d.course}\n{d.description or ''}")
        ]
    courses: dict[str, list[Document]] = {}
    for document in sorted(documents, key=lambda d: (_fold(d.course), _fold(d.title))):
        courses.setdefault(document.course, []).append(document)
    return templates.TemplateResponse(request, "index.html", {"courses": courses, "q": q})


def _content_disposition(title: str) -> str:
    name = "".join(c for c in title if c.isprintable() and c not in '\\/:*?"<>|').strip(" .")
    filename = f"{name[:120] or 'dokuman'}.pdf"
    ascii_name = filename.encode("ascii", "replace").decode().replace("?", "_")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}"


@router.get("/documents/{document_id}/download", dependencies=[Depends(reject_other_sites)])
def download(
    request: Request,
    document_id: int,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    document = db.get(Document, document_id)
    if document is None or not document.is_active:
        raise HTTPException(status_code=404)
    title = document.title
    # Read the master first: a missing file must not leave a download record behind.
    try:
        master = stored_path(document.master_pdf_path).read_bytes()
    except OSError:
        logger.exception("master PDF of document %s is unreadable", document_id)
        raise HTTPException(status_code=500, detail="Dosya şu anda indirilemiyor.") from None

    try:
        record = record_download(
            db, user.id, document_id, client_ip(request), request.headers.get("user-agent")
        )
    except DownloadLimitExceeded:
        raise HTTPException(
            status_code=429,
            detail=f"Saatlik indirme sınırına ({DOWNLOAD_LIMIT_PER_HOUR}) ulaştınız. "
            "Daha sonra tekrar deneyin.",
        ) from None

    try:
        content = watermark_pdf(master, user, record.code, record.created_at)
    except Exception:
        # Nothing left the server, so the record would only mislead.
        logger.exception("watermarking document %s failed", document_id)
        db.delete(record)
        db.commit()
        raise HTTPException(status_code=500, detail="Dosya şu anda indirilemiyor.") from None

    # Built in memory and sent directly; the personalised file is never saved.
    return Response(
        content,
        media_type="application/pdf",
        headers={"Content-Disposition": _content_disposition(title)},
    )
