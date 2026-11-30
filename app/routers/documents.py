"""Document list and watermarked download, for active users."""

import logging
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.courses import fold
from app.db import get_db
from app.downloads import DOWNLOAD_LIMIT_PER_HOUR, DownloadLimitExceeded, record_download
from app.library import course_labels, stored_path
from app.models import Document, User
from app.pdfjobs import download_pool
from app.security import client_ip, reject_other_sites, require_active_user
from app.templating import templates
from app.watermark import Person, watermark_pdf

logger = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(require_active_user)])


PAGE_SIZE = 60


@router.get("/", response_class=HTMLResponse)
def index(
    request: Request, q: str = "", course: str = "", page: str = "", db: Session = Depends(get_db)
):
    q = q.strip()[:100]
    course = course.strip()[:100]
    conditions = [Document.is_active]
    if q:
        # search_text is stored folded (see app/courses.py), so this is case-insensitive
        # in the Turkish sense although SQLite itself is not.
        conditions.append(Document.search_text.contains(fold(q), autoescape=True))
    if course:
        conditions.append(Document.course_key == course)

    total = db.scalar(select(func.count()).select_from(Document).where(*conditions))
    page_count = max(1, -(-total // PAGE_SIZE))
    current = min(max(1, int(page) if page.isascii() and page.isdigit() and len(page) < 6 else 1),
                  page_count)
    documents = db.scalars(
        select(Document)
        .where(*conditions)
        .options(joinedload(Document.uploader))
        .order_by(Document.course_key, Document.created_at.desc(), Document.id.desc())
        .limit(PAGE_SIZE)
        .offset((current - 1) * PAGE_SIZE)
    ).all()

    labels = course_labels(db)
    groups: dict[str, list[Document]] = {}
    for document in sorted(
        documents, key=lambda d: (fold(labels.get(d.course_key, d.course)), fold(d.title))
    ):
        groups.setdefault(labels.get(document.course_key, document.course), []).append(document)

    def page_url(number: int) -> str:
        params = {k: v for k, v in (("q", q), ("course", course)) if v}
        return "/?" + urlencode(params | {"page": number})

    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "courses": groups,
            "q": q,
            "course": course,
            "course_options": labels,
            "total": total,
            "page": current,
            "page_count": page_count,
            "page_url": page_url,
        },
    )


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
        content = download_pool.run(
            watermark_pdf, master, Person.of(user), record.code, record.created_at, timeout=120
        )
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
