"""Retention period, cross-site download protection and the source code link."""

import time
from datetime import timedelta

import pymupdf
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import app.retention as retention
from app.cli import main
from app.config import get_settings
from app.models import Document, Download, User, UserSession, utcnow
from app.retention import purge_expired
from tests.helpers import login


@pytest.fixture
def document(db, tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    (storage / "masters").mkdir(parents=True)
    with pymupdf.open() as pdf:
        pdf.new_page()
        (storage / "masters" / "m.pdf").write_bytes(pdf.tobytes())
    monkeypatch.setattr(get_settings(), "storage_dir", storage)
    doc = Document(
        title="T", course="C", original_filename="a.pdf", original_path="originals/a.pdf",
        master_pdf_path="masters/m.pdf", page_count=1, sha256="0" * 64,
    )
    db.add(doc)
    db.commit()
    return doc


def add_download(db, user, document, code, days_old):
    db.add(
        Download(
            code=code, user_id=user.id, document_id=document.id,
            created_at=utcnow() - timedelta(days=days_old),
        )
    )
    db.commit()


def codes(db):
    db.expire_all()
    return sorted(db.scalars(select(Download.code)))


# --- Retention ---------------------------------------------------------------


def test_purge_deletes_only_expired_records(db, make_user, document):
    user = make_user()
    add_download(db, user, document, "DL-00000-00001", days_old=0)
    add_download(db, user, document, "DL-00000-00002", days_old=59)
    add_download(db, user, document, "DL-00000-00003", days_old=61)
    add_download(db, user, document, "DL-00000-00004", days_old=400)
    now = utcnow()
    for number, expires in enumerate((now - timedelta(seconds=1), now + timedelta(days=1))):
        db.add(UserSession(token_hash=f"{number:064}", user_id=user.id, expires_at=expires))
    db.commit()

    result = purge_expired(db)
    assert (result.downloads, result.sessions) == (2, 1)
    assert codes(db) == ["DL-00000-00001", "DL-00000-00002"]
    assert len(db.scalars(select(UserSession)).all()) == 1
    # Accounts and documents are never removed.
    assert db.scalars(select(User)).all() and db.scalars(select(Document)).all()
    assert purge_expired(db).downloads == 0


def test_retention_period_is_configurable(db, make_user, document, monkeypatch):
    add_download(db, make_user(), document, "DL-00000-00001", days_old=10)
    monkeypatch.setattr(get_settings(), "retention_days", 7)
    assert purge_expired(db).downloads == 1


def test_purge_command(db, make_user, document, monkeypatch, capsys):
    import app.cli as cli

    add_download(db, make_user(), document, "DL-00000-00001", days_old=90)
    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(bind=db.get_bind()))
    assert main(["purge"]) == 0
    assert "Silinen indirme kaydı: 1" in capsys.readouterr().out
    assert codes(db) == []


def test_server_purges_at_startup(db, make_user, document, monkeypatch, request):
    add_download(db, make_user(), document, "DL-00000-00001", days_old=90)
    monkeypatch.setattr(retention, "SessionLocal", sessionmaker(bind=db.get_bind()))
    request.getfixturevalue("client")  # starting the app starts the purge task
    for _ in range(100):
        if not codes(db):
            break
        time.sleep(0.02)
    assert codes(db) == []


def test_purge_loop_survives_a_failure(monkeypatch):
    import asyncio

    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        raise asyncio.CancelledError  # ends the test after the retry

    monkeypatch.setattr(retention, "_purge_once", flaky)
    monkeypatch.setattr(retention, "PURGE_INTERVAL_SECONDS", 0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(retention.purge_periodically())
    assert len(calls) == 2


def test_notice_states_the_retention_period(client):
    text = client.get("/kvkk").text
    assert "60 gün" in text and "otomatik olarak silinir" in text


# --- Cross-site downloads ----------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"sec-fetch-site": "cross-site", "referer": "https://testserver/"},
        {"referer": "https://kotu.example.com/sayfa"},
        {"referer": "https://testserver.kotu.example.com/"},
        {"referer": "https://kotu.example.com/?x=https://testserver/"},
    ],
)
def test_download_from_another_site_is_refused(client, db, make_user, document, headers):
    make_user()
    login(client, "ogrenci@example.com")
    response = client.get(f"/documents/{document.id}/download", headers=headers)
    assert response.status_code == 403
    assert "başka bir siteden" in response.text
    assert codes(db) == []  # nothing recorded, no quota used


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"sec-fetch-site": "same-origin"},
        {"sec-fetch-site": "none"},
        {"referer": "https://testserver/?q=mat"},
    ],
)
def test_download_from_own_pages_works(client, db, make_user, document, headers):
    make_user()
    login(client, "ogrenci@example.com")
    response = client.get(f"/documents/{document.id}/download", headers=headers)
    assert response.status_code == 200
    assert len(codes(db)) == 1


# --- Source code link --------------------------------------------------------


def test_source_code_link_is_offered_to_everyone(client):
    for path in ("/login", "/kvkk", "/yok"):
        text = client.get(path).text
        assert get_settings().source_code_url in text and "AGPL-3.0" in text
