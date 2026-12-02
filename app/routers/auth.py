"""Registration, login, logout and the privacy notice."""

import logging
import re

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit, mailer, totp
from app.accounts import (
    MAIL_RESET_LINK_LIFETIME,
    create_reset_token,
    find_reset,
    needs_email_verification,
)
from app.config import get_settings
from app.db import get_db
from app.models import PasswordReset, User, UserStatus, utcnow
from app.notifications import send_verification
from app.security import (
    MFA_COOKIE,
    PasswordPolicyError,
    authenticate,
    begin_second_step,
    client_ip,
    delete_cookie,
    end_all_sessions,
    end_session,
    hash_password,
    is_valid_email,
    login_ip_limiter,
    login_limiter,
    normalize_email,
    pending_second_step,
    register_ip_limiter,
    reset_mail_ip_limiter,
    reset_mail_limiter,
    safe_next,
    start_session,
    totp_limiter,
    validate_password,
    verify_mail_limiter,
)
from app.templating import templates

router = APIRouter()
logger = logging.getLogger("uvicorn.error")

_STUDENT_NO_RE = re.compile(r"^[A-Za-z0-9-]{3,50}$")

LOGIN_ERROR = "E-posta veya parola hatalı."
TOO_MANY_LOGINS = "Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin."
STATUS_MESSAGES = {
    UserStatus.PENDING: "Hesabınız henüz onaylanmadı.",
    UserStatus.BLOCKED: "Hesabınız engellenmiş. Yönetici ile iletişime geçin.",
}
UNVERIFIED_MESSAGE = (
    "E-posta adresiniz henüz doğrulanmadı. Doğrulama bağlantısını {address} adresine yeniden "
    "gönderdik; bağlantıyı açtıktan sonra hesabınız yönetici onayına düşer."
)
UNVERIFIED_LIMIT_MESSAGE = (
    "E-posta adresiniz henüz doğrulanmadı. Size gönderdiğimiz bağlantıyı açın (gelen kutusu ve "
    "spam klasörü). Bağlantı gelmediyse bir saat sonra tekrar giriş yapmayı deneyin."
)


def _resend_verification(user: User) -> bool:
    """Send the confirmation link again, a few times an hour at most."""
    if not verify_mail_limiter.hit(user.id):
        return False
    try:
        send_verification(user)
    except mailer.MailError as exc:
        verify_mail_limiter.undo(user.id)
        logger.warning("verification e-mail failed: %s", exc)
        return False
    return True


def _register_errors(
    full_name: str, email: str, student_no: str, password: str, password_confirm: str, kvkk: bool
) -> list[str]:
    errors = []
    # The name ends up in the watermark and PDF metadata, so control characters are rejected.
    if not 3 <= len(full_name) <= 200 or not full_name.isprintable():
        errors.append("Ad soyad 3 ile 200 karakter arasında olmalıdır.")
    if not is_valid_email(email):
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


def _send_first_verification(user: User) -> None:
    # `user` is detached by now; send_verification reads only its id and e-mail.
    verify_mail_limiter.hit(user.id)
    try:
        send_verification(user)
    except mailer.MailError as exc:
        logger.warning("verification e-mail failed: %s", exc)


@router.post("/register", response_class=HTMLResponse)
def register(
    request: Request,
    background: BackgroundTasks,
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
        user = User(
            email=email,
            full_name=full_name,
            student_no=student_no,
            password_hash=password_hash,
            kvkk_accepted_at=utcnow(),
        )
        db.add(user)
        try:
            db.commit()
        except IntegrityError:  # registered by a parallel request in the meantime
            db.rollback()
        else:
            if get_settings().mail_enabled:
                # After the response, so it takes as long as for an address already in use.
                background.add_task(_send_first_verification, user)
    # Same answer in every case: the form must not reveal who is already registered.
    return RedirectResponse("/register/done", status_code=303)


@router.get("/register/done", response_class=HTMLResponse)
def register_done(request: Request):
    return templates.TemplateResponse(request, "register_done.html")


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "", reset: str = ""):
    if request.state.user and request.state.user.is_active:
        return RedirectResponse(safe_next(next) or "/", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "email": "",
            "error": None,
            "next": safe_next(next) or "",
            "message": "Parolanız değiştirildi. Yeni parolanızla giriş yapın." if reset else "",
        },
    )


