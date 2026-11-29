"""Uploading notes and the list of one's own notes, for active users."""

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.converter import ALLOWED_EXTENSIONS
from app.db import get_db
from app.library import USER_EXTENSIONS, USER_UPLOADS_PER_DAY, UploadError, add_document
from app.models import Document, User
from app.security import require_active_user, upload_limiter
from app.templating import templates

router = APIRouter(dependencies=[Depends(require_active_user)])


def _upload_page(
    request: Request, user: User, status_code: int = 200, *, error: str = "", values=None
):
    return templates.TemplateResponse(
        request,
        "upload.html",
        {
            "error": error,
            "values": values or {},
            "extensions": ALLOWED_EXTENSIONS if user.is_admin else USER_EXTENSIONS,
            "daily_limit": None if user.is_admin else USER_UPLOADS_PER_DAY,
        },
        status_code=status_code,
    )


@router.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request, user: User = Depends(require_active_user)):
    return _upload_page(request, user)


@router.post("/upload", response_class=HTMLResponse)
def upload(
    request: Request,
    title: str = Form(""),
    course: str = Form(""),
    description: str = Form(""),
    show_name: str = Form(""),
    file: UploadFile | None = File(None),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    title = " ".join(title.split())
    course = " ".join(course.split())
    description = description.strip()
    values = {
        "title": title,
        "course": course,
        "description": description,
        "show_name": bool(show_name),
    }

    def fail(message: str, status_code: int = 400):
        return _upload_page(request, user, status_code, error=message, values=values)

    if not 1 <= len(title) <= 255 or not title.isprintable():
        return fail("Başlık gerekli (en fazla 255 karakter).")
    if not 1 <= len(course) <= 100 or not course.isprintable():
        return fail("Ders adı veya kodu gerekli (en fazla 100 karakter).")
    if len(description) > 2000:
        return fail("Açıklama en fazla 2000 karakter olabilir.")
    if file is None or not file.filename:
        return fail("Bir dosya seçin.")
    # Failed attempts cost conversion time too, so attempts are limited, not just results.
    if not user.is_admin and not upload_limiter.hit(user.id):
        return fail("Çok fazla yükleme denemesi. Bir saat sonra tekrar deneyin.", 429)
    try:
        add_document(
            db,
            # One byte more than allowed is enough to detect an oversized file.
            data=file.file.read(get_settings().max_upload_bytes + 1),
            filename=file.filename,
            title=title,
            course=course,
            description=description or None,
            uploader=user,
            show_uploader=bool(show_name),
        )
    except UploadError as exc:
        return fail(str(exc))
    return RedirectResponse("/my-notes?saved=1", status_code=303)


@router.get("/my-notes", response_class=HTMLResponse)
def my_notes(
    request: Request,
    saved: str = "",
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    documents = db.scalars(
        select(Document)
        .where(Document.uploaded_by == user.id)
        .order_by(Document.created_at.desc(), Document.id.desc())
    ).all()
    return templates.TemplateResponse(
        request, "my_notes.html", {"documents": documents, "saved": saved == "1"}
    )
