"""Leak investigation: the module, the admin page and the full end-to-end trace."""

from dataclasses import dataclass
from datetime import UTC, datetime

import pymupdf
import pytest
from sqlalchemy import select

from app.codes import normalize_code
from app.config import get_settings
from app.investigate import analyze_pdf
from app.models import Download, UserRole
from app.watermark import WatermarkError, watermark_pdf
from tests.helpers import csrf_token, login, post

CODE = "DL-7K3QX-9ZD2M"


@dataclass
class Person:
    full_name: str = "Çağrı Şahin"
    student_no: str | None = "111"


def master_pdf(pages=3) -> bytes:
    with pymupdf.open() as doc:
        for number in range(pages):
            doc.new_page().insert_text((72, 100), f"Lecture page {number + 1}")
        return doc.tobytes()


def marked_pdf() -> bytes:
    return watermark_pdf(master_pdf(), Person(), CODE, datetime(2026, 3, 1, tzinfo=UTC))


def edited(data: bytes, change) -> bytes:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        change(doc)
        return doc.tobytes(garbage=4, deflate=True)


def strip_metadata(doc):
    doc.set_metadata({})
    doc.del_xml_metadata()


def remove_all_codes_but_keep_name(data: bytes, code: str = CODE) -> bytes:
    """Strip metadata and redact every copy of the code from the page text."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        strip_metadata(doc)
        for page in doc:
            for area in page.search_for(code):
                page.add_redact_annot(area)
            page.apply_redactions()
        return doc.tobytes(garbage=4, deflate=True)


def rasterized(data: bytes) -> bytes:
    """What a scan or screenshot looks like: pictures of the pages, no text."""
    with pymupdf.open(stream=data, filetype="pdf") as source, pymupdf.open() as target:
        for page in source:
            copy = target.new_page(width=page.rect.width, height=page.rect.height)
            copy.insert_image(copy.rect, pixmap=page.get_pixmap(dpi=50))
        return target.tobytes()


# --- Module ------------------------------------------------------------------


def test_finds_code_everywhere():
    report = analyze_pdf(marked_pdf())
    (found,) = report.codes
    assert (found.code, found.in_metadata, found.in_xmp) == (CODE, True, True)
    assert found.pages == [1, 2, 3]


def test_end_to_end_trace_survives_metadata_removal():
    clean = edited(marked_pdf(), strip_metadata)
    with pymupdf.open(stream=clean, filetype="pdf") as doc:
        assert CODE not in str(doc.metadata) and not doc.get_xml_metadata()
    (found,) = analyze_pdf(clean).codes
    assert found.code == CODE
    assert not found.in_metadata and not found.in_xmp
    assert found.pages == [1, 2, 3]


def test_code_in_metadata_only():
    def keep_only_metadata(doc):
        for page in doc:
            for area in page.search_for(CODE):
                page.add_redact_annot(area)
            page.apply_redactions()

    (found,) = analyze_pdf(edited(marked_pdf(), keep_only_metadata)).codes
    assert found.in_metadata and not found.pages


def test_single_extracted_page_still_traces():
    def one_page(doc):
        strip_metadata(doc)
        doc.select([1])

    (found,) = analyze_pdf(edited(marked_pdf(), one_page)).codes
    assert found.pages == [1]


def test_cropping_the_edges_does_not_remove_the_trace():
    def crop(doc):
        strip_metadata(doc)
        for page in doc:
            page.set_cropbox(pymupdf.Rect(100, 150, 400, 600))

    (found,) = analyze_pdf(edited(marked_pdf(), crop)).codes
    assert found.code == CODE and found.pages == [1, 2, 3]


@pytest.mark.parametrize("rotation", [0, 90])
def test_cropped_page_with_offset_media_box(rotation):
    def crop(doc):
        strip_metadata(doc)
        for page in doc:
            page.set_mediabox(pymupdf.Rect(-20, -30, 595, 842))
            page.set_cropbox(pymupdf.Rect(150, 200, 350, 500))
            page.set_rotation(rotation)

    (found,) = analyze_pdf(edited(marked_pdf(), crop)).codes
    assert found.pages == [1, 2, 3]


def test_without_code_the_visible_name_is_reported():
    report = analyze_pdf(remove_all_codes_but_keep_name(marked_pdf()))
    assert report.codes == []
    assert any("Çağrı Şahin" in line for _, line in report.relevant_lines)
    assert "Lecture page 1" in report.previews[0][1]


def test_rasterized_file_has_no_text():
    report = analyze_pdf(edited(rasterized(marked_pdf()), strip_metadata))
    assert report.codes == [] and not report.has_text


def test_unreadable_input():
    with pytest.raises(WatermarkError):
        analyze_pdf(b"not a pdf")


@pytest.mark.parametrize(
    "typed",
    [CODE, " dl-7k3qx-9zd2m ", "7K3QX9ZD2M", "DL 7K3QX 9ZD2M", "dl7k3qx9zd2m"],
)
def test_normalize_code(typed):
    assert normalize_code(typed) == CODE


def test_normalize_code_lookalikes_and_garbage():
    assert normalize_code("DL-OIL00-00000") == "DL-01100-00000"
    for value in ("", "DL-123", "DL-UUUUU-UUUUU", "7K3QX9ZD2MM", "merhaba"):
        assert normalize_code(value) is None, value


# --- Admin page --------------------------------------------------------------


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_dir", tmp_path / "storage")


@pytest.fixture
def admin(make_user):
    return make_user("admin@example.com", role=UserRole.ADMIN, full_name="Yönetici")


def send_file(client, data, name="sizan.pdf"):
    token = csrf_token(client, "/admin/investigate")
    return client.post(
        "/admin/investigate", data={"csrf_token": token}, files={"file": (name, data)}
    )


@pytest.fixture
def leaked(client, db, admin, make_user):
    """The real path: admin uploads, student downloads. Returns (file, record)."""
    make_user("sizdiran@example.com", full_name="Çağrı Şahin", student_no="111")
    make_user("masum@example.com", full_name="Masum Kişi", student_no="222")
    login(client, admin.email)
    token = csrf_token(client, "/upload")
    client.post(
        "/upload",
        data={"title": "Gizli Ders", "course": "MAT101", "csrf_token": token},
        files={"file": ("a.pdf", master_pdf())},
    )
    post(client, "/logout")
    files = {}
    for email in ("masum@example.com", "sizdiran@example.com"):
        login(client, email)
        files[email] = client.get("/documents/1/download").content
        post(client, "/logout")
    login(client, admin.email)
    record = db.scalars(select(Download).order_by(Download.id.desc())).first()
    return files["sizdiran@example.com"], record


@pytest.mark.parametrize("strip", [False, True], ids=["as-is", "metadata-removed"])
def test_uploaded_leak_identifies_the_downloader(client, leaked, strip):
    data, record = leaked
    if strip:
        data = edited(data, strip_metadata)
    page = send_file(client, data)
    assert page.status_code == 200
    assert record.code in page.text
    assert "sizdiran@example.com" in page.text and "Gizli Ders" in page.text
    assert "masum@example.com" not in page.text


def test_manual_code_lookup(client, leaked):
    _, record = leaked
    page = post(client, "/admin/investigate", {"code": record.code.lower()})
    assert page.status_code == 200
    assert "sizdiran@example.com" in page.text and "testclient" in page.text
    assert "masum@example.com" not in page.text


def test_unknown_and_invalid_codes(client, admin):
    login(client, admin.email)
    unknown = post(client, "/admin/investigate", {"code": "DL-00000-00000"})
    assert unknown.status_code == 200 and "kayıtlarda yok" in unknown.text
    for value in ("abc", ""):
        assert post(client, "/admin/investigate", {"code": value}).status_code == 400


def test_page_without_code_shows_text_and_escapes_it(client, admin):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), "<script>alert(1)</script> · 01.03.2026")
        data = doc.tobytes()
    login(client, admin.email)
    page = send_file(client, data, name="<img src=x>.pdf")
    assert "indirme kodu bulunamadı" in page.text
    assert "Filigrana benzeyen satırlar" in page.text
    assert "<script>alert(1)</script>" not in page.text and "<img src=x>" not in page.text
    assert "&lt;script&gt;" in page.text


def test_bad_uploads(client, admin, monkeypatch):
    login(client, admin.email)
    assert send_file(client, b"not a pdf").status_code == 400
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    assert send_file(client, b"%PDF-" + b"0" * (1024 * 1024)).status_code == 400


def test_upload_larger_than_form_limit_is_accepted(client, admin):
    login(client, admin.email)
    padded = marked_pdf() + b"\n%" + b"0" * 200_000
    assert send_file(client, padded).status_code == 200


def test_only_admin_can_investigate(client, make_user):
    assert client.get("/admin/investigate").headers["location"] == "/login?next=%2Fadmin%2Finvestigate"
    make_user()
    login(client, "ogrenci@example.com")
    assert client.get("/admin/investigate").status_code == 403
    assert post(client, "/admin/investigate", {"code": CODE}).status_code == 403


# --- OCR, images and leads without a code --------------------------------------

from app import investigate as investigate_module  # noqa: E402
from app.investigate import find_codes_loose  # noqa: E402

needs_ocr = pytest.mark.skipif(
    investigate_module._ocr_language("eng") is None, reason="Tesseract not installed"
)


def screenshot(data: bytes, dpi: int = 110) -> bytes:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return doc[0].get_pixmap(dpi=dpi).tobytes("png")


def test_find_codes_loose():
    assert find_codes_loose("yasaktir. dl-7k3qx-9zd2m") == [CODE]
    assert find_codes_loose("DL 7K3QX - 9ZD2M and DL-7K3QX-9ZD2M") == [CODE]
    assert find_codes_loose("DL-7K3OX-9ZD2M") == ["DL-7K30X-9ZD2M"]  # O read as 0
    assert find_codes_loose("DLL nothing here") == []


@needs_ocr
def test_screenshot_is_read_with_ocr():
    report = analyze_pdf(screenshot(marked_pdf()), ".png", "tur+eng")
    assert report.is_image and report.ocr_pages == [1]
    assert CODE in [f.code for f in report.codes]


@needs_ocr
def test_rasterized_pdf_is_read_with_ocr():
    report = analyze_pdf(edited(rasterized_at(marked_pdf(), 150), strip_metadata), ".pdf", "eng")
    assert report.ocr_pages and CODE in [f.code for f in report.codes]


def rasterized_at(data: bytes, dpi: int) -> bytes:
    with pymupdf.open(stream=data, filetype="pdf") as source, pymupdf.open() as target:
        for page in source:
            copy = target.new_page(width=page.rect.width, height=page.rect.height)
            copy.insert_image(copy.rect, pixmap=page.get_pixmap(dpi=dpi))
        return target.tobytes()


def test_without_ocr_the_page_says_so(client, admin, monkeypatch):
    monkeypatch.setattr(investigate_module, "_ocr_language", lambda wanted: None)
    login(client, admin.email)
    page = send_file(client, screenshot(marked_pdf(), 50), name="ekran.png")
    assert page.status_code == 200 and "Tesseract) kurulu değil" in page.text


@needs_ocr
def test_uploaded_screenshot_identifies_the_downloader(client, leaked):
    data, record = leaked
    page = send_file(client, screenshot(data, 150), name="ekran.png")
    assert page.status_code == 200
    # Found exactly or, after a misread letter, as a close match.
    assert record.code in page.text and "Çağrı Şahin" in page.text


def test_misread_code_suggests_close_records(client, leaked, monkeypatch):
    data, record = leaked
    misread = record.code[:-1] + ("0" if record.code[-1] != "0" else "1")
    fake = investigate_module.Report(
        page_count=1, scanned_pages=1, codes=[investigate_module.FoundCode(misread, pages=[1])],
        has_text=True, relevant_lines=[], previews=[], is_image=True, ocr_pages=[1],
    )
    monkeypatch.setattr("app.routers.admin.analyze_pdf", lambda *args: fake)
    page = send_file(client, screenshot(data, 50), name="ekran.png")
    assert "Benzer kayıtlı kodlar" in page.text and record.code in page.text
    assert "masum@example.com" not in page.text


def test_name_in_watermark_is_suggested_when_code_is_gone(client, leaked):
    # A fixed code (not the random one of `leaked`), so the redacted areas are always the same.
    page = send_file(client, remove_all_codes_but_keep_name(marked_pdf()))
    assert "Filigran satırlarında geçen hesaplar" in page.text
    section = page.text.split("Filigran satırlarında geçen hesaplar")[1].split("</section>")[0]
    assert "Çağrı Şahin" in section and "Masum Kişi" not in section


def test_unsupported_investigation_file_type(client, admin):
    login(client, admin.email)
    assert send_file(client, b"x", name="a.docx").status_code == 400


def test_investigations_are_audited(client, db, leaked):
    from app.models import AuditEvent

    data, record = leaked
    send_file(client, data)
    db.expire_all()
    event = db.scalars(select(AuditEvent)).one()
    assert event.action == "investigate.file" and record.code in event.detail
