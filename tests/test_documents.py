"""Upload, document list, watermarked download, download log."""

from datetime import timedelta

import pymupdf
import pytest
from sqlalchemy import select

import app.downloads as downloads_module
import app.routers.documents as documents_router
from app.codes import find_codes
from app.config import get_settings
from app.downloads import DOWNLOAD_LIMIT_PER_HOUR
from app.models import Document, Download, UserRole, UserStatus, utcnow
from tests.helpers import csrf_token, login, post


def sample_pdf(pages: int = 2) -> bytes:
    with pymupdf.open() as doc:
        for number in range(pages):
            doc.new_page().insert_text((72, 72), f"Lecture page {number + 1}")
        return doc.tobytes()


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    """Every test gets an empty storage directory."""
    directory = tmp_path / "storage"
    monkeypatch.setattr(get_settings(), "storage_dir", directory)
    return directory


@pytest.fixture
def admin(make_user):
    return make_user("admin@example.com", role=UserRole.ADMIN, full_name="Yönetici")


@pytest.fixture
def student(make_user):
    return make_user("ogrenci@example.com", full_name="Çağrı Şahin", student_no="111")


def stored_files(storage):
    return sorted(p for p in storage.rglob("*") if p.is_file())


def upload(client, data=None, filename="ders.pdf", **fields):
    token = csrf_token(client, "/upload")
    form = {"title": "Türev", "course": "MAT101", "description": "Hafta 1", "csrf_token": token}
    form.update(fields)
    content = sample_pdf() if data is None else data
    return client.post("/upload", data=form, files={"file": (filename, content)})


@pytest.fixture
def document(client, db, admin):
    login(client, admin.email)
    assert upload(client).status_code == 303
    post(client, "/logout")
    return db.scalars(select(Document)).one()


def all_downloads(db):
    db.expire_all()
    return db.scalars(select(Download).order_by(Download.id)).all()


# --- Upload ------------------------------------------------------------------


def test_upload_pdf(client, db, admin, storage):
    login(client, admin.email)
    original = sample_pdf(3)
    response = upload(client, original, filename="..\\..\\evil/Ders Notu.PDF")
    assert response.status_code == 303
    (doc,) = db.scalars(select(Document)).all()
    assert doc.page_count == 3
    assert doc.original_filename == "Ders Notu.PDF"  # display only, no directories
    assert doc.uploaded_by == admin.id
    assert doc.original_path.startswith("originals/") and "Ders" not in doc.original_path
    assert doc.master_pdf_path.startswith("masters/")
    assert (storage / doc.original_path).read_bytes() == original
    with pymupdf.open(storage / doc.master_pdf_path) as master:
        assert master.page_count == 3
        assert "Lecture page 1" in master[0].get_text()
    assert len(stored_files(storage)) == 2
    assert "Türev" in client.get("/admin/documents").text


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("virus.exe", b"MZ..."),
        ("fake.pdf", b"hello, not a pdf"),
        ("fake.docx", sample_pdf()),
        ("fake.docx", b"PK\x03\x04 broken zip"),
        ("fake.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512),
        ("broken.pdf", b"%PDF-1.7 broken"),
        ("empty.pdf", b""),
        ("noextension", sample_pdf()),
    ],
)
def test_upload_rejects_bad_files(client, db, admin, storage, filename, data):
    login(client, admin.email)
    response = upload(client, data, filename=filename)
    assert response.status_code == 400
    assert 'class="alert"' in response.text
    assert db.scalars(select(Document)).all() == []
    assert stored_files(storage) == []


def test_upload_rejects_encrypted_pdf(client, db, admin):
    with pymupdf.open() as doc:
        doc.new_page()
        data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    login(client, admin.email)
    assert upload(client, data).status_code == 400
    assert db.scalars(select(Document)).all() == []


@pytest.mark.parametrize("fields", [{"title": " "}, {"course": ""}, {"title": "x" * 256}])
def test_upload_requires_title_and_course(client, db, admin, fields):
    login(client, admin.email)
    assert upload(client, **fields).status_code == 400
    assert db.scalars(select(Document)).all() == []


def test_upload_size_limit(client, db, admin, monkeypatch):
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    login(client, admin.email)
    slightly_over = b"%PDF-" + b"0" * (1024 * 1024)
    response = upload(client, slightly_over)
    assert response.status_code == 400 and "en fazla 1 MB" in response.text
    far_over = b"%PDF-" + b"0" * (3 * 1024 * 1024)
    assert upload(client, far_over).status_code == 413
    assert db.scalars(select(Document)).all() == []


def test_large_bodies_are_refused_elsewhere(client):
    token = csrf_token(client)
    body = {"email": "a" * 200_000, "password": "x", "csrf_token": token}
    assert client.post("/login", data=body).status_code == 413

    def chunks():  # no Content-Length header
        for _ in range(100):
            yield b"a=" + b"x" * 2000 + b"&"

    response = client.post(
        "/login", content=chunks(), headers={"content-type": "application/x-www-form-urlencoded"}
    )
    assert response.status_code == 413


