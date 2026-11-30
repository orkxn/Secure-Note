"""Request limits, health check, SQLite settings, PDF worker processes, data migration."""

import time
from datetime import UTC, datetime

import pymupdf
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import get_settings
from app.db import build_engine
from app.models import UserRole
from app.pdfjobs import PdfPool, PdfWorkerError
from app.watermark import Person, WatermarkError, watermark_pdf
from tests.helpers import login

CODE = "DL-7K3QX-9ZD2M"


def small_pdf() -> bytes:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Ders")
        return doc.tobytes()


# --- Upload size for anonymous visitors --------------------------------------


@pytest.mark.parametrize("path", ["/upload", "/admin/investigate"])
@pytest.mark.parametrize("cookie", [None, "abc.def"], ids=["no-cookie", "forged-cookie"])
def test_anonymous_cannot_send_large_bodies(client, path, cookie):
    if cookie:
        client.cookies.set("session", cookie)
    body = b"%PDF-" + b"0" * (200 * 1024)
    response = client.post(path, files={"file": ("a.pdf", body)})
    assert response.status_code == 413


def test_logged_in_user_may_upload_large_files(client, make_user):
    make_user("admin@example.com", role=UserRole.ADMIN)
    login(client, "admin@example.com")
    body = b"%PDF-" + b"0" * (200 * 1024)
    # Past the size check (it fails later, at the CSRF token, not with 413).
    assert client.post("/upload", files={"file": ("a.pdf", body)}).status_code == 403


# --- Health check ------------------------------------------------------------


def test_health_check(client, monkeypatch, tmp_path):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(get_settings(), "storage_dir", storage)
    assert client.get("/healthz").json() == {"status": "ok"}
    monkeypatch.setattr(get_settings(), "storage_dir", tmp_path / "missing")
    response = client.get("/healthz")
    assert response.status_code == 503 and response.json() == {"status": "error"}


# --- SQLite --------------------------------------------------------------------


def test_sqlite_uses_write_ahead_log(tmp_path):
    engine = build_engine(f"sqlite:///{(tmp_path / 'wal.db').as_posix()}")
    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert connection.execute(text("PRAGMA busy_timeout")).scalar() == 10000
        assert connection.execute(text("PRAGMA foreign_keys")).scalar() == 1
    engine.dispose()


# --- Worker processes ------------------------------------------------------------


def test_pool_runs_in_worker_processes():
    pool = PdfPool("test", lambda: 1)
    try:
        when = datetime(2026, 3, 1, tzinfo=UTC)
        result = pool.run(watermark_pdf, small_pdf(), Person("Ada", "1"), CODE, when, timeout=60)
        with pymupdf.open(stream=result, filetype="pdf") as doc:
            assert CODE in doc[0].get_text()
        # Errors of the function arrive unchanged.
        with pytest.raises(WatermarkError):
            pool.run(watermark_pdf, b"not a pdf", Person("Ada", "1"), CODE, when, timeout=60)
        # A job that runs too long is ended, and the pool works again afterwards.
        started = time.monotonic()
        with pytest.raises(PdfWorkerError):
            pool.run(time.sleep, 30, timeout=1)
        assert time.monotonic() - started < 10
        assert pool.run(sum, [1, 2, 3], timeout=60) == 6
    finally:
        pool.shutdown()


def test_pool_size_zero_runs_inline():
    pool = PdfPool("inline", lambda: 0)
    assert pool.run(sum, [1, 2]) == 3


# --- Data migration ---------------------------------------------------------------


def test_migration_normalises_existing_courses(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'migrate.db').as_posix()}"
    monkeypatch.setattr(get_settings(), "database_url", url)
    config = Config("alembic.ini")
    command.upgrade(config, "dc8fee754192")
    engine = build_engine(url)
    with engine.begin() as connection:
        for number, course in enumerate(("ceng383", "CENG 383 Veri Yapıları", "Matematik"), 1):
            connection.execute(text(
                "INSERT INTO documents (title, description, course, original_filename, "
                "original_path, master_pdf_path, page_count, sha256, created_at, is_active, "
                "show_uploader) VALUES (:t, NULL, :c, 'a.pdf', 'o', 'm', 1, :h, "
                "CURRENT_TIMESTAMP, 1, 0)"
            ), {"t": f"Not {number}", "c": course, "h": str(number) * 64})
    command.upgrade(config, "head")
    with engine.connect() as connection:
        rows = connection.execute(
            text("SELECT course, course_key, search_text FROM documents ORDER BY id")
        ).all()
    engine.dispose()
    assert [(r[0], r[1]) for r in rows] == [
        ("CENG 383", "ceng383"),
        ("CENG 383 Veri Yapıları", "ceng383"),
        ("Matematik", "matematik"),
    ]
    assert "not 1" in rows[0][2] and "ceng383" in rows[0][2]
