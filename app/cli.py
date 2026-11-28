"""Management commands.

Usage:
    python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
"""

import argparse
import getpass
import sys
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import User, UserRole, UserStatus
from app.security import PasswordPolicyError, hash_password, validate_password


class CLIError(Exception):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    p_admin = sub.add_parser("create-admin", help="Yeni bir admin kullanıcı oluşturur")
    p_admin.add_argument("--email")
    p_admin.add_argument("--name", help="Ad Soyad")
    p_admin.set_defaults(func=_cmd_create_admin)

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
