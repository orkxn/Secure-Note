"""Uploads by students: rules, uploader name, own notes, and protection against bad files."""

import io
import zipfile
from datetime import timedelta

import pymupdf
import pytest
from sqlalchemy import select

import app.library as library
from app.config import get_settings
from app.converter import ConversionError, check_no_external_content
from app.library import USER_UPLOADS_PER_DAY
from app.models import Document, UserRole, UserStatus, utcnow
from app.watermark import sanitize_pdf, watermark_pdf
from tests.helpers import csrf_token, login, post
from tests.test_converter import sample_docx


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    directory = tmp_path / "storage"
    monkeypatch.setattr(get_settings(), "storage_dir", directory)
    return directory


@pytest.fixture
def student(make_user):
    return make_user("ogrenci@example.com", full_name="İpek Yıldız", student_no="111")


@pytest.fixture
def admin(make_user):
    return make_user("admin@example.com", role=UserRole.ADMIN, full_name="Yönetici")


def pdf(text="Not") -> bytes:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), text)
        return doc.tobytes()


def upload(client, data=None, filename="not.pdf", **fields):
    token = csrf_token(client, "/upload")
    form = {"title": "Türev", "course": "MAT101", "csrf_token": token, **fields}
    content = pdf() if data is None else data
    return client.post("/upload", data=form, files={"file": (filename, content)})


def documents(db):
    db.expire_all()
    return db.scalars(select(Document).order_by(Document.id)).all()


# --- Who may upload ----------------------------------------------------------


def test_active_student_upload_is_published_immediately(client, db, student, make_user):
    login(client, student.email)
    response = upload(client)
    assert response.headers["location"] == "/my-notes?saved=1"
    (doc,) = documents(db)
    assert doc.uploaded_by == student.id and doc.is_active and not doc.show_uploader

    other = make_user("diger@example.com", student_no="222")
    post(client, "/logout")
    login(client, other.email)
    assert "Türev" in client.get("/").text
    assert client.get(f"/documents/{doc.id}/download").status_code == 200


@pytest.mark.parametrize("status", [None, UserStatus.PENDING, UserStatus.BLOCKED])
def test_others_cannot_upload(client, db, student, status):
    if status:
        login(client, student.email)
        student.status = status
        db.commit()
    token = csrf_token(client, "/login") if status is None else None
    if status is None:
        response = client.post(
            "/upload", data={"title": "t", "course": "c", "csrf_token": token},
            files={"file": ("a.pdf", pdf())},
        )
        assert response.headers["location"] == "/login"
    else:
        assert client.get("/upload").status_code == 403
        assert client.get("/my-notes").status_code == 403
    assert documents(db) == []


def test_upload_requires_csrf(client, db, student):
    login(client, student.email)
    response = client.post(
        "/upload", data={"title": "t", "course": "c"}, files={"file": ("a.pdf", pdf())}
    )
    assert response.status_code == 403
    assert documents(db) == []


def test_injected_fields_are_ignored(client, db, student, admin):
    login(client, student.email)
    upload(client, uploaded_by=str(admin.id), is_active="0")
    (doc,) = documents(db)
    assert doc.uploaded_by == student.id and doc.is_active


# --- Uploader name -----------------------------------------------------------


@pytest.mark.parametrize("show", [False, True])
def test_name_is_shown_only_if_chosen(client, db, student, make_user, show):
    login(client, student.email)
    upload(client, **({"show_name": "1"} if show else {}))
    post(client, "/logout")
    other = make_user("diger@example.com", full_name="Diğer Kişi", student_no="222")
    login(client, other.email)
    page = client.get("/").text
    assert ("İpek Yıldız" in page) is show
    assert student.email not in page


def test_admin_always_sees_uploader(client, student, admin):
    login(client, student.email)
    upload(client)
    post(client, "/logout")
    login(client, admin.email)
    page = client.get("/admin/documents").text
    assert "İpek Yıldız" in page and student.email in page


# --- Own notes ---------------------------------------------------------------


def test_my_notes_shows_only_own_with_status(client, db, student, admin, make_user):
    login(client, student.email)
    upload(client, title="Benim Notum")
    post(client, "/logout")
    other = make_user("diger@example.com", student_no="222")
    login(client, other.email)
    upload(client, pdf("başka"), title="Başkasının Notu")
    page = client.get("/my-notes").text
    assert "Başkasının Notu" in page and "Benim Notum" not in page
    post(client, "/logout")

    login(client, admin.email)
    post(client, f"/admin/documents/{documents(db)[0].id}/deactivate")
    post(client, "/logout")
    login(client, student.email)
    page = client.get("/my-notes").text
    assert "Benim Notum" in page and "Yönetici kaldırdı" in page


def test_student_cannot_remove_or_restore_notes(client, db, student):
    login(client, student.email)
    upload(client)
    (doc,) = documents(db)
    for action in ("deactivate", "activate"):
        assert post(client, f"/admin/documents/{doc.id}/{action}").status_code == 403
    assert documents(db)[0].is_active