def test_conversion_failure_saves_nothing(client, db, admin, storage, monkeypatch):
    import app.library as library
    from app.converter import ConversionError

    def fail(_data, _extension):
        raise ConversionError("Dosya PDF'e dönüştürülemedi.")

    monkeypatch.setattr(library, "convert_to_pdf", fail)
    monkeypatch.setattr(library, "checked_extension", lambda *_: ".docx")
    monkeypatch.setattr(library, "check_no_external_content", lambda _data: None)
    login(client, admin.email)
    response = upload(client, b"whatever", filename="a.docx")
    assert response.status_code == 400
    assert "dönüştürülemedi" in response.text
    assert stored_files(storage) == []
    assert db.scalars(select(Document)).all() == []


def test_only_admin_manages_documents(client, db, student, document):
    login(client, student.email)
    assert client.get("/admin/documents").status_code == 403
    assert client.get("/admin/downloads").status_code == 403
    for action in ("deactivate", "activate"):
        assert post(client, f"/admin/documents/{document.id}/{action}").status_code == 403
    db.refresh(document)
    assert document.is_active


# --- List --------------------------------------------------------------------


def test_list_grouping_and_search(client, admin, student):
    login(client, admin.email)
    upload(client, title="İntegral Notları", course="MAT102")
    upload(client, title="Kinematik", course="FİZ101", description="Hareket")
    post(client, "/logout")
    login(client, student.email)

    page = client.get("/").text
    assert page.index(">FİZ 101 <span") < page.index(">MAT 102 <span")
    for query in ("integral", "İNTEGRAL", "mat102", "MAT 102"):
        result = client.get("/", params={"q": query}).text
        assert "İntegral Notları" in result and "Kinematik" not in result, query
    assert "Kinematik" in client.get("/", params={"q": "HAREKET"}).text
    assert "eşleşen not yok" in client.get("/", params={"q": "yokboyle"}).text


def test_same_course_spelled_differently_is_one_group(client, db, admin, student):
    login(client, admin.email)
    for title, course in (("Hafta 1", "CENG 383"), ("Hafta 2", "CENG383"), ("Hafta 3", "ceng-383"),
                          ("Ödev", "CENG 383 Veri Yapıları"), ("Başka", "CENG 384")):
        assert upload(client, data=sample_pdf(1 + len(title)), title=title, course=course).status_code == 303
    post(client, "/logout")
    login(client, student.email)
    page = client.get("/").text
    assert page.count(">CENG 383 <span") == 1 and ">CENG 383 <span class=\"count\">4<" in page
    assert ">CENG 384 <span" in page
    assert {d.course for d in db.scalars(select(Document))} == {
        "CENG 383", "CENG 383 Veri Yapıları", "CENG 384"
    }
    only = client.get("/", params={"course": "ceng383"}).text
    assert "Hafta 2" in only and "Ödev" in only and "Başka" not in only
    assert "Hafta 1" in client.get("/", params={"q": "ceng383"}).text


def test_list_pages(client, db, admin, student, monkeypatch):
    monkeypatch.setattr(documents_router, "PAGE_SIZE", 2)
    login(client, admin.email)
    for number in range(5):
        upload(client, data=sample_pdf(number + 1), title=f"Not {number}")
    post(client, "/logout")
    login(client, student.email)
    first = client.get("/").text
    assert "Sayfa 1 / 3" in first and first.count("PDF indir") == 2
    assert client.get("/?page=3").text.count("PDF indir") == 1
    assert client.get("/?page=99").status_code == 200


def test_deactivated_document_is_hidden_and_not_downloadable(client, db, admin, student, document):
    login(client, admin.email)
    assert post(client, f"/admin/documents/{document.id}/deactivate").status_code == 303
    assert client.get(f"/documents/{document.id}/download").status_code == 404
    post(client, "/logout")
    login(client, student.email)
    assert "Türev" not in client.get("/").text
    assert client.get(f"/documents/{document.id}/download").status_code == 404
    assert all_downloads(db) == []


# --- Download ----------------------------------------------------------------