@router.post("/login", response_class=HTMLResponse)
def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    db: Session = Depends(get_db),
):
    email = normalize_email(email)[:255]
    next_path = safe_next(next)

    def fail(message: str, status_code: int):
        return templates.TemplateResponse(
            request,
            "login.html",
            {"email": email, "error": message, "next": next_path or "", "message": ""},
            status_code=status_code,
        )

    ip = client_ip(request)
    limit_key = (ip, email)
    if not login_ip_limiter.hit(ip):
        audit.record_lockout(db, request, "login.locked", ip, "IP başına sınır")
        return fail(TOO_MANY_LOGINS, 429)
    if not login_limiter.hit(limit_key):
        # A refused attempt must not eat into the quota shared by everyone behind this IP.
        login_ip_limiter.undo(ip)
        audit.record_lockout(db, request, "login.locked", limit_key, f"e-posta: {email}")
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
        if needs_email_verification(user):
            if _resend_verification(user):
                return fail(UNVERIFIED_MESSAGE.format(address=user.email), 403)
            return fail(UNVERIFIED_LIMIT_MESSAGE, 403)
        return fail(STATUS_MESSAGES[user.status], 403)

    if user.has_2fa:
        db.commit()  # a password rehash, if any
        response = RedirectResponse("/login/2fa", status_code=303)
        begin_second_step(response, user, next_path)
        return response

    response = RedirectResponse(next_path or "/", status_code=303)
    start_session(db, response, request, user)
    return response


def _second_step_page(request: Request, status_code: int = 200, error: str = ""):
    return templates.TemplateResponse(
        request, "login_2fa.html", {"error": error}, status_code=status_code
    )


@router.get("/login/2fa", response_class=HTMLResponse)
def second_step_form(request: Request, db: Session = Depends(get_db)):
    if pending_second_step(db, request) is None:
        return RedirectResponse("/login", status_code=303)
    return _second_step_page(request)


@router.post("/login/2fa", response_class=HTMLResponse)
def second_step(request: Request, code: str = Form(""), db: Session = Depends(get_db)):
    pending = pending_second_step(db, request)
    if pending is None:
        return RedirectResponse("/login", status_code=303)
    user, next_path = pending
    if not totp_limiter.hit(user.id):
        audit.record_lockout(db, request, "login.2fa_locked", user.id, "")
        return _second_step_page(request, 429, TOO_MANY_LOGINS)
    step = totp.verify(user.totp_secret, code[:20], user.totp_last_step)
    if step is None:
        return _second_step_page(request, 401, "Kod hatalı veya süresi geçmiş.")
    totp_limiter.reset(user.id)
    user.totp_last_step = step
    response = RedirectResponse(next_path or "/", status_code=303)
    start_session(db, response, request, user)
    delete_cookie(response, MFA_COOKIE)
    return response


# --- Password reset: link by e-mail ("Şifremi unuttum") ---------------------

_RESET_SENT = (
    "Bu adrese kayıtlı aktif bir hesap varsa parola sıfırlama bağlantısı gönderildi. "
    "Gelen kutunuzu (ve spam klasörünü) kontrol edin. Bağlantı {minutes} dakika geçerlidir."
)


def _forgot_page(request: Request, status_code: int = 200, *, email="", message="", error=""):
    return templates.TemplateResponse(
        request,
        "forgot_password.html",
        {"email": email, "message": message, "error": error},
        status_code=status_code,
    )


