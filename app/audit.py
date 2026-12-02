"""Audit log: admin actions, investigations and account security events.

Entries are added to the caller's database session and saved with its next commit, so an
action and its log entry are stored together or not at all.
"""

from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AuditEvent, Document, User
from app.security import RateLimiter, client_ip

# Human-readable names for the admin page.
ACTIONS = {
    "user.approve": "Hesap onaylandı / engel kaldırıldı",
    "user.block": "Hesap engellendi",
    "user.close": "Hesap kapatıldı (yönetici)",
    "user.reset_link": "Parola sıfırlama bağlantısı üretildi",
    "user.2fa_reset": "İki adımlı doğrulama kaldırıldı (yönetici)",
    "document.activate": "Not yayına alındı",
    "document.deactivate": "Not pasife alındı",
    "document.edit": "Not bilgileri düzenlendi",
    "document.withdraw": "Not yükleyeni tarafından kaldırıldı",
    "document.republish": "Not yükleyeni tarafından yeniden yayınlandı",
    "investigate.code": "Soruşturma: kod sorgulandı",
    "investigate.file": "Soruşturma: dosya incelendi",
    "account.close": "Hesap kapatıldı (kullanıcı)",
    "account.password_changed": "Parola değiştirildi",
    "account.password_reset": "Parola sıfırlama bağlantısıyla değiştirildi",
    "account.reset_mail": "Parola sıfırlama e-postası gönderildi",
    "account.2fa_enabled": "İki adımlı doğrulama açıldı",
    "account.2fa_disabled": "İki adımlı doğrulama kapatıldı",
    "login.locked": "Çok fazla hatalı giriş (geçici kilit)",
    "login.2fa_locked": "Çok fazla hatalı doğrulama kodu",
}

# Repeated refusals within the lock window are logged once, so a flood cannot fill the table.
_LOCK_LOG_GATE = RateLimiter(limit=1, window_seconds=15 * 60)


def record(
    db: Session,
    request: Request,
    action: str,
    *,
    actor: User | None = None,
    target_user: User | None = None,
    target_document: Document | None = None,
    detail: str | None = None,
) -> None:
    """Add an audit entry. The actor defaults to the logged-in user."""
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action {action!r}")
    if actor is None:
        actor = getattr(request.state, "user", None)
    db.add(
        AuditEvent(
            action=action,
            actor_id=actor.id if actor else None,
            target_user_id=target_user.id if target_user else None,
            target_document_id=target_document.id if target_document else None,
            detail=detail[:500] if detail else None,
            ip_address=client_ip(request),
        )
    )


def record_lockout(db: Session, request: Request, action: str, key, detail: str) -> None:
    """Log a rate-limit lock, at most once per key and window, and commit."""
    if _LOCK_LOG_GATE.hit((action, key)):
        record(db, request, action, detail=detail)
        db.commit()


def reset_lockout_log() -> None:
    _LOCK_LOG_GATE.clear()
