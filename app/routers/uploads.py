"""Uploading notes and the list of one's own notes, for active users."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.converter import ALLOWED_EXTENSIONS
from app.db import get_db
from app.library import (
    USER_EXTENSIONS,
    USER_UPLOADS_PER_DAY,
    UploadError,
    add_document,
    course_labels,
    set_text_fields,
)
from app.models import Document, User
from app.notifications import note_published
from app.security import require_active_user, upload_limiter
from app.templating import templates

router = APIRouter(dependencies=[Depends(require_active_user)])


def _check_texts(title: str, course: str, description: str) -> str | None:
    if not 1 <= len(title) <= 255 or not title.isprintable():
        return "Başlık gerekli (en fazla 255 karakter)."
    if not 1 <= len(course) <= 100 or not course.isprintable():
        return "Ders adı veya kodu gerekli (en fazla 100 karakter)."
    if len(description) > 2000:
        return "Açıklama en fazla 2000 karakter olabilir."
    return None


def _upload_page(
    request: Request,
    user: User,
    db: Session,
    status_code: int = 200,
    *,
    error: str = "",
    values=None,
):
    return templates.TemplateResponse(
        request,
        "upload.html",
        {
            "error": error,
            "values": values or {},
            "extensions": ALLOWED_EXTENSIONS if user.is_admin else USER_EXTENSIONS,
            "daily_limit": None if user.is_admin else USER_UPLOADS_PER_DAY,
            # Suggested in the course field, so the same course is spelled the same way.
            "courses": list(course_labels(db).values()),
        },
        status_code=status_code,
    )


@router.get("/upload", response_class=HTMLResponse)
def upload_form(
    request: Request, user: User = Depends(require_active_user), db: Session = Depends(get_db)
):
    return _upload_page(request, user, db)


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
        return _upload_page(request, user, db, status_code, error=message, values=values)

    if problem := _check_texts(title, course, description):
        return fail(problem)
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


# --- Editing and withdrawing a note -----------------------------------------


def _own_or_admin(db: Session, document_id: int, user: User) -> Document:
    document = db.get(Document, document_id)
    if document is None or not (user.is_admin or document.uploaded_by == user.id):
        raise HTTPException(status_code=404)
    return document


def _edit_page(request: Request, db: Session, document: Document, values: dict, status_code=200,
               error=""):
    return templates.TemplateResponse(
        request,
        "edit_note.html",
        {
            "document": document,
            "values": values,
            "error": error,
            "courses": list(course_labels(db).values()),
        },
        status_code=status_code,
    )


@router.get("/documents/{document_id}/edit", response_class=HTMLResponse)
def edit_form(
    request: Request,
    document_id: int,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    document = _own_or_admin(db, document_id, user)
    values = {
        "title": document.title,
        "course": document.course,
        "description": document.description or "",
        "show_name": document.show_uploader,
    }
    return _edit_page(request, db, document, values)


@router.post("/documents/{document_id}/edit", response_class=HTMLResponse)
def edit(
    request: Request,
    document_id: int,
    title: str = Form(""),
    course: str = Form(""),
    description: str = Form(""),
    show_name: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    """The texts only: the file cannot be replaced (downloads refer to it)."""
    document = _own_or_admin(db, document_id, user)
    title = " ".join(title.split())
    course = " ".join(course.split())
    description = description.strip()
    values = {"title": title, "course": course, "description": description,
              "show_name": bool(show_name)}
    if problem := _check_texts(title, course, description):
        return _edit_page(request, db, document, values, 400, problem)
    set_text_fields(document, title=title, course=course, description=description or None)
    # Only the uploader decides whether their name is shown.
    if document.uploaded_by == user.id:
        document.show_uploader = bool(show_name)
    audit.record(db, request, "document.edit", target_document=document, detail=title)
    db.commit()
    note_published(db, document)  # followers of a new course hear about it
    edited_for_someone = user.is_admin and document.uploaded_by != user.id
    target = "/admin/documents" if edited_for_someone else "/my-notes"
    return RedirectResponse(target, status_code=303)


def _own(db: Session, document_id: int, user: User) -> Document:
    document = db.get(Document, document_id)
    if document is None or document.uploaded_by != user.id:
        raise HTTPException(status_code=404)
    return document


@router.post("/documents/{document_id}/withdraw")
def withdraw(
    request: Request,
    document_id: int,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    """The uploader takes their own note down. Earlier downloads stay traceable."""
    document = _own(db, document_id, user)
    if document.is_active:
        document.is_active = False
        document.withdrawn = True
        audit.record(db, request, "document.withdraw", target_document=document,
                     detail=document.title)
        db.commit()
    return RedirectResponse("/my-notes", status_code=303)


@router.post("/documents/{document_id}/republish")
def republish(
    request: Request,
    document_id: int,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    """Only a note the uploader withdrew themselves; one an admin removed stays removed."""
    document = _own(db, document_id, user)
    if not document.withdrawn:
        raise HTTPException(
            status_code=403, detail="Bu not yönetici tarafından kaldırıldı; yöneticiye başvurun."
        )
    document.is_active = True
    document.withdrawn = False
    audit.record(db, request, "document.republish", target_document=document,
                 detail=document.title)
    db.commit()
    note_published(db, document)
    return RedirectResponse("/my-notes", status_code=303)