def _send_reset_mail(to: str, link: str) -> None:
    """Runs after the response is sent, so the reply takes as long for unknown addresses."""
    settings = get_settings()
    minutes = int(MAIL_RESET_LINK_LIFETIME.total_seconds() // 60)
    body = "\n".join(
        [
            f"{settings.app_name} hesabınız için parola sıfırlama istendi.",
            "Yeni parola belirlemek için bağlantıyı açın:",
            "",
            link,
            "",
            f"Bağlantı {minutes} dakika geçerlidir ve yalnızca bir kez kullanılabilir.",
            "Bu isteği siz yapmadıysanız e-postayı yok sayın; parolanız değişmez.",
        ]
    )
    try:
        mailer.send(to, "Parola sıfırlama", body + "\n")
    except mailer.MailError as exc:
        logger.warning("password reset e-mail failed: %s", exc)


@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_form(request: Request):
    if not get_settings().mail_enabled:
        return RedirectResponse("/login", status_code=303)
    return _forgot_page(request)


@router.post("/forgot-password", response_class=HTMLResponse)
def forgot_password(
    request: Request,
    background: BackgroundTasks,
    email: str = Form(""),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if not settings.mail_enabled:
        return RedirectResponse("/login", status_code=303)
    email = normalize_email(email)[:255]
    if not is_valid_email(email):
        return _forgot_page(request, 400, email=email, error="Geçerli bir e-posta adresi girin.")
    if not reset_mail_ip_limiter.hit(client_ip(request)):
        return _forgot_page(
            request, 429, email=email, error="Çok fazla istek. Bir saat sonra tekrar deneyin."
        )
    # The same answer whether or not the address belongs to an account.
    minutes = int(MAIL_RESET_LINK_LIFETIME.total_seconds() // 60)
    answer = _forgot_page(request, message=_RESET_SENT.format(minutes=minutes))
    user = db.scalar(select(User).where(User.email == email))
    if user is None or user.is_closed or user.status != UserStatus.ACTIVE:
        return answer
    if not reset_mail_limiter.hit(user.id):
        return answer  # the earlier mails are still valid
    token = create_reset_token(db, user, None, MAIL_RESET_LINK_LIFETIME)
    audit.record(db, request, "account.reset_mail", target_user=user)
    db.commit()
    # Built from PUBLIC_BASE_URL, never from the request's Host header: a forged Host would
    # otherwise put an attacker's site into the link (password reset poisoning).
    background.add_task(_send_reset_mail, user.email, f"{settings.public_base_url}/reset/{token}")
    return answer


# --- Password reset (link by e-mail or from an admin) -----------------------


def _reset_page(request: Request, reset: PasswordReset | None, status_code=200, error=""):
    return templates.TemplateResponse(
        request,
        "reset_password.html",
        {"valid": reset is not None, "error": error},
        status_code=status_code if reset else 404,
    )


@router.get("/reset/{token}", response_class=HTMLResponse)
def reset_form(request: Request, token: str, db: Session = Depends(get_db)):
    return _reset_page(request, find_reset(db, token))


@router.post("/reset/{token}", response_class=HTMLResponse)
def reset_password(
    request: Request,
    token: str,
    new_password: str = Form(""),
    new_password_confirm: str = Form(""),
    db: Session = Depends(get_db),
):
    reset = find_reset(db, token)
    if reset is None:
        return _reset_page(request, None)
    try:
        validate_password(new_password)
    except PasswordPolicyError as exc:
        return _reset_page(request, reset, 400, str(exc))
    if new_password != new_password_confirm:
        return _reset_page(request, reset, 400, "Parolalar eşleşmiyor.")
    user = reset.user
    user.password_hash = hash_password(new_password)
    end_all_sessions(db, user.id)
    db.delete(reset)
    audit.record(db, request, "account.password_reset", actor=user, target_user=user)
    db.commit()
    response = RedirectResponse("/login?reset=1", status_code=303)
    end_session(db, response, request)  # whoever was logged in in this browser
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
        {
            "controller": settings.kvkk_controller_name,
            "contact": settings.kvkk_contact_email,
        },
    )
