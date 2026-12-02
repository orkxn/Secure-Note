"""Admin pages. Every route here requires an active admin."""

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app import audit
from app.accounts import (
    RESET_LINK_LIFETIME,
    close_account,
    create_reset_token,
    needs_email_verification,
    remove_second_factors,
)
from app.codes import code_distance, normalize_code
from app.config import get_settings
from app.courses import fold
from app.db import get_db
from app.downloads import DOWNLOAD_LIMIT_PER_HOUR, bulk_download_user_ids
from app.investigate import INVESTIGATE_EXTENSIONS, analyze_pdf, match_users
from app.library import display_filename
from app.models import AuditEvent, Document, Download, User, UserStatus
from app.notifications import note_published
from app.pdfjobs import PdfWorkerError, heavy_pool
from app.security import end_all_sessions, normalize_email, require_admin
from app.templating import templates
from app.watermark import WatermarkError

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])

LOG_PAGE_SIZE = 100
USER_PAGE_SIZE = 100
MAX_RESULTS = 20


def _page_number(value: str, page_count: int) -> int:
    number = int(value) if value.isascii() and value.isdigit() and len(value) < 7 else 1
    return min(max(1, number), page_count)


def _like(value: str) -> str:
    """LIKE pattern for a substring, with the wildcard characters escaped."""
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/users", response_class=HTMLResponse)
def list_users(
    request: Request, status: str = "", q: str = "", page: str = "", db: Session = Depends(get_db)
):
    selected = UserStatus(status) if status in {s.value for s in UserStatus} else None
    q = q.strip()[:100]
    conditions = []
    if selected:
        conditions.append(User.status == selected)
    if q:
        # E-mail and student number are stored lower/upper case; the name is matched as typed
        # (SQLite's LIKE ignores case for ASCII letters only).
        pattern = _like(q)
        conditions.append(
            or_(
                User.full_name.like(pattern, escape="\\"),
                User.email.like(_like(normalize_email(q)), escape="\\"),
                User.student_no.like(_like(q.upper()), escape="\\"),
            )
        )
    total = db.scalar(select(func.count()).select_from(User).where(*conditions))
    page_count = max(1, -(-total // USER_PAGE_SIZE))
    current = _page_number(page, page_count)
    # Accounts waiting for approval come first.
    users = db.scalars(
        select(User)
        .where(*conditions)
        .order_by(case((User.status == UserStatus.PENDING, 0), else_=1), User.created_at.desc())
        .limit(USER_PAGE_SIZE)
        .offset((current - 1) * USER_PAGE_SIZE)
    ).all()
    pending_count = db.scalar(
        select(func.count()).select_from(User).where(User.status == UserStatus.PENDING)
    )

    def page_url(number: int) -> str:
        params = {k: v for k, v in (("status", status if selected else ""), ("q", q)) if v}
        return "/admin/users?" + urlencode(params | {"page": number})

    return templates.TemplateResponse(
        request,
        "admin/users.html",
        {
            "users": users,
            "selected": selected,
            "q": q,
            "total": total,
            "page": current,
            "page_count": page_count,
            "page_url": page_url,
            "pending_count": pending_count,
            "flagged": bulk_download_user_ids(db),
            "needs_verification": needs_email_verification,
        },
    )


def _get_user(db: Session, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    return user


def _back_to_users() -> RedirectResponse:
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/users/{user_id}/approve")
def approve_user(request: Request, user_id: int, db: Session = Depends(get_db)):
    """Approve a pending account or unblock a blocked one."""
    user = _get_user(db, user_id)
    if user.is_closed:
        raise HTTPException(status_code=400, detail="Kapatılmış bir hesap yeniden açılamaz.")
    if needs_email_verification(user):
        raise HTTPException(
            status_code=400,
            detail="E-posta adresi doğrulanmadan hesap onaylanamaz. Kullanıcı, kayıttan sonra "
            "gönderilen bağlantıyı açmalı (giriş yapmayı denerse bağlantı yeniden gönderilir).",
        )
    user.status = UserStatus.ACTIVE
    audit.record(db, request, "user.approve", target_user=user)
    db.commit()
    return _back_to_users()


@router.post("/users/{user_id}/block")
def block_user(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    user = _get_user(db, user_id)
    # Since nobody can block themselves, at least one active admin always remains.
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Kendi hesabınızı engelleyemezsiniz.")
    user.status = UserStatus.BLOCKED
    end_all_sessions(db, user.id)
    audit.record(db, request, "user.block", target_user=user)
    db.commit()
    return _back_to_users()


@router.post("/users/{user_id}/close")
def close_user(
    request: Request,
    user_id: int,
    confirm: str = Form(""),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Close an account, e.g. after a deletion request under KVKK article 11."""
    user = _get_user(db, user_id)
    if confirm != "1":
        raise HTTPException(status_code=400, detail="Kapatmak için onay kutusunu işaretleyin.")
    if user.id == admin.id:
        raise HTTPException(status_code=400, detail="Kendi hesabınızı kapatamazsınız.")
    if not user.is_closed:
        audit.record(db, request, "user.close", target_user=user, detail=user.email)
        close_account(db, user)
        db.commit()
    return _back_to_users()


@router.post("/users/{user_id}/reset-link", response_class=HTMLResponse)
def reset_link(
    request: Request,
    user_id: int,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    """Make a one-time password reset link to hand to the user (there is no e-mail)."""
    user = _get_user(db, user_id)
    if user.is_closed:
        raise HTTPException(status_code=400, detail="Kapatılmış hesap için bağlantı üretilemez.")
    token = create_reset_token(db, user, admin)
    audit.record(db, request, "user.reset_link", target_user=user)
    db.commit()
    link = str(request.url_for("reset_form", token=token))
    return templates.TemplateResponse(
        request,
        "admin/reset_link.html",
        {"target": user, "link": link, "hours": int(RESET_LINK_LIFETIME.total_seconds() // 3600)},
    )


@router.post("/users/{user_id}/reset-2fa")
def reset_two_factor(request: Request, user_id: int, db: Session = Depends(get_db)):
    """For a user who lost their phone. They log in with the password alone afterwards."""
    user = _get_user(db, user_id)
    if user.has_2fa or user.totp_pending:
        remove_second_factors(user)
        end_all_sessions(db, user.id)
        audit.record(db, request, "user.2fa_reset", target_user=user)
        db.commit()
    return _back_to_users()


# --- Documents ---------------------------------------------------------------


@router.get("/documents", response_class=HTMLResponse)
def list_documents(request: Request, db: Session = Depends(get_db)):
    counts = dict(
        db.execute(select(Download.document_id, func.count()).group_by(Download.document_id)).all()
    )
    documents = db.scalars(
        select(Document).options(joinedload(Document.uploader)).order_by(Document.created_at.desc())
    ).all()
    return templates.TemplateResponse(
        request, "admin/documents.html", {"documents": documents, "counts": counts}
    )


def _set_document_active(request: Request, db: Session, document_id: int, active: bool):
    document = db.get(Document, document_id)
    if document is None:
        raise HTTPException(status_code=404)
    document.is_active = active
    # An admin decision: the uploader can no longer republish it themselves.
    document.withdrawn = False
    audit.record(
        db,
        request,
        "document.activate" if active else "document.deactivate",
        target_document=document,
        detail=document.title,
    )
    db.commit()
    if active:
        note_published(db, document)
    return RedirectResponse("/admin/documents", status_code=303)


@router.post("/documents/{document_id}/deactivate")
def deactivate_document(request: Request, document_id: int, db: Session = Depends(get_db)):
    return _set_document_active(request, db, document_id, False)


@router.post("/documents/{document_id}/activate")
def activate_document(request: Request, document_id: int, db: Session = Depends(get_db)):
    return _set_document_active(request, db, document_id, True)


# --- Download log ------------------------------------------------------------


def _optional_id(value: str) -> int | None:
    # An unselected filter arrives as an empty string.
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else None


@router.get("/downloads", response_class=HTMLResponse)
def list_downloads(
    request: Request,
    user_id: str = "",
    user: str = "",
    document_id: str = "",
    page: str = "",
    db: Session = Depends(get_db),
):
    selected_user = _optional_id(user_id)
    user = user.strip()[:255]
    if user and selected_user is None:
        # E-mail or student number, typed by the admin (a list of every user would not scale).
        found = db.scalar(
            select(User.id).where(
                or_(User.email == normalize_email(user), User.student_no == user.upper())
            )
        )
        selected_user = found if found is not None else -1
    selected_document = _optional_id(document_id)
    conditions = []
    if selected_user is not None:
        conditions.append(Download.user_id == selected_user)
    if selected_document is not None:
        conditions.append(Download.document_id == selected_document)

    total = db.scalar(select(func.count()).select_from(Download).where(*conditions))
    page_count = max(1, -(-total // LOG_PAGE_SIZE))
    current = _page_number(page, page_count)
    downloads = db.scalars(
        select(Download)
        .where(*conditions)
        .options(joinedload(Download.user), joinedload(Download.document))
        .order_by(Download.created_at.desc(), Download.id.desc())
        .limit(LOG_PAGE_SIZE)
        .offset((current - 1) * LOG_PAGE_SIZE)
    ).all()
    flagged_ids = bulk_download_user_ids(db)
    selected_user_row = db.get(User, selected_user) if selected_user and selected_user > 0 else None
    documents = db.execute(select(Document.id, Document.title, Document.course)).all()
    user_field = user
    if selected_user_row is not None:
        user_field = selected_user_row.student_no or (
            "" if selected_user_row.is_closed else selected_user_row.email
        )

    def page_url(number: int) -> str:
        params = {
            "user_id": selected_user if selected_user and selected_user > 0 else "",
            "user": user if not selected_user_row else "",
            "document_id": selected_document or "",
        }
        query = {k: v for k, v in params.items() if v} | {"page": number}
        return "/admin/downloads?" + urlencode(query)

    return templates.TemplateResponse(
        request,
        "admin/downloads.html",
        {
            "downloads": downloads,
            "total": total,
            "page": current,
            "page_count": page_count,
            "page_url": page_url,
            "documents": sorted(documents, key=lambda d: fold(d.title)),
            "user_field": user_field,
            "selected_user": selected_user,
            "selected_user_row": selected_user_row,
            "selected_document": selected_document,
            "flagged": flagged_ids,
            "flagged_users": db.scalars(select(User).where(User.id.in_(flagged_ids))).all(),
            "limit": DOWNLOAD_LIMIT_PER_HOUR,
        },
    )


# --- Leak investigation ------------------------------------------------------


def _investigation_page(request: Request, status_code: int = 200, **context):
    defaults = {
        "error": "",
        "code": "",
        "report": None,
        "filename": "",
        "results": [],
        "candidates": [],
        "extensions": INVESTIGATE_EXTENSIONS,
    }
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


# OCR misreads a character now and then (8/B/S, 0/D); codes this close are suggested.
_NEAR_DISTANCE = 2


def _add_near_matches(db: Session, results: list[dict]) -> None:
    missing = [r for r in results if r["record"] is None]
    if not missing:
        return
    known = db.scalars(select(Download.code)).all()  # bounded by RETENTION_DAYS
    for result in missing:
        near = sorted(
            (code_distance(k, result["code"]), k) for k in known
            if code_distance(k, result["code"]) <= _NEAR_DISTANCE
        )
        result["near"] = list(_match_codes(db, [k for _, k in near[:3]]).values())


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
    """Look up a typed code, or search an uploaded PDF or image for codes, names and numbers."""
    if file is not None and file.filename:
        name = display_filename(file.filename)
        limit = get_settings().max_upload_bytes
        data = file.file.read(limit + 1)
        if len(data) > limit:
            return _investigation_page(
                request, 400, error=f"Dosya en fazla {get_settings().max_upload_mb} MB olabilir."
            )
        extension = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if extension not in INVESTIGATE_EXTENSIONS:
            return _investigation_page(
                request, 400, error="Desteklenen türler: " + ", ".join(INVESTIGATE_EXTENSIONS)
            )
        try:
            report = heavy_pool.run(
                analyze_pdf, data, extension, get_settings().ocr_languages, timeout=600
            )
        except WatermarkError:
            return _investigation_page(
                request,
                400,
                error="Dosya okunamadı. Geçerli, parolasız bir PDF veya görsel yükleyin.",
            )
        except PdfWorkerError:
            return _investigation_page(
                request, 503, error="İnceleme zaman aşımına uğradı. Daha küçük bir dosya deneyin."
            )
        found = report.codes[:MAX_RESULTS]
        records = _match_codes(db, [f.code for f in found])
        results = [{"code": f.code, "found": f, "record": records.get(f.code)} for f in found]
        if report.ocr_pages:
            _add_near_matches(db, results)
        # Codes that exist in the database come first.
        results.sort(key=lambda r: r["record"] is None)
        candidates = [] if any(r["record"] for r in results) else match_users(db, report)
        audit.record(
            db,
            request,
            "investigate.file",
            detail=f"{name}: " + (", ".join(f.code for f in found) or "kod yok"),
        )
        db.commit()
        return _investigation_page(
            request, report=report, filename=name, results=results, candidates=candidates
        )

    code = code.strip()[:40]
    normalized = normalize_code(code)
    if normalized is None:
        return _investigation_page(
            request,
            400,
            code=code,
            error="Geçerli bir kod (DL-XXXXX-XXXXX) girin veya bir dosya seçin.",
        )
    record = _match_codes(db, [normalized]).get(normalized)
    audit.record(
        db,
        request,
        "investigate.code",
        target_user=record.user if record else None,
        detail=normalized + ("" if record else " (kayıt yok)"),
    )
    db.commit()
    return _investigation_page(
        request, code=normalized, results=[{"code": normalized, "found": None, "record": record}]
    )


# --- Audit log ---------------------------------------------------------------


@router.get("/audit", response_class=HTMLResponse)
def audit_log(request: Request, action: str = "", page: str = "", db: Session = Depends(get_db)):
    conditions = [AuditEvent.action == action] if action in audit.ACTIONS else []
    total = db.scalar(select(func.count()).select_from(AuditEvent).where(*conditions))
    page_count = max(1, -(-total // LOG_PAGE_SIZE))
    current = _page_number(page, page_count)
    events = db.scalars(
        select(AuditEvent)
        .where(*conditions)
        .options(
            joinedload(AuditEvent.actor),
            joinedload(AuditEvent.target_user),
            joinedload(AuditEvent.target_document),
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(LOG_PAGE_SIZE)
        .offset((current - 1) * LOG_PAGE_SIZE)
    ).all()

    def page_url(number: int) -> str:
        query = ({"action": action} if conditions else {}) | {"page": number}
        return "/admin/audit?" + urlencode(query)

    return templates.TemplateResponse(
        request,
        "admin/audit.html",
        {
            "events": events,
            "actions": audit.ACTIONS,
            "action": action if conditions else "",
            "total": total,
            "page": current,
            "page_count": page_count,
            "page_url": page_url,
            "retention": get_settings().audit_retention_days,
        },
    )
