"""Management commands.

Usage:
    python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
    python -m app.cli reset-password --email kisi@example.com
    python -m app.cli disable-2fa --email kisi@example.com
    python -m app.cli backup-db /path/to/copy.db
    python -m app.cli watermark-sample [--input ders.pdf] [--output sonuc.pdf]
    python -m app.cli purge
"""

import argparse
import getpass
import sqlite3
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app import mailer
from app.accounts import remove_second_factors
from app.codes import generate_code
from app.config import get_settings
from app.db import SessionLocal
from app.models import User, UserRole, UserStatus
from app.retention import purge_expired
from app.security import (
    PasswordPolicyError,
    end_all_sessions,
    hash_password,
    normalize_email,
    validate_password,
)
from app.watermark import WatermarkError, watermark_pdf


class CLIError(Exception):
    pass


def create_admin(db: Session, email: str, full_name: str, password: str) -> User:
    """Create an active admin user. Kept separate from argument parsing so it can be tested."""
    email = normalize_email(email)
    full_name = full_name.strip()
    if "@" not in email:
        raise CLIError("Geçerli bir e-posta adresi girin.")
    if not full_name:
        raise CLIError("Ad soyad boş olamaz.")
    try:
        validate_password(password)
    except PasswordPolicyError as exc:
        raise CLIError(str(exc)) from exc

    if db.scalar(select(User).where(User.email == email)) is not None:
        raise CLIError(f"Bu e-posta ile kayıtlı bir kullanıcı zaten var: {email}")

    now = datetime.now(UTC)
    user = User(
        email=email,
        full_name=full_name,
        password_hash=hash_password(password),
        role=UserRole.ADMIN,
        status=UserStatus.ACTIVE,
        kvkk_accepted_at=now,
        created_at=now,
    )
    db.add(user)
    db.commit()
    return user


def _prompt_password() -> str:
    first = getpass.getpass("Parola: ")
    second = getpass.getpass("Parola (tekrar): ")
    if first != second:
        raise CLIError("Parolalar eşleşmiyor.")
    return first


def _cmd_create_admin(args: argparse.Namespace) -> None:
    email = args.email or input("E-posta: ")
    full_name = args.name or input("Ad Soyad: ")
    password = _prompt_password()
    with SessionLocal() as db:
        user = create_admin(db, email, full_name, password)
    print(f"Admin kullanıcı oluşturuldu: {user.email} (id={user.id})")


@dataclass
class _SampleRecipient:
    full_name: str
    student_no: str | None


def _sample_master_pdf() -> bytes:
    """A small test document: two A4 pages and one 16:9 slide."""
    with pymupdf.open() as doc:
        for width, height in ((595, 842), (595, 842), (960, 540)):
            page = doc.new_page(width=width, height=height)
            page.insert_text((56, 72), "Sample lecture notes", fontsize=20)
            body = "Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 40
            page.insert_textbox((56, 100, width - 56, height - 56), body, fontsize=12)
        return doc.tobytes()


def _cmd_watermark_sample(args: argparse.Namespace) -> None:
    """Development helper: unlike real downloads, the result is saved to disk."""
    default = get_settings().storage_dir / "sample" / "filigranli.pdf"
    output = Path(args.output) if args.output else default
    if args.input:
        source = Path(args.input)
        if not source.is_file():
            raise CLIError(f"Dosya bulunamadı: {source}")
        if output.resolve() == source.resolve():
            raise CLIError("Çıktı dosyası girdi dosyasıyla aynı olamaz.")
        master = source.read_bytes()
    else:
        master = _sample_master_pdf()

    code = generate_code()
    recipient = _SampleRecipient(args.name, args.student_no)
    try:
        result = watermark_pdf(master, recipient, code, datetime.now(UTC))
    except WatermarkError as exc:
        raise CLIError("PDF işlenemedi (bozuk, parolalı veya PDF olmayan dosya).") from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result)
    print(f"Filigranlı PDF: {output.resolve()}")
    print(f"İndirme kodu: {code} (deneme kodu, veritabanına kaydedilmedi)")


def _cmd_purge(_args: argparse.Namespace) -> None:
    with SessionLocal() as db:
        result = purge_expired(db)
    print(
        f"Silinen indirme kaydı: {result.downloads}, süresi dolmuş oturum: {result.sessions}, "
        f"denetim kaydı: {result.audit_events}, kapatılmış hesap: {result.closed_accounts}"
    )


def _find_user(db: Session, email: str) -> User:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or user.is_closed:
        raise CLIError(f"Bu e-posta ile açık bir hesap yok: {email}")
    return user


def reset_password(db: Session, email: str, password: str) -> User:
    """Set a new password and log the user out everywhere (e.g. the only admin forgot it)."""
    user = _find_user(db, email)
    try:
        validate_password(password)
    except PasswordPolicyError as exc:
        raise CLIError(str(exc)) from exc
    user.password_hash = hash_password(password)
    end_all_sessions(db, user.id)
    db.commit()
    return user


