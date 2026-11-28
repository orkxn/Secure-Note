import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.cli import CLIError, create_admin
from app.db import Base, engine
from app.main import app
from app.models import Document, Download, User, UserRole, UserStatus
from app.security import hash_password, verify_password


def test_index_page_renders():
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_api_docs_disabled_when_not_debug():
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/openapi.json").status_code == 404


def test_password_hash_is_argon2id():
    hashed = hash_password("cok-gizli-parola")
    assert hashed.startswith("$argon2id$")
    assert "cok-gizli-parola" not in hashed
    assert verify_password(hashed, "cok-gizli-parola")
    assert not verify_password(hashed, "yanlis-parola")
    assert not verify_password("not-a-hash", "whatever")


def test_create_admin(db):
    user = create_admin(db, "  Admin@Example.COM ", "Ayşe Yılmaz", "uzun-bir-parola")
    assert user.id is not None
    assert user.email == "admin@example.com"
    assert user.role == UserRole.ADMIN
    assert user.status == UserStatus.ACTIVE
    assert verify_password(user.password_hash, "uzun-bir-parola")


def test_create_admin_rejects_short_password(db):
    with pytest.raises(CLIError):
        create_admin(db, "a@example.com", "Ad Soyad", "kisa")


def test_create_admin_rejects_duplicate_email(db):
    create_admin(db, "a@example.com", "Ad Soyad", "uzun-bir-parola")
    with pytest.raises(CLIError):
        create_admin(db, "A@example.com", "Başka Biri", "uzun-bir-parola")


def test_download_code_is_unique(db):
    user = User(email="u@example.com", full_name="U", password_hash="x")
    doc = Document(
        title="T", course="MAT101", original_filename="a.pdf", original_path="o",
        master_pdf_path="m", page_count=1, sha256="0" * 64,
    )
    db.add_all([user, doc])
    db.commit()
    db.add(Download(code="DL-AAAAA-AAAAA", user=user, document=doc))
    db.commit()
    db.add(Download(code="DL-AAAAA-AAAAA", user=user, document=doc))
    with pytest.raises(IntegrityError):
        db.commit()


def test_invalid_status_rejected_by_database(db):
    from sqlalchemy import text

    with pytest.raises(IntegrityError):
        db.execute(text(
            "INSERT INTO users (email, full_name, password_hash, role, status, created_at) "
            "VALUES ('x@example.com', 'X', 'h', 'user', 'superuser', CURRENT_TIMESTAMP)"
        ))


def test_migrations_match_models():
    """Running all migrations must produce exactly the schema the models describe."""
    command.upgrade(Config("alembic.ini"), "head")
    with engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)
    assert diff == [], f"Models and migrations differ; run `alembic revision --autogenerate`: {diff}"
