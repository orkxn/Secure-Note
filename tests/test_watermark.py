"""watermark_pdf and codes, tested without the web application."""

from dataclasses import dataclass
from datetime import UTC, datetime

import pymupdf
import pytest

from app.cli import main
from app.codes import ALPHABET, find_codes, generate_code, is_valid_code
from app.watermark import HIDDEN_POSITIONS, WatermarkError, watermark_pdf

CODE = "DL-7K3QX-9ZD2M"
# 22:30 UTC is already the next day in Turkey.
WHEN = datetime(2026, 3, 14, 22, 30, tzinfo=UTC)
A4 = (595, 842)
SLIDE = (960, 540)
A3 = (842, 1191)


@dataclass
class Person:
    full_name: str = "Çağrı Işık Şöğüt İnönü"
    student_no: str | None = "20230001"


def make_pdf(*sizes, rotation=0, cropbox=None, **save_options) -> bytes:
    with pymupdf.open() as doc:
        for number, (width, height) in enumerate(sizes or (A4, A4, A4), start=1):
            page = doc.new_page(width=width, height=height)
            page.insert_text((72, 72), f"Original content {number}")
            if cropbox:
                page.set_cropbox(pymupdf.Rect(cropbox))
            page.set_rotation(rotation)
        doc.set_metadata({"title": "Ders 1", "keywords": "eski"})
        return doc.tobytes(**save_options)


def page_texts(data: bytes) -> list[str]:
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        return [page.get_text() for page in doc]


# --- codes -------------------------------------------------------------------


def test_code_format():
    assert len(ALPHABET) == 32
    assert not set("ILOU") & set(ALPHABET)
    codes = {generate_code() for _ in range(2000)}
    assert len(codes) == 2000
    assert all(is_valid_code(c) for c in codes)


def test_invalid_codes():
    for value in ("", "DL-AAAAA-AAAA", "DL-AAAAI-AAAAA", "dl-aaaaa-aaaaa", CODE + "X"):
        assert not is_valid_code(value), value


def test_find_codes_in_noisy_text():
    other = "DL-00000-ZZZZZ"
    assert find_codes(f"abc{CODE}{other}\nx {CODE} DL-12-34") == [CODE, other]


# --- watermark ---------------------------------------------------------------


def test_required_traces():
    master = make_pdf()
    result = watermark_pdf(master, Person(), CODE, WHEN)
    with pymupdf.open(stream=result, filetype="pdf") as doc:
        assert doc.page_count == 3
        assert doc.metadata["keywords"] == CODE
        assert doc.metadata["subject"] == CODE
        assert doc.metadata["title"] == "Ders 1"
        assert CODE in doc.get_xml_metadata()
        for number, page in enumerate(doc, start=1):
            text = page.get_text()
            assert f"Original content {number}" in text
            assert "Çağrı Işık Şöğüt İnönü · 20230001 · 15.03.2026" in text
            assert "için kişiye özel üretilmiştir. Paylaşılması yasaktır." in text
            # hidden copies plus the footer
            assert text.count(CODE) == len(HIDDEN_POSITIONS) + 1


def test_master_is_not_modified_and_marks_differ_per_download():
    master = make_pdf(A4)
    original = bytes(master)
    first = watermark_pdf(master, Person(), CODE, WHEN)
    second = watermark_pdf(master, Person(), "DL-00000-00001", WHEN)
    assert master == original
    assert find_codes(page_texts(first)[0]) == [CODE]
    assert find_codes(page_texts(second)[0]) == ["DL-00000-00001"]


def test_user_without_student_number():
    text = page_texts(watermark_pdf(make_pdf(A4), Person("Ada Admin", None), CODE, WHEN))[0]
    assert "Ada Admin · 15.03.2026" in text
    assert "None" not in text


def visible_spans(page):
    """Text spans with position and direction as the reader sees them (rotation applied)."""
    turn = page.rotation_matrix
    linear = pymupdf.Matrix(turn.a, turn.b, turn.c, turn.d, 0, 0)
    result = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            direction = tuple(pymupdf.Point(line["dir"]) * linear)
            for span in line["spans"]:
                span["bbox"] = tuple(pymupdf.Rect(span["bbox"]) * turn)
                result.append((span, direction))
    return result


@pytest.mark.parametrize(
    ("size", "copies"), [(A4, 1), ((842, 595), 1), (SLIDE, 3), (A3, 3), ((300, 400), 1)]
)
def test_diagonal_copies_by_page_size(size, copies):
    result = watermark_pdf(make_pdf(size), Person(), CODE, WHEN)
    with pymupdf.open(stream=result, filetype="pdf") as doc:
        diagonal = [d for s, d in visible_spans(doc[0]) if "20230001" in s["text"]]
    assert len(diagonal) == copies
    for dx, dy in diagonal:  # rising to the right at 45 degrees
        assert dx == pytest.approx(0.707, abs=0.01)
        assert dy == pytest.approx(-0.707, abs=0.01)


