"""Management commands.

Usage:
    python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
    python -m app.cli watermark-sample [--input ders.pdf] [--output sonuc.pdf]
    python -m app.cli purge
"""

import argparse
import getpass
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pymupdf
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.codes import generate_code
from app.config import get_settings
from app.db import SessionLocal
from app.models import User, UserRole, UserStatus
from app.retention import purge_expired
from app.security import PasswordPolicyError, hash_password, normalize_email, validate_password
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
    output = Path(args.output) if args.output else get_settings().storage_dir / "sample" / "filigranli.pdf"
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
    print(f"Silinen indirme kaydı: {result.downloads}, süresi dolmuş oturum: {result.sessions}")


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
