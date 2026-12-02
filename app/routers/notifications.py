"""Following courses, confirming the e-mail address, and unsubscribing from e-mails."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.library import course_labels
from app.mailer import MailError
from app.models import User, UserStatus, utcnow
from app.notifications import (
    MAX_SUBSCRIPTIONS,
    SubscriptionError,
    course_choices,
    send_verification,
    set_subscriptions,
    unsubscribe_all,
    user_for_unsubscribe_token,
    user_for_verify_token,
)
from app.security import require_active_user, verify_mail_limiter
from app.templating import templates

router = APIRouter()

_MESSAGES = {
    "saved": "Takip ettiğiniz dersler kaydedildi.",
    "sent": "Doğrulama bağlantısı e-posta adresinize gönderildi. Gelen kutunuzu "
    "(ve spam klasörünü) kontrol edin.",
}


def _page(
    request: Request,
    db: Session,
    user: User,
    status_code: int = 200,
    *,
    error: str = "",
    message: str = "",
    other: str = "",
):
    labels = course_labels(db)
    return templates.TemplateResponse(
        request,
        "account_courses.html",
        {
            "choices": course_choices(db, user, labels),
            "course_options": labels.values(),
            "mail_enabled": get_settings().mail_enabled,
            "max_subscriptions": MAX_SUBSCRIPTIONS,
            "error": error,
            "message": message,
            "other": other,
        },
        status_code=status_code,
    )


@router.get("/account/courses", response_class=HTMLResponse)
def courses(
    request: Request,
    saved: str = "",
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    return _page(request, db, user, message=_MESSAGES.get(saved, ""))


@router.post("/account/courses", response_class=HTMLResponse)
async def save_courses(
    request: Request,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    form = await request.form()
    keys = [k for k in form.getlist("course") if isinstance(k, str)][: MAX_SUBSCRIPTIONS * 10]
    other = form.get("other")
    other = other if isinstance(other, str) else ""
    try:
        set_subscriptions(db, user, keys, other, course_labels(db))
    except SubscriptionError as exc:
        db.rollback()
        return _page(request, db, user, 400, error=str(exc), other=other)
    db.commit()
    return RedirectResponse("/account/courses?saved=saved", status_code=303)


@router.post("/account/verify-email", response_class=HTMLResponse)
def request_verification(
    request: Request,
    user: User = Depends(require_active_user),
    db: Session = Depends(get_db),
):
    if not get_settings().mail_enabled or user.email_verified:
        return RedirectResponse("/account/courses", status_code=303)
    if not verify_mail_limiter.hit(user.id):
        return _page(
            request, db, user, 429,
            error="Çok fazla doğrulama e-postası istendi. Bir saat sonra tekrar deneyin.",
        )
    try:
        send_verification(user)
    except MailError:
        verify_mail_limiter.undo(user.id)
        return _page(
            request, db, user, 502,
            error="E-posta şu anda gönderilemedi. Daha sonra tekrar deneyin.",
        )
    return RedirectResponse("/account/courses?saved=sent", status_code=303)


@router.get("/verify-email/{token}", response_class=HTMLResponse)
def verify_email(request: Request, token: str, db: Session = Depends(get_db)):
    user = user_for_verify_token(db, token)
    if user is not None and not user.email_verified:
        user.email_verified_at = utcnow()
        db.commit()
    pending = user is not None and user.status == UserStatus.PENDING
    return templates.TemplateResponse(
        request,
        "verify_email.html",
        {"valid": user is not None, "pending": pending},
        status_code=200 if user else 400,
    )


@router.get("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe_form(request: Request, token: str, db: Session = Depends(get_db)):
    # A confirmation button, not an action on GET: link scanners open every link in a mail.
    user = user_for_unsubscribe_token(db, token)
    return templates.TemplateResponse(
        request,
        "unsubscribe.html",
        {"valid": user is not None, "done": False},
        status_code=200 if user else 400,
    )


@router.post("/unsubscribe/{token}", response_class=HTMLResponse)
def unsubscribe(request: Request, token: str, db: Session = Depends(get_db)):
    """Also the one-click target of mail programs (List-Unsubscribe-Post), hence no CSRF."""
    user = user_for_unsubscribe_token(db, token)
    if user is not None:
        unsubscribe_all(db, user)
        db.commit()
    return templates.TemplateResponse(
        request,
        "unsubscribe.html",
        {"valid": user is not None, "done": True},
        status_code=200 if user else 400,
    )
