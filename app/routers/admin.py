"""Admin pages. Every route here requires an active admin."""

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, joinedload

from app.codes import normalize_code
from app.config import get_settings
from app.db import get_db
from app.downloads import DOWNLOAD_LIMIT_PER_HOUR, bulk_download_user_ids
from app.investigate import analyze_pdf
from app.library import UploadError, add_document, display_filename
from app.models import Document, Download, User, UserStatus
from app.security import end_all_sessions, require_admin
from app.templating import templates
from app.watermark import WatermarkError

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

LOG_PAGE_SIZE = 100
MAX_RESULTS = 20


@router.get("/users", response_class=HTMLResponse)
def list_users(request: Request, status: str = "", db: Session = Depends(get_db)):
    selected = UserStatus(status) if status in {s.value for s in UserStatus} else None
    # Accounts waiting for approval come first.
    query = select(User).order_by(
        case((User.status == UserStatus.PENDING, 0), else_=1), User.created_at.desc()
    )
    if selected:
        query = query.where(User.status == selected)
    pending_count = db.scalar(
        select(func.count()).select_from(User).where(User.status == UserStatus.PENDING)
    )
    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "users": db.scalars(query).all(),
            "selected": selected,
            "pending_count": pending_count,
            "flagged": bulk_download_user_ids(db),
        },
    )


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    return user


