"""Own account: change e-mail and password. Name and student number are read-only,
because they identify the downloader in the watermark."""

import segno
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import audit, mailer, totp
from app.accounts import close_account, remove_second_factors
from app.config import get_settings
from app.db import get_db
from app.models import User
from app.notifications import send_verification
from app.security import (
    MFA_COOKIE,
    PasswordPolicyError,
    delete_cookie,
    end_all_sessions,
    end_session,
    hash_password,
    is_valid_email,
    normalize_email,
    password_check_limiter,
    require_active_user,
    start_session,
    validate_password,
    verify_mail_limiter,
    verify_password,
)
from app.templating import templates

router = APIRouter(prefix="/account")

_MESSAGES = {
    "email": "E-posta adresiniz güncellendi.",
    "password": "Parolanız değiştirildi.",
    "2fa_on": "İki adımlı doğrulama açıldı.",
    "2fa_off": "İki adımlı doğrulama kapatıldı.",
    "email_sent": "E-posta adresiniz güncellendi. Yeni adrese bir doğrulama bağlantısı gönderdik.",
}


def _page(request: Request, status_code: int = 200, *, error: str = "", saved: str = ""):
    return templates.TemplateResponse(
        request,
        "account.html",
        {"error": error, "message": _MESSAGES.get(saved, "")},
        status_code=status_code,
    )


def _check_current_password(user: User, password: str) -> tuple[str, int] | None:
    """Both changes require the current password; guessing it is rate limited."""
    if not password_check_limiter.hit(user.id):
        return "Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin.", 429
    if not verify_password(user.password_hash, password[:1024]):
        return "Mevcut parola hatalı.", 400
    password_check_limiter.reset(user.id)
    return None


@router.get("/closed", response_class=HTMLResponse)
def account_closed(request: Request):
    return templates.TemplateResponse(request, "account_closed.html")


@router.get("", response_class=HTMLResponse, dependencies=[Depends(require_active_user)])
def account(request: Request, saved: str = ""):
    return _page(request, saved=saved)


@router.post("/email", response_class=HTMLResponse)
def change_email(
    request: Request,
    email: str = Form(""),
    current_password: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    email = normalize_email(email)
    if not is_valid_email(email):
        return _page(request, 400, error="Geçerli bir e-posta adresi girin.")
    if problem := _check_current_password(user, current_password):
        return _page(request, problem[1], error=problem[0])
    # Deliberately vague: do not confirm that another account uses the address.
    unavailable = "Bu e-posta adresi kullanılamıyor."
    if db.scalar(select(User.id).where(User.email == email, User.id != user.id)) is not None:
        return _page(request, 400, error=unavailable)
    changed = email != user.email
    if changed:
        user.email = email
        user.email_verified_at = None  # notifications wait until the new address is confirmed
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _page(request, 400, error=unavailable)
    if changed and get_settings().mail_enabled and verify_mail_limiter.hit(user.id):
        try:
            send_verification(user)
        except mailer.MailError:
            verify_mail_limiter.undo(user.id)  # the "Ders takibi" page offers to send it again
        else:
            return RedirectResponse("/account?saved=email_sent", status_code=303)
    return RedirectResponse("/account?saved=email", status_code=303)


@router.post("/password", response_class=HTMLResponse)
def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    new_password_confirm: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    try:
        validate_password(new_password)
    except PasswordPolicyError as exc:
        return _page(request, 400, error=str(exc))
    if new_password != new_password_confirm:
        return _page(request, 400, error="Yeni parolalar eşleşmiyor.")
    if problem := _check_current_password(user, current_password):
        return _page(request, problem[1], error=problem[0])

    user.password_hash = hash_password(new_password)
    audit.record(db, request, "account.password_changed", target_user=user)
    # Log out every device, then give this browser a fresh session.
    end_all_sessions(db, user.id)
    request.state.session = None
    response = RedirectResponse("/account?saved=password", status_code=303)
    start_session(db, response, request, user)
    return response


# --- Two-factor authentication ----------------------------------------------


def _2fa_page(
    request: Request, user: User, status_code: int = 200, *, error: str = "", required=False
):
    context = {"error": error, "required": required, "secret": "", "qr": ""}
    if not user.has_2fa and user.totp_pending:
        uri = totp.provisioning_uri(user.totp_pending, user.email, get_settings().app_name)
        # Inline SVG: allowed by the Content-Security-Policy, unlike data: images.
        svg = segno.make(uri, error="m").svg_inline(scale=4, border=2, light="#fff", dark="#000")
        # segno builds the SVG from the URI's bits only; no user text is placed in it.
        context |= {"secret": totp.grouped(user.totp_pending), "qr": Markup(svg)}  # noqa: S704
    return templates.TemplateResponse(request, "account_2fa.html", context, status_code=status_code)


@router.get("/2fa", response_class=HTMLResponse)
def two_factor(
    request: Request,
    required: str = "",
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    if not user.has_2fa and not user.totp_pending:
        user.totp_pending = totp.generate_secret()
        db.commit()
    return _2fa_page(request, user, required=bool(required))


@router.post("/2fa/enable", response_class=HTMLResponse)
def enable_two_factor(
    request: Request,
    code: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    if user.has_2fa or not user.totp_pending:
        return RedirectResponse("/account/2fa", status_code=303)
    if not password_check_limiter.hit(("2fa", user.id)):
        return _2fa_page(
            request, user, 429, error="Çok fazla hatalı deneme. 15 dakika sonra tekrar deneyin."
        )
    step = totp.verify(user.totp_pending, code[:20], None)
    if step is None:
        return _2fa_page(request, user, 400, error="Kod hatalı. Uygulamadaki güncel kodu girin.")
    password_check_limiter.reset(("2fa", user.id))
    user.totp_secret, user.totp_pending, user.totp_last_step = user.totp_pending, None, step
    audit.record(db, request, "account.2fa_enabled", target_user=user)
    db.commit()
    return RedirectResponse("/account?saved=2fa_on", status_code=303)


@router.post("/2fa/disable", response_class=HTMLResponse)
def disable_two_factor(
    request: Request,
    current_password: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    if not user.has_2fa:
        return RedirectResponse("/account/2fa", status_code=303)
    if problem := _check_current_password(user, current_password):
        return _page(request, problem[1], error=problem[0])
    remove_second_factors(user)
    audit.record(db, request, "account.2fa_disabled", target_user=user)
    db.commit()
    return RedirectResponse("/account?saved=2fa_off", status_code=303)


# --- Closing the account ----------------------------------------------------


@router.post("/close", response_class=HTMLResponse)
def close_own_account(
    request: Request,
    current_password: str = Form(""),
    confirm: str = Form(""),
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    if user.is_admin:
        return _page(
            request, 400, error="Yönetici hesapları başka bir yönetici tarafından kapatılır."
        )
    if confirm != "1":
        return _page(request, 400, error="Hesabı kapatmak için onay kutusunu işaretleyin.")
    if problem := _check_current_password(user, current_password):
        return _page(request, problem[1], error=problem[0])
    audit.record(db, request, "account.close", target_user=user)
    close_account(db, user)
    db.commit()
    request.state.session = None  # already deleted with all sessions of the user
    response = RedirectResponse("/account/closed", status_code=303)
    end_session(db, response, request)
    delete_cookie(response, MFA_COOKIE)
    return response