def test_download_is_watermarked_and_logged(client, db, student, document, storage):
    login(client, student.email)
    before = stored_files(storage)
    response = client.get(
        f"/documents/{document.id}/download", headers={"user-agent": "Deneme/1.0"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert "filename*=UTF-8''T%C3%BCrev.pdf" in disposition
    assert response.headers["cache-control"] == "no-store"

    (record,) = all_downloads(db)
    assert (record.user_id, record.document_id) == (student.id, document.id)
    assert record.user_agent == "Deneme/1.0"
    assert record.ip_address
    with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
        assert pdf.metadata["keywords"] == record.code
        for page in pdf:
            assert record.code in page.get_text()
            assert "Çağrı Şahin" in page.get_text()
    # The personalised file is not stored and the master stays clean.
    assert stored_files(storage) == before
    assert not find_codes(pymupdf.open(storage / document.master_pdf_path)[0].get_text())


def test_download_log_uses_the_configured_ip_header(
    client, db, student, document, monkeypatch
):
    monkeypatch.setattr(get_settings(), "client_ip_header", "CF-Connecting-IP")
    login(client, student.email)
    url = f"/documents/{document.id}/download"
    assert client.get(url, headers={"cf-connecting-ip": "203.0.113.7"}).status_code == 200
    assert all_downloads(db)[0].ip_address == "203.0.113.7"


def test_each_download_and_user_gets_a_different_code(client, db, make_user, student, document):
    other = make_user("diger@example.com", full_name="Diğer Kişi", student_no="222")
    codes = []
    for user in (student, student, other):
        login(client, user.email)
        response = client.get(f"/documents/{document.id}/download")
        with pymupdf.open(stream=response.content, filetype="pdf") as pdf:
            codes.append(pdf.metadata["keywords"])
        post(client, "/logout")
    assert len(set(codes)) == 3
    assert [d.code for d in all_downloads(db)] == codes
    assert [d.user_id for d in all_downloads(db)] == [student.id, student.id, other.id]


@pytest.mark.parametrize("status", [None, UserStatus.PENDING, UserStatus.BLOCKED])
def test_unauthorized_users_cannot_download(client, db, student, document, status):
    if status:
        login(client, student.email)
        student.status = status
        db.commit()
    response = client.get(f"/documents/{document.id}/download")
    assert response.status_code == (403 if status else 303)
    assert response.headers.get("content-type") != "application/pdf"
    assert all_downloads(db) == []


def test_code_collision_is_retried(client, db, student, document, monkeypatch):
    codes = iter(["DL-AAAAA-AAAAA", "DL-AAAAA-AAAAA", "DL-BBBBB-BBBBB"])
    monkeypatch.setattr(downloads_module, "generate_code", lambda: next(codes))
    login(client, student.email)
    for _ in range(2):
        assert client.get(f"/documents/{document.id}/download").status_code == 200
    assert [d.code for d in all_downloads(db)] == ["DL-AAAAA-AAAAA", "DL-BBBBB-BBBBB"]


def test_failed_watermark_leaves_no_record(client, db, student, document, monkeypatch):
    def boom(*_args):
        raise RuntimeError("secret internal detail")

    monkeypatch.setattr(documents_router, "watermark_pdf", boom)
    login(client, student.email)
    response = client.get(f"/documents/{document.id}/download")
    assert response.status_code == 500
    assert "secret internal detail" not in response.text
    assert all_downloads(db) == []


def test_missing_master_file(client, db, student, document, storage):
    (storage / document.master_pdf_path).unlink()
    login(client, student.email)
    response = client.get(f"/documents/{document.id}/download")
    assert response.status_code == 500
    assert "masters" not in response.text
    assert all_downloads(db) == []


def add_records(db, user, document, count, age):
    for number in range(count):
        db.add(
            Download(
                code=f"DL-{number:05}-{int(age.total_seconds()):05}"[:14],
                user_id=user.id,
                document_id=document.id,
                created_at=utcnow() - age,
            )
        )
    db.commit()


def test_hourly_limit_and_admin_flag(client, db, admin, student, make_user, document):
    other = make_user("diger@example.com", student_no="222")
    add_records(db, student, document, DOWNLOAD_LIMIT_PER_HOUR - 1, timedelta(minutes=10))
    login(client, student.email)
    url = f"/documents/{document.id}/download"
    assert client.get(url).status_code == 200
    assert client.get(url).status_code == 429
    assert len(all_downloads(db)) == DOWNLOAD_LIMIT_PER_HOUR
    post(client, "/logout")
    login(client, other.email)
    assert client.get(url).status_code == 200  # the limit is per user
    post(client, "/logout")

    login(client, admin.email)
    log = client.get("/admin/downloads").text
    assert "Toplu indirme uyarısı" in log
    warning = log.split("Toplu indirme uyarısı")[1].split("</div>")[0]
    assert student.email in warning and other.email not in warning
    assert "Toplu indirme" in client.get("/admin/users").text


def test_old_downloads_do_not_count(client, db, admin, student, document):
    add_records(db, student, document, DOWNLOAD_LIMIT_PER_HOUR, timedelta(days=8))
    login(client, student.email)
    assert client.get(f"/documents/{document.id}/download").status_code == 200
    post(client, "/logout")
    login(client, admin.email)
    assert "Toplu indirme" not in client.get("/admin/downloads").text


def test_download_log_filters_and_pages(client, db, admin, student, make_user, document):
    other = make_user("diger@example.com", student_no="222")
    add_records(db, student, document, 105, timedelta(days=30))
    db.add(Download(code="DL-ZZZZZ-ZZZZZ", user_id=other.id, document_id=document.id))
    db.commit()
    login(client, admin.email)
    everything = client.get("/admin/downloads?user_id=&document_id=")
    assert "106 kayıt" in everything.text and "Sayfa 1 / 2" in everything.text
    assert "DL-ZZZZZ-ZZZZZ" in everything.text
    assert "DL-ZZZZZ-ZZZZZ" not in client.get("/admin/downloads?page=2").text
    filtered = client.get(f"/admin/downloads?user_id={other.id}&document_id={document.id}").text
    assert "1 kayıt" in filtered
    assert "0 kayıt" in client.get("/admin/downloads?document_id=999").text
    assert client.get("/admin/downloads?user_id=abc&page=-4").status_code == 200