# --- Rules for students ------------------------------------------------------


def test_legacy_office_formats_are_admin_only(client, db, student):
    login(client, student.email)
    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 100 + "WordDocument".encode("utf-16-le")
    response = upload(client, ole, filename="eski.doc")
    assert response.status_code == 400 and "yalnızca yönetici" in response.text
    assert documents(db) == []


def test_duplicate_file_is_refused_even_after_removal(client, db, student, admin):
    data = pdf("aynı dosya")
    login(client, student.email)
    assert upload(client, data).status_code == 303
    assert "daha önce yüklenmiş" in upload(client, data).text
    post(client, "/logout")
    login(client, admin.email)
    post(client, f"/admin/documents/{documents(db)[0].id}/deactivate")
    post(client, "/logout")
    login(client, student.email)
    assert upload(client, data).status_code == 400
    assert len(documents(db)) == 1


def test_daily_limit(client, db, student, admin):
    for number in range(USER_UPLOADS_PER_DAY):
        db.add(Document(
            title="t", course="c", original_filename="a.pdf", original_path="o",
            master_pdf_path="m", page_count=1, sha256=f"{number:064}", uploaded_by=student.id,
        ))
    db.commit()
    login(client, student.email)
    assert "en fazla" in upload(client).text
    assert len(documents(db)) == USER_UPLOADS_PER_DAY
    for doc in documents(db):
        doc.created_at = utcnow() - timedelta(days=1, minutes=1)
    db.commit()
    assert upload(client).status_code == 303


def test_admin_is_not_limited(client, db, admin):
    login(client, admin.email)
    data = pdf()
    assert upload(client, data).status_code == 303
    assert upload(client, data).status_code == 303


def test_failed_attempts_are_rate_limited(client, student):
    login(client, student.email)
    for _ in range(20):
        assert upload(client, b"%PDF-broken").status_code == 400
    assert upload(client).status_code == 429


def test_busy_server_gives_clear_message(client, db, student, monkeypatch):
    monkeypatch.setattr(library, "_SLOT_WAIT_SECONDS", 0.05)
    slots = library._PROCESSING_SLOTS
    taken = [slots.acquire(timeout=1) for _ in range(2)]
    try:
        login(client, student.email)
        assert "başka dosyaları işliyor" in upload(client).text
    finally:
        for _ in taken:
            slots.release()
    assert upload(client).status_code == 303


# --- Dangerous content -------------------------------------------------------


def test_downloaded_copy_cannot_be_uploaded_again(client, db, student, admin):
    marked = watermark_pdf(pdf(), student, "DL-AAAAA-AAAAA", utcnow())
    for user in (student, admin):
        login(client, user.email)
        response = upload(client, marked)
        assert response.status_code == 400 and "indirme kodu içeriyor" in response.text
        post(client, "/logout")
    assert documents(db) == []


def active_pdf() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Görünür içerik")
        doc.embfile_add("zararli.exe", b"MZ...")
        for kind, extra, top in (
            (pymupdf.LINK_LAUNCH, {"file": "calc.exe"}, 100),
            (pymupdf.LINK_URI, {"uri": "file:///etc/passwd"}, 130),
            (pymupdf.LINK_URI, {"uri": "https://example.com/"}, 160),
        ):
            page.insert_link({"kind": kind, "from": pymupdf.Rect(72, top, 200, top + 20), **extra})
        script = doc.get_new_xref()
        doc.update_object(script, "<</S/JavaScript/JS(app.alert\\(1\\))>>")
        doc.xref_set_key(doc.pdf_catalog(), "OpenAction", f"{script} 0 R")
        doc.xref_set_key(page.xref, "AA", f"<</O {script} 0 R>>")
        return doc.tobytes()


def test_sanitize_removes_active_content_only():
    original = active_pdf()
    assert b"app.alert" in original
    cleaned = sanitize_pdf(original)
    with pymupdf.open(stream=cleaned, filetype="pdf") as doc:
        assert doc.embfile_count() == 0
        assert doc.xref_get_key(doc.pdf_catalog(), "OpenAction")[0] == "null"
        assert doc.xref_get_key(doc[0].xref, "AA")[0] == "null"
        assert [link.get("uri") for link in doc[0].get_links()] == ["https://example.com/"]
        assert "Görünür içerik" in doc[0].get_text()
    with pymupdf.open(stream=cleaned, filetype="pdf") as doc:
        everything = "".join(
            doc.xref_object(x) + (doc.xref_stream(x) or b"").decode("latin1")
            for x in range(1, doc.xref_length())
        )
    assert "app.alert" not in everything and "calc.exe" not in everything


def test_uploaded_pdf_is_stored_sanitized(client, db, student, storage):
    login(client, student.email)
    assert upload(client, active_pdf()).status_code == 303
    with pymupdf.open(storage / documents(db)[0].master_pdf_path) as master:
        assert master.embfile_count() == 0