@pytest.mark.parametrize(
    "master",
    [
        make_pdf(A4, rotation=90),
        make_pdf(A4, rotation=180),
        make_pdf(A4, rotation=270),
        make_pdf(A4, cropbox=(50, 60, 500, 700)),
        make_pdf(A4, rotation=90, cropbox=(50, 60, 500, 700)),
        make_pdf((200, 150)),
    ],
    ids=["rot90", "rot180", "rot270", "cropped", "rot-cropped", "tiny"],
)
def test_marks_stay_visible_on_unusual_pages(master):
    person = Person("Abdurrahman Gazi Oğuzhan Karamehmetoğlu Yıldırımtürk")
    result = watermark_pdf(master, person, CODE, WHEN)
    with pymupdf.open(stream=master, filetype="pdf") as before:
        expected = before[0].rect  # what a viewer shows
    with pymupdf.open(stream=result, filetype="pdf") as doc:
        page = doc[0]
        assert page.rect.width == pytest.approx(expected.width, abs=0.1)
        assert page.rect.height == pytest.approx(expected.height, abs=0.1)
        with pymupdf.open(stream=master, filetype="pdf") as before:
            # Rotation and cropping stay as they were: nothing hidden becomes visible.
            assert page.rotation == before[0].rotation
            assert page.cropbox == before[0].cropbox
        spans = visible_spans(page)
        for span, _ in spans:
            if "20230001" in span["text"] or CODE in span["text"]:
                assert pymupdf.Rect(span["bbox"]) in page.rect + (-1, -1, 1, 1), span["text"]
        footer, direction = next((s, d) for s, d in spans if "Paylaşılması" in s["text"])
        assert CODE in footer["text"]
        assert direction == pytest.approx((1, 0), abs=0.01)  # horizontal as seen
        assert footer["bbox"][3] > page.rect.height - 20  # at the bottom edge
        # Both visible marks are centred (catches shifted overlays).
        assert (footer["bbox"][0] + footer["bbox"][2]) / 2 == pytest.approx(page.rect.width / 2, abs=3)
        diagonal = next(s for s, _ in spans if "20230001" in s["text"] and s is not footer)
        x0, y0, x1, y1 = diagonal["bbox"]
        assert (x0 + x1) / 2 == pytest.approx(page.rect.width / 2, abs=8)
        assert (y0 + y1) / 2 == pytest.approx(page.rect.height / 2, abs=8)


def test_page_content_with_leftover_transform_does_not_move_marks():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "x")
        # An unbalanced transformation, as some PDF generators leave behind.
        xref = page.get_contents()[-1]
        doc.update_stream(xref, doc.xref_stream(xref) + b"\n0.1 0 0 0.1 300 300 cm\n")
        master = doc.tobytes()
    result = watermark_pdf(master, Person(), CODE, WHEN)
    with pymupdf.open(stream=result, filetype="pdf") as doc:
        footer = next(s for s, _ in visible_spans(doc[0]) if "Paylaşılması" in s["text"])
        assert footer["bbox"][3] > doc[0].rect.height - 20
        assert footer["size"] > 4


def test_links_and_outline_survive():
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc[0].insert_link({"kind": pymupdf.LINK_GOTO, "from": pymupdf.Rect(10, 10, 90, 30), "page": 1})
        doc.set_toc([[1, "Bölüm 1", 1], [1, "Bölüm 2", 2]])
        master = doc.tobytes()
    result = watermark_pdf(master, Person(), CODE, WHEN)
    with pymupdf.open(stream=result, filetype="pdf") as doc:
        assert [entry[1] for entry in doc.get_toc()] == ["Bölüm 1", "Bölüm 2"]
        assert doc[0].get_links()[0]["page"] == 1


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"this is not a pdf",
        make_pdf(A4, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y"),
    ],
    ids=["empty", "garbage", "encrypted"],
)
def test_unusable_input(data):
    with pytest.raises(WatermarkError):
        watermark_pdf(data, Person(), CODE, WHEN)


def test_bad_arguments():
    with pytest.raises(WatermarkError):
        watermark_pdf(make_pdf(A4), Person(), "DL-bad", WHEN)
    with pytest.raises(WatermarkError):
        watermark_pdf(make_pdf(A4), Person(), CODE, datetime(2026, 1, 1))


# --- CLI ---------------------------------------------------------------------


def test_sample_command(tmp_path, capsys):
    output = tmp_path / "out" / "sample.pdf"
    assert main(["watermark-sample", "--output", str(output), "--name", "Deneme Kişi"]) == 0
    (code,) = find_codes(capsys.readouterr().out)
    texts = page_texts(output.read_bytes())
    assert all(code in text and "Deneme Kişi" in text for text in texts)


def test_sample_command_refuses_bad_paths(tmp_path):
    source = tmp_path / "a.pdf"
    source.write_bytes(make_pdf(A4))
    assert main(["watermark-sample", "--input", str(source), "--output", str(source)]) == 1
    assert main(["watermark-sample", "--input", str(tmp_path / "yok.pdf")]) == 1
    assert source.read_bytes()[:4] == b"%PDF"
    assert not find_codes(page_texts(source.read_bytes())[0])