@router.post("/users/{user_id}/approve")
def approve_user(user_id: int, db: Session = Depends(get_db)):
    """Approve a pending account or unblock a blocked one."""
    _get_user(db, user_id).status = UserStatus.ACTIVE
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/block")
def block_user(user_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = _get_user(db, user_id)
    # Since nobody can block themselves, at least one active admin always remains.
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Kendi hesabınızı engelleyemezsiniz.")
    user.status = UserStatus.BLOCKED
    end_all_sessions(db, user.id)
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


# --- Documents ---------------------------------------------------------------


def _documents_page(
    request: Request, db: Session, status_code: int = 200, *, error: str = "", values=None
):
    counts = dict(
        db.execute(select(Download.document_id, func.count()).group_by(Download.document_id)).all()
    )
    documents = db.scalars(select(Document).order_by(Document.created_at.desc())).all()
    return templates.TemplateResponse(
        request,
        "admin/documents.html",
        {"documents": documents, "counts": counts, "error": error, "values": values or {}},
        status_code=status_code,
    )


@router.get("/documents", response_class=HTMLResponse)
def list_documents(request: Request, db: Session = Depends(get_db)):
    return _documents_page(request, db)


@router.post("/documents", response_class=HTMLResponse)
def upload_document(
    request: Request,
    title: str = Form(""),
    course: str = Form(""),
    description: str = Form(""),
    file: UploadFile | None = File(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    title = " ".join(title.split())
    course = " ".join(course.split())
    description = description.strip()
    values = {"title": title, "course": course, "description": description}

    def fail(message: str):
        return _documents_page(request, db, 400, error=message, values=values)

    if not 1 <= len(title) <= 255:
        return fail("Başlık gerekli (en fazla 255 karakter).")
    if not 1 <= len(course) <= 100:
        return fail("Ders adı veya kodu gerekli (en fazla 100 karakter).")
    if len(description) > 2000:
        return fail("Açıklama en fazla 2000 karakter olabilir.")
    if file is None or not file.filename:
        return fail("Bir dosya seçin.")
    try:
        add_document(
            db,
            # One byte more than allowed is enough to detect an oversized file.
            data=file.file.read(get_settings().max_upload_bytes + 1),
            filename=file.filename,
            title=title,
            course=course,
            description=description or None,
            uploader=admin,
        )
    except UploadError as exc:
        return fail(str(exc))
    return RedirectResponse("/admin/documents", status_code=303)


def _set_document_active(db: Session, document_id: int, active: bool):
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404)
    document.is_active = active
    db.commit()
    return RedirectResponse("/admin/documents", status_code=303)


@router.post("/documents/{document_id}/deactivate")
def deactivate_document(document_id: int, db: Session = Depends(get_db)):
    return _set_document_active(db, document_id, False)


@router.post("/documents/{document_id}/activate")
def activate_document(document_id: int, db: Session = Depends(get_db)):
    return _set_document_active(db, document_id, True)


# --- Download log ------------------------------------------------------------


def _optional_id(value: str) -> int | None:
    # An unselected filter arrives as an empty string.
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else None


@router.get("/downloads", response_class=HTMLResponse)
def list_downloads(
    request: Request,
    user_id: str = "",
    document_id: str = "",
    page: str = "",
    db: Session = Depends(get_db),
):
    selected_user = _optional_id(user_id)
    selected_document = _optional_id(document_id)
    conditions = []
    if selected_user is not None:
        conditions.append(Download.user_id == selected_user)
    if selected_document is not None:
        conditions.append(Download.document_id == selected_document)

    total = db.scalar(select(func.count()).select_from(Download).where(*conditions))
    page_count = max(1, -(-total // LOG_PAGE_SIZE))
    current = min(max(1, _optional_id(page) or 1), page_count)
    downloads = db.scalars(
        select(Download)
        .where(*conditions)
        .options(joinedload(Download.user), joinedload(Download.document))
        .order_by(Download.created_at.desc(), Download.id.desc())
        .limit(LOG_PAGE_SIZE)
        .offset((current - 1) * LOG_PAGE_SIZE)
    ).all()
    flagged_ids = bulk_download_user_ids(db)
    return templates.TemplateResponse(
        request,
        "admin/downloads.html",
        {
            "downloads": downloads,
            "total": total,
            "page": current,
            "page_count": page_count,
            "users": db.scalars(select(User).order_by(User.full_name)).all(),
            "documents": db.scalars(select(Document).order_by(Document.title)).all(),
            "selected_user": selected_user,
            "selected_document": selected_document,
            "flagged": flagged_ids,
            "flagged_users": db.scalars(select(User).where(User.id.in_(flagged_ids))).all(),
            "limit": DOWNLOAD_LIMIT_PER_HOUR,
        },
    )


# --- Leak investigation ------------------------------------------------------


def _investigation_page(request: Request, status_code: int = 200, **context):
    defaults = {"error": "", "code": "", "report": None, "filename": "", "results": []}
    return templates.TemplateResponse(
        request, "admin/investigate.html", defaults | context, status_code=status_code
    )


def _match_codes(db: Session, codes: list[str]) -> dict[str, Download]:
    records = db.scalars(
        select(Download)
        .where(Download.code.in_(codes))
        .options(joinedload(Download.user), joinedload(Download.document))
    )
    return {record.code: record for record in records}


@router.get("/investigate", response_class=HTMLResponse)
def investigate_form(request: Request):
    return _investigation_page(request)


@router.post("/investigate", response_class=HTMLResponse)
def investigate(
    request: Request,
    code: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(get_db),
):
    """Look up a typed code, or search an uploaded PDF for codes."""
    if file is not None and file.filename:
        limit = get_settings().max_upload_bytes
        data = file.file.read(limit + 1)
        if len(data) > limit:
            return _investigation_page(
                request, 400, error=f"Dosya en fazla {get_settings().max_upload_mb} MB olabilir."
            )
        try:
            report = analyze_pdf(data)
        except WatermarkError:
            return _investigation_page(
                request, 400, error="Dosya okunamadı. Geçerli, parolasız bir PDF yükleyin."
            )
        found = report.codes[:MAX_RESULTS]
        records = _match_codes(db, [f.code for f in found])
        results = [{"code": f.code, "found": f, "record": records.get(f.code)} for f in found]
        # Codes that exist in the database come first.
        results.sort(key=lambda r: r["record"] is None)
        return _investigation_page(
            request, report=report, filename=display_filename(file.filename), results=results
        )

    code = code.strip()[:40]
    normalized = normalize_code(code)
    if normalized is None:
        return _investigation_page(
            request,
            400,
            code=code,
            error="Geçerli bir kod (DL-XXXXX-XXXXX) girin veya bir PDF seçin.",
        )
    record = _match_codes(db, [normalized]).get(normalized)
    return _investigation_page(
        request, code=normalized, results=[{"code": normalized, "found": None, "record": record}]
    )