def disable_2fa(db: Session, email: str) -> User:
    user = _find_user(db, email)
    remove_second_factors(user)
    end_all_sessions(db, user.id)
    db.commit()
    return user


def _cmd_reset_password(args: argparse.Namespace) -> None:
    email = args.email or input("E-posta: ")
    password = _prompt_password()
    with SessionLocal() as db:
        user = reset_password(db, email, password)
    print(f"Parola değiştirildi, tüm oturumlar kapatıldı: {user.email}")


def _cmd_disable_2fa(args: argparse.Namespace) -> None:
    with SessionLocal() as db:
        user = disable_2fa(db, args.email or input("E-posta: "))
    print(f"İki adımlı doğrulama kapatıldı: {user.email}")


def backup_database(target: Path) -> None:
    """Consistent copy of the SQLite database while the application keeps running."""
    url = make_url(get_settings().database_url)
    if url.get_backend_name() != "sqlite" or not url.database:
        raise CLIError("backup-db yalnızca SQLite veritabanı için çalışır.")
    if target.exists():
        raise CLIError(f"Hedef dosya zaten var: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(url.database)
    copy = sqlite3.connect(target)
    try:
        with copy:
            source.backup(copy)
    finally:
        copy.close()
        source.close()


def _cmd_backup_db(args: argparse.Namespace) -> None:
    backup_database(Path(args.target))
    print(f"Veritabanı yedeği: {Path(args.target).resolve()}")


def send_test_mail(to: str) -> None:
    settings = get_settings()
    missing = [
        name
        for name, value in (
            ("SMTP_HOST", settings.smtp_host),
            ("MAIL_FROM", settings.mail_from),
            ("PUBLIC_BASE_URL", settings.public_base_url),
        )
        if not value
    ]
    if missing:
        raise CLIError("Eksik ayar: " + ", ".join(missing))
    body = (
        f"{settings.app_name} e-posta ayarları çalışıyor.\n\n"
        f"Gönderen: {settings.mail_from}\nSunucu: {settings.smtp_host}:{settings.smtp_port}\n"
        f"Site: {settings.public_base_url}\n"
    )
    try:
        mailer.send(to, "Deneme e-postası", body)
    except mailer.MailError as exc:
        raise CLIError(f"E-posta gönderilemedi: {exc}") from exc


def _cmd_send_test_mail(args: argparse.Namespace) -> None:
    send_test_mail(args.to)
    print(f"Gönderildi: {args.to}. Gelen kutusunu ve spam klasörünü kontrol edin.")
    limit = get_settings().mail_daily_limit
    print(f"Bugün gönderilen e-posta: {mailer.sent_today()}" + (f" / {limit}" if limit else ""))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p_admin = sub.add_parser("create-admin", help="Yeni bir admin kullanıcı oluşturur")
    p_admin.add_argument("--email")
    p_admin.add_argument("--name", help="Ad Soyad")
    p_admin.set_defaults(func=_cmd_create_admin)

    p_sample = sub.add_parser("watermark-sample", help="Örnek bir PDF'i filigranlar")
    p_sample.add_argument("--input", help="Filigranlanacak PDF (verilmezse örnek üretilir)")
    p_sample.add_argument("--output", help="Sonuç dosyası")
    p_sample.add_argument("--name", default="Örnek Öğrenci", help="Ad Soyad")
    p_sample.add_argument("--student-no", default="20230001")
    p_sample.set_defaults(func=_cmd_watermark_sample)

    p_purge = sub.add_parser("purge", help="Saklama süresi dolan kayıtları şimdi siler")
    p_purge.set_defaults(func=_cmd_purge)

    p_reset = sub.add_parser("reset-password", help="Bir hesabın parolasını değiştirir")
    p_reset.add_argument("--email")
    p_reset.set_defaults(func=_cmd_reset_password)

    p_2fa = sub.add_parser("disable-2fa", help="Bir hesabın iki adımlı doğrulamasını kapatır")
    p_2fa.add_argument("--email")
    p_2fa.set_defaults(func=_cmd_disable_2fa)

    p_backup = sub.add_parser("backup-db", help="Çalışırken tutarlı veritabanı yedeği alır")
    p_backup.add_argument("target", help="Yedek dosyası (yeni)")
    p_backup.set_defaults(func=_cmd_backup_db)

    p_mail = sub.add_parser("send-test-mail", help="SMTP ayarlarını deneme e-postasıyla sınar")
    p_mail.add_argument("--to", required=True, help="Alıcı adresi")
    p_mail.set_defaults(func=_cmd_send_test_mail)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except CLIError as exc:
        print(f"Hata: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nİptal edildi.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
