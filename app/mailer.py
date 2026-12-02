"""Sending e-mail through an SMTP relay (Brevo, Resend, Amazon SES, a university server...).

The relay delivers the mail; this module only hands it over. Sending straight to the
recipients' servers from a home connection does not work: such addresses are on block
lists and port 25 is usually closed.
"""

import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from app.config import get_settings

_TIMEOUT_SECONDS = 30


class MailError(RuntimeError):
    """The relay could not be reached or refused the message."""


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


def send(to: str, subject: str, body: str, headers: dict[str, str] | None = None) -> None:
    deliver(build(to, subject, body, headers))
