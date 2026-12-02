"""Sending e-mail through an SMTP relay (Brevo, Resend, Amazon SES, a university server...).

The relay delivers the mail; this module only hands it over. Sending straight to the
recipients' servers from a home connection does not work: such addresses are on block
lists and port 25 is usually closed.
"""

import json
import os
import smtplib
import ssl
import threading
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from pathlib import Path

from app.config import get_settings
from app.timezones import LOCAL_TZ

_TIMEOUT_SECONDS = 30
# Share of MAIL_DAILY_LIMIT that course notifications may use. The rest stays free for
# password resets and address confirmations, which users wait for.
BULK_SHARE = 0.8


class MailError(RuntimeError):
    """The relay could not be reached or refused the message."""


class MailQuotaExceeded(MailError):
    """Today's MAIL_DAILY_LIMIT (or the notifications' share of it) is used up."""


# --- Daily limit ------------------------------------------------------------------
# Counted in a small file in the storage volume, so a restart does not reset it.

_QUOTA_LOCK = threading.Lock()


def _usage_file() -> Path:
    return get_settings().storage_dir / "mail-usage.json"


def _today() -> str:
    return datetime.now(LOCAL_TZ).date().isoformat()


def sent_today() -> int:
    try:
        data = json.loads(_usage_file().read_text())
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict) or data.get("day") != _today():
        return 0
    sent = data.get("sent")
    return sent if isinstance(sent, int) and sent >= 0 else 0


def _write_sent(sent: int) -> None:
    path = _usage_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"day": _today(), "sent": sent}))
    os.replace(temporary, path)


def _cap(bulk: bool) -> int | None:
    limit = get_settings().mail_daily_limit
    if not limit:
        return None
    return int(limit * BULK_SHARE) if bulk else limit


def bulk_allowed() -> bool:
    """Whether a course notification may still go out today."""
    cap = _cap(bulk=True)
    return cap is None or sent_today() < cap


def _take(bulk: bool) -> None:
    cap = _cap(bulk)
    with _QUOTA_LOCK:
        sent = sent_today()
        if cap is not None and sent >= cap:
            raise MailQuotaExceeded(f"daily e-mail limit reached ({sent} sent today)")
        _write_sent(sent + 1)


def _give_back() -> None:
    with _QUOTA_LOCK:
        _write_sent(max(0, sent_today() - 1))


def build(to: str, subject: str, body: str, headers: dict[str, str] | None = None) -> EmailMessage:
    settings = get_settings()
    sender = settings.mail_from or ""
    message = EmailMessage()  # refuses line breaks in header values (no header injection)
    message["From"] = formataddr((settings.app_name, sender))
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False)
    message["Message-ID"] = make_msgid(domain=sender.rpartition("@")[2] or None)
    # Tells autoresponders not to answer (RFC 3834).
    message["Auto-Submitted"] = "auto-generated"
    for name, value in (headers or {}).items():
        message[name] = value
    message.set_content(body)
    return message


def deliver(message: EmailMessage) -> None:
    """Hand one message to the relay. Tests replace this function."""
    settings = get_settings()
    if not settings.smtp_host:
        raise MailError("SMTP_HOST is not set")
    context = ssl.create_default_context()
    password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
    try:
        if settings.smtp_security == "ssl":
            smtp = smtplib.SMTP_SSL(
                settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS, context=context
            )
        else:
            smtp = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS)
        with smtp:
            if settings.smtp_security == "starttls":
                smtp.starttls(context=context)
            if settings.smtp_username:
                smtp.login(settings.smtp_username, password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        raise MailError(f"{type(exc).__name__}: {exc}") from exc


def send(
    to: str,
    subject: str,
    body: str,
    headers: dict[str, str] | None = None,
    *,
    bulk: bool = False,
) -> None:
    """Send one message, within today's limit. `bulk` marks course notifications, which
    stop earlier so password resets and confirmations still go out."""
    message = build(to, subject, body, headers)
    _take(bulk)
    try:
        deliver(message)
    except MailError:
        _give_back()  # the relay did not accept it, so it does not count against its quota
        raise
