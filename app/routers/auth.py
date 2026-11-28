"""Registration, login, logout and the privacy notice."""

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User, UserStatus, utcnow
from app.security import (
    PasswordPolicyError,
    authenticate,
    client_ip,
    end_session,
    hash_password,
    login_ip_limiter,
    login_limiter,
    normalize_email,
    register_ip_limiter,
    start_session,
    validate_password,
)
from app.templating import templates

router = APIRouter()

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
_STUDENT_NO_RE = re.compile(r"^[A-Za-z0-9-]{3,50}$")

LOGIN_ERROR = "E-posta veya parola hatalı."
TOO_MANY_LOGINS = "Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin."
STATUS_MESSAGES = {
    UserStatus.PENDING: "Hesabınız henüz onaylanmadı.",
    UserStatus.BLOCKED: "Hesabınız engellenmiş. Yönetici ile iletişime geçin.",
}


def _register_errors(
    full_name: str, email: str, student_no: str, password: str, password_confirm: str, kvkk: bool
) -> list[str]:
    errors = []
    # The name ends up in the watermark and PDF metadata, so control characters are rejected.
    if not 3 <= len(full_name) <= 200 or not full_name.isprintable():
        errors.append("Ad soyad 3 ile 200 karakter arasında olmalıdır.")
    if len(email) > 255 or not _EMAIL_RE.fullmatch(email):
        errors.append("Geçerli bir e-posta adresi girin.")
    if not _STUDENT_NO_RE.fullmatch(student_no):
        errors.append("Öğrenci numarası 3-50 karakter olmalı; harf, rakam ve tire içerebilir.")
    try:
        validate_password(password)
    except PasswordPolicyError as exc:
        errors.append(str(exc))
    if password != password_confirm:
        errors.append("Parolalar eşleşmiyor.")
    if not kvkk:
        errors.append("Devam etmek için KVKK aydınlatma metnini onaylamalısınız.")
    return errors


@router.get("/register", response_class=HTMLResponse)
def register_form(request: Request):
    if request.state.user:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "register.html", {"values": {}, "errors": []})


@router.post("/register", response_class=HTMLResponse)
def register(
    request: Request,
    full_name: str = Form(""),
    email: str = Form(""),
    student_no: str = Form(""),
    password: str = Form(""),
    password_confirm: str = Form(""),
    kvkk: str = Form(""),
    db: Session = Depends(get_db),
):
    full_name = " ".join(full_name.split())
    email = normalize_email(email)
    student_no = student_no.strip().upper()

    def fail(errors: list[str], status_code: int):
        values = {"full_name": full_name, "email": email, "student_no": student_no}
        return templates.TemplateResponse(
            request,
            "register.html",
            {"values": values, "errors": errors},
            status_code=status_code,
        )

    errors = _register_errors(full_name, email, student_no, password, password_confirm, bool(kvkk))
    if errors:
        return fail(errors, 400)
    # Only complete applications count, so correcting typos does not use up the limit.
    if not register_ip_limiter.hit(client_ip(request)):
        return fail(["Çok fazla kayıt başvurusu yapıldı. Daha sonra tekrar deneyin."], 429)

    # Hash before looking for duplicates so both paths take about the same time.
    password_hash = hash_password(password)
    exists = db.scalar(
        select(User.id).where(or_(User.email == email, User.student_no == student_no)).limit(1)
    )
    if exists is None:
        db.add(
            User(
                email=email,
                full_name=full_name,
                student_no=student_no,
                password_hash=password_hash,
                kvkk_accepted_at=utcnow(),
            )
        )
        try:
            db.commit()
        except IntegrityError:  # registered by a parallel request in the meantime
            db.rollback()
    # Same answer in every case: the form must not reveal who is already registered.
    return RedirectResponse("/register/done", status_code=303)


@router.get("/register/done", response_class=HTMLResponse)
def register_done(request: Request):
    return templates.TemplateResponse(request, "register_done.html")


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if request.state.user and request.state.user.is_active:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"email": "", "error": None})


@router.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    db: Session = Depends(get_db),
):
    email = normalize_email(email)[:255]

    def fail(message: str, status_code: int):
        return templates.TemplateResponse(
            request, "login.html", {"email": email, "error": message}, status_code=status_code
        )

    ip = client_ip(request)
    limit_key = (ip, email)
    if not login_ip_limiter.hit(ip):
        return fail(TOO_MANY_LOGINS, 429)
    if not login_limiter.hit(limit_key):
        # A refused attempt must not eat into the quota shared by everyone behind this IP.
        login_ip_limiter.undo(ip)
        return fail(TOO_MANY_LOGINS, 429)

    user = authenticate(db, email, password)
    if user is None:
        return fail(LOGIN_ERROR, 401)
    login_limiter.reset(limit_key)
    # Only undo (never reset): logging into an own account must not clear the IP's failures.
    login_ip_limiter.undo(ip)

    # Reached only with the correct password, so the status is told to the account owner only.
    if user.status != UserStatus.ACTIVE:
        db.commit()
        return fail(STATUS_MESSAGES[user.status], 403)

    response = RedirectResponse("/", status_code=303)
    start_session(db, response, request, user)
    return response


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)):
    response = RedirectResponse("/login", status_code=303)
    end_session(db, response, request)
    return response


@router.get("/kvkk", response_class=HTMLResponse)
def kvkk(request: Request):
    settings = get_settings()
    return templates.TemplateResponse(
        request,
        "kvkk.html",
        {"controller": settings.kvkk_controller_name, "contact": settings.kvkk_contact_email},
    )