def docx_with(relationship: str, extra: dict[str, bytes] | None = None) -> bytes:
    source = zipfile.ZipFile(io.BytesIO(sample_docx("x")))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        for name in source.namelist():
            target.writestr(name, source.read(name))
        target.writestr(
            "word/_rels/document.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{relationship}</Relationships>",
        )
        for name, content in (extra or {}).items():
            target.writestr(name, content)
    return buffer.getvalue()


_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def relationship(kind: str, target: str) -> str:
    return f'<Relationship Id="rId9" Type="{_TYPE}{kind}" Target="{target}" TargetMode="External"/>'


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("image", "file:///etc/passwd"),
        ("image", "http://127.0.0.1:8000/admin"),
        ("attachedTemplate", "https://kotu.example.com/t.dotm"),
        ("oleObject", "file:///app/storage/app.db"),
    ],
)
def test_office_files_with_external_content_are_refused(client, db, student, kind, target):
    login(client, student.email)
    response = upload(client, docx_with(relationship(kind, target)), filename="a.docx")
    assert response.status_code == 400 and "dışarıdan içerik" in response.text
    assert documents(db) == []


def test_hyperlinks_in_office_files_are_allowed():
    check_no_external_content(docx_with(relationship("hyperlink", "https://example.com/")))


@pytest.mark.parametrize(
    "data",
    [
        docx_with('<!DOCTYPE x [<!ENTITY a "b">]>'),
        docx_with("<broken"),
        b"PK\x03\x04 not really a zip",
    ],
    ids=["dtd", "bad-xml", "bad-zip"],
)
def test_suspicious_packages_are_refused(data):
    with pytest.raises(ConversionError):
        check_no_external_content(data)


def test_zip_bomb_is_refused(monkeypatch):
    import app.converter as converter

    monkeypatch.setattr(converter, "_MAX_UNPACKED_BYTES", 10_000)
    with pytest.raises(ConversionError):
        check_no_external_content(docx_with("", {"word/big.bin": b"0" * 20_000}))


# --- Editing and withdrawing own notes ---------------------------------------


def test_uploader_edits_texts_and_course_is_normalised(client, db, student, make_user):
    login(client, student.email)
    upload(client, title="Eski", course="mat101")
    (doc,) = documents(db)
    assert doc.course == "MAT 101"
    assert "Eski" in client.get(f"/documents/{doc.id}/edit").text
    response = post(
        client, f"/documents/{doc.id}/edit",
        {"title": "Yeni Başlık", "course": "ceng383", "description": "Açıklama", "show_name": "1"},
    )
    assert response.status_code == 303
    doc = documents(db)[0]
    assert (doc.title, doc.course, doc.course_key, doc.show_uploader) == (
        "Yeni Başlık", "CENG 383", "ceng383", True
    )
    assert "yeni başlik" in doc.search_text  # folded: ı and i are the same letter
    assert post(client, f"/documents/{doc.id}/edit", {"title": "", "course": "x"}).status_code == 400
    post(client, "/logout")

    other = make_user("diger@example.com", student_no="222")
    login(client, other.email)
    assert client.get(f"/documents/{doc.id}/edit").status_code == 404
    assert post(client, f"/documents/{doc.id}/edit", {"title": "x", "course": "y"}).status_code == 404
    assert post(client, f"/documents/{doc.id}/withdraw").status_code == 404


def test_admin_edits_but_does_not_change_name_visibility(client, db, student, admin):
    login(client, student.email)
    upload(client, show_name="1")
    (doc,) = documents(db)
    post(client, "/logout")
    login(client, admin.email)
    response = post(client, f"/documents/{doc.id}/edit", {"title": "Düzeltildi", "course": "MAT 101"})
    assert response.headers["location"] == "/admin/documents"
    doc = documents(db)[0]
    assert doc.title == "Düzeltildi" and doc.show_uploader


def test_withdraw_and_republish(client, db, student, admin):
    login(client, student.email)
    upload(client, title="Benim Notum")
    (doc,) = documents(db)
    assert post(client, f"/documents/{doc.id}/withdraw").status_code == 303
    doc = documents(db)[0]
    assert not doc.is_active and doc.withdrawn
    assert "Siz kaldırdınız" in client.get("/my-notes").text
    assert "Benim Notum" not in client.get("/").text
    assert post(client, f"/documents/{doc.id}/republish").status_code == 303
    assert documents(db)[0].is_active
    post(client, "/logout")

    # Removed by an admin: the uploader cannot bring it back.
    login(client, admin.email)
    post(client, f"/admin/documents/{doc.id}/deactivate")
    post(client, "/logout")
    login(client, student.email)
    assert post(client, f"/documents/{doc.id}/republish").status_code == 403
    assert not documents(db)[0].is_active


def test_upload_form_suggests_existing_courses(client, db, student):
    login(client, student.email)
    upload(client, course="ceng 383")
    assert '<option value="CENG 383">' in client.get("/upload").text
