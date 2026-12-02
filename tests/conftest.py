import os
import tempfile
from pathlib import Path

# Settings are read at import time, so the test environment must be set up
# before anything from `app` is imported. Tests never touch the real .env/storage.
_TMP = Path(tempfile.mkdtemp(prefix="dersnotu-tests-"))
os.environ["SECRET_KEY"] = "test-secret-key-that-is-long-enough-0123456789"
os.environ["DEBUG"] = "false"
os.environ["DATABASE_URL"] = f"sqlite:///{(_TMP / 'app.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(_TMP / "storage")
# Tests run PDF work in-process and log admins in without a second factor; the tests for
# worker processes and 2FA switch these on themselves.
os.environ["PDF_WORKERS"] = "0"
os.environ["PDF_HEAVY_WORKERS"] = "0"
os.environ["ADMIN_2FA_REQUIRED"] = "false"
os.environ.pop("CONVERTER_SPOOL_DIR", None)

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402

import app.mailer as mailer  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Base, build_engine, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import User, UserRole, UserStatus  # noqa: E402
from app.security import (  # noqa: E402
    hash_password,
    login_ip_limiter,
    login_limiter,
    password_check_limiter,
    register_ip_limiter,
    reset_mail_ip_limiter,
    reset_mail_limiter,
    totp_limiter,
    upload_limiter,
    verify_mail_limiter,
)

PASSWORD = "uzun-bir-parola"


@pytest.fixture
def db(tmp_path) -> Session:
    """A fresh, empty database for each test."""
    engine = build_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture
def client(db):
    """HTTPS client (cookies are Secure) wired to the per-test database."""
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)

    def _get_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_db
    limiters = (
        login_limiter, login_ip_limiter, register_ip_limiter, password_check_limiter,
        upload_limiter, verify_mail_limiter, reset_mail_limiter, reset_mail_ip_limiter,
        totp_limiter,
    )
    for limiter in limiters:
        limiter.clear()
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def make_user(db):
    def _make(email="ogrenci@example.com", role=UserRole.USER, status=UserStatus.ACTIVE, **extra):
        user = User(
            email=email, full_name=extra.pop("full_name", "Test Kullanıcı"),
            password_hash=hash_password(PASSWORD), role=role, status=status, **extra,
        )
        db.add(user)
        db.commit()
        return user

    return _make


MAIL_BASE_URL = "https://notlar.example.com"


@pytest.fixture
def outbox(monkeypatch):
    """Mail is configured; messages are collected here instead of being sent."""
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "mail_from", "notify@example.com")
    monkeypatch.setattr(settings, "public_base_url", MAIL_BASE_URL)
    monkeypatch.setattr(settings, "notify_delay_minutes", 10)
    monkeypatch.setattr(settings, "mail_daily_limit", 0)  # tests of the limit set their own
    sent = []
    monkeypatch.setattr(mailer, "deliver", sent.append)
    return sent
