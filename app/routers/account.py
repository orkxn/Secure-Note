"""Own account: change e-mail and password. Name and student number are read-only,
because they identify the downloader in the watermark."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import (
    PasswordPolicyError,
    end_all_sessions,
    hash_password,
    is_valid_email,
    normalize_email,
    password_check_limiter,
    require_active_user,
    start_session,
    validate_password,
    verify_password,
)
from app.templating import templates

router = APIRouter(prefix="/account", dependencies=[Depends(require_active_user)])

_MESSAGES = {"email": "E-posta adresiniz güncellendi.", "password": "Parolanız değiştirildi."}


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


@router.get("", response_class=HTMLResponse)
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
    user.email = email
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _page(request, 400, error=unavailable)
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
    # Log out every device, then give this browser a fresh session.
    end_all_sessions(db, user.id)
    request.state.session = None
    response = RedirectResponse("/account?saved=password", status_code=303)
    start_session(db, response, request, user)
    return response
