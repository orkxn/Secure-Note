"""Real LibreOffice conversion. Skipped when LibreOffice is not installed (it is in Docker).

The sample .docx/.pptx files are tiny hand-written Office Open XML packages, so no
extra library or binary fixture is needed.
"""

import io
import zipfile

import pymupdf
import pytest

from app.converter import ConversionError, checked_extension, convert_to_pdf, find_soffice

needs_libreoffice = pytest.mark.skipif(find_soffice() is None, reason="LibreOffice not installed")

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_TYPES = "application/vnd.openxmlformats-officedocument"


def _relationships(*targets: tuple[str, str]) -> str:
    items = "".join(
        f'<Relationship Id="rId{n}" Type="{_REL}/{kind}" Target="{target}"/>'
        for n, (kind, target) in enumerate(targets, start=1)
    )
    return f'<Relationships xmlns="{_PKG}/relationships">{items}</Relationships>'


def _package(parts: dict[str, str], overrides: dict[str, str]) -> bytes:
    types = "".join(
        f'<Override PartName="/{name}" ContentType="{_TYPES}.{kind}+xml"/>'
        for name, kind in overrides.items()
    )
    parts["[Content_Types].xml"] = (
        f'<Types xmlns="{_PKG}/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        f'<Default Extension="xml" ContentType="application/xml"/>{types}</Types>'
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in parts.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def sample_docx(text: str) -> bytes:
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
    )
    return _package(
        {
            "_rels/.rels": _relationships(("officeDocument", "word/document.xml")),
            "word/document.xml": body,
        },
        {"word/document.xml": "wordprocessingml.document.main"},
    )


def sample_pptx(text: str) -> bytes:
    ns = (
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        f'xmlns:r="{_REL}" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'
    )
    tree_start = (
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/>'
        "</p:nvGrpSpPr><p:grpSpPr/>"
    )
    shape = (
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Text"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="838200" y="838200"/><a:ext cx="7000000" cy="1000000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f"<p:txBody><a:bodyPr/><a:p><a:r><a:t>{text}</a:t></a:r></a:p></p:txBody></p:sp>"
    )
    color_names = ["dk1", "lt1", "dk2", "lt2", *[f"accent{i}" for i in range(1, 7)], "hlink", "folHlink"]
    colors = "".join(f'<a:{n}><a:srgbClr val="333333"/></a:{n}>' for n in color_names)
    font = '<a:latin typeface="Liberation Sans"/><a:ea typeface=""/><a:cs typeface=""/>'
    fill = '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    theme = (
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="t">'
        f'<a:themeElements><a:clrScheme name="c">{colors}</a:clrScheme>'
        f'<a:fontScheme name="f"><a:majorFont>{font}</a:majorFont><a:minorFont>{font}</a:minorFont>'
        f'</a:fontScheme><a:fmtScheme name="s"><a:fillStyleLst>{fill * 3}</a:fillStyleLst>'
        f'<a:lnStyleLst>{("<a:ln>" + fill + "</a:ln>") * 3}</a:lnStyleLst>'
        f'<a:effectStyleLst>{"<a:effectStyle><a:effectLst/></a:effectStyle>" * 3}</a:effectStyleLst>'
        f"<a:bgFillStyleLst>{fill * 3}</a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>"
    )
    presentation = (
        f'<p:presentation {ns}><p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/>'
        '</p:sldMasterIdLst><p:sldIdLst><p:sldId id="256" r:id="rId2"/></p:sldIdLst>'
        '<p:sldSz cx="12192000" cy="6858000"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    master = (
        f"<p:sldMaster {ns}>{tree_start}</p:spTree></p:cSld>"
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" '
        'folHlink="folHlink"/><p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/>'
        "</p:sldLayoutIdLst></p:sldMaster>"
    )
    layout = f"<p:sldLayout {ns}>{tree_start}</p:spTree></p:cSld></p:sldLayout>"
    slide = f"<p:sld {ns}>{tree_start}{shape}</p:spTree></p:cSld></p:sld>"
    return _package(
        {
            "_rels/.rels": _relationships(("officeDocument", "ppt/presentation.xml")),
            "ppt/presentation.xml": presentation,
            "ppt/_rels/presentation.xml.rels": _relationships(
                ("slideMaster", "slideMasters/slideMaster1.xml"), ("slide", "slides/slide1.xml")
            ),
            "ppt/slideMasters/slideMaster1.xml": master,
            "ppt/slideMasters/_rels/slideMaster1.xml.rels": _relationships(
                ("slideLayout", "../slideLayouts/slideLayout1.xml"), ("theme", "../theme/theme1.xml")
            ),
            "ppt/slideLayouts/slideLayout1.xml": layout,
            "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _relationships(
                ("slideMaster", "../slideMasters/slideMaster1.xml")
            ),
            "ppt/slides/slide1.xml": slide,
            "ppt/slides/_rels/slide1.xml.rels": _relationships(
                ("slideLayout", "../slideLayouts/slideLayout1.xml")
            ),
            "ppt/theme/theme1.xml": theme,
        },
        {
            "ppt/presentation.xml": "presentationml.presentation.main",
            "ppt/slideMasters/slideMaster1.xml": "presentationml.slideMaster",
            "ppt/slideLayouts/slideLayout1.xml": "presentationml.slideLayout",
            "ppt/slides/slide1.xml": "presentationml.slide",
            "ppt/theme/theme1.xml": "theme",
        },
    )


SAMPLES = {".docx": sample_docx, ".pptx": sample_pptx}


@pytest.mark.parametrize("extension", SAMPLES)
def test_samples_pass_type_check(extension):
    data = SAMPLES[extension]("x")
    assert checked_extension(f"a{extension.upper()}", data) == extension
    other = ".pptx" if extension == ".docx" else ".docx"
    with pytest.raises(ConversionError):
        checked_extension(f"a{other}", data)


@needs_libreoffice
@pytest.mark.parametrize("extension", SAMPLES)
def test_office_file_converts_to_pdf(extension):
    pdf = convert_to_pdf(SAMPLES[extension]("Dönüştürme ağı çalışıyor"), extension)
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        assert doc.page_count == 1
        assert "Dönüştürme ağı çalışıyor" in doc[0].get_text()


@needs_libreoffice
@pytest.mark.parametrize("target", ["doc", "ppt"])
def test_legacy_formats(target, tmp_path):
    """Create real .doc/.ppt files with LibreOffice, then run them through the app."""
    import subprocess

    source_extension = f".{target}x"
    source = tmp_path / f"s{source_extension}"
    source.write_bytes(SAMPLES[source_extension]("Eski biçim"))
    subprocess.run(
        [find_soffice(), f"-env:UserInstallation={(tmp_path / 'p').as_uri()}", "--headless",
         "--convert-to", target, "--outdir", str(tmp_path), str(source)],
        check=True, capture_output=True, timeout=120,
    )
    data = (tmp_path / f"s.{target}").read_bytes()
    assert checked_extension(f"a.{target}", data) == f".{target}"
    with pymupdf.open(stream=convert_to_pdf(data, f".{target}"), filetype="pdf") as doc:
        assert "Eski biçim" in doc[0].get_text()


def docx_linking_image(target: str) -> bytes:
    """A document whose picture is not inside the file but linked from `target`."""
    body = (
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        f'xmlns:r="{_REL}" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><w:body><w:p><w:r>'
        '<w:t>Linked</w:t></w:r><w:r><w:drawing><wp:inline><wp:extent cx="1905000" cy="1905000"/>'
        '<wp:docPr id="1" name="p"/><a:graphic><a:graphicData '
        'uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic><pic:nvPicPr>'
        '<pic:cNvPr id="1" name="p"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill>'
        '<a:blip r:link="rId1"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr>'
        '<a:xfrm><a:off x="0" y="0"/><a:ext cx="1905000" cy="1905000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData>'
        "</a:graphic></wp:inline></w:drawing></w:r></w:p></w:body></w:document>"
    )
    rels = _relationships(("image", target)).replace('Id="rId1"', 'Id="rId1" TargetMode="External"')
    return _package(
        {
            "_rels/.rels": _relationships(("officeDocument", "word/document.xml")),
            "word/document.xml": body,
            "word/_rels/document.xml.rels": rels,
        },
        {"word/document.xml": "wordprocessingml.document.main"},
    )


def image_colors(pdf: bytes) -> set:
    """Pure red pixels exist only if the linked (red) picture was loaded."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        pixels = doc[0].get_pixmap(dpi=40)
        return {
            pixels.pixel(x, y) for x in range(pixels.width) for y in range(pixels.height)
        }


@needs_libreoffice
def test_linked_local_file_is_not_pulled_into_the_pdf(tmp_path):
    secret = tmp_path / "secret.png"
    red = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 50, 50), False)
    red.set_rect(red.irect, (255, 0, 0))
    red.save(secret)
    result = convert_to_pdf(docx_linking_image(secret.as_uri()), ".docx")
    assert (255, 0, 0) not in image_colors(result)


def test_missing_libreoffice_gives_clear_error(monkeypatch):
    import app.converter as converter

    monkeypatch.setattr(converter, "find_soffice", lambda: None)
    with pytest.raises(ConversionError, match="LibreOffice"):
        converter.convert_to_pdf(b"x", ".docx")


def test_timeout_is_reported(monkeypatch, tmp_path):
    import sys

    import app.converter as converter
    from app.config import get_settings

    real_popen = converter.subprocess.Popen

    def slow_popen(_command, **kwargs):
        return real_popen([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)

    monkeypatch.setattr(converter, "find_soffice", lambda: "soffice")
    monkeypatch.setattr(converter.subprocess, "Popen", slow_popen)
    monkeypatch.setattr(get_settings(), "conversion_timeout_seconds", 1)
    with pytest.raises(ConversionError, match="tamamlanamadı"):
        converter.convert_to_pdf(b"x", ".docx")


# --- Separate converter container (spool folder) -----------------------------

import os  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import app.converter_worker as worker  # noqa: E402
from app.config import get_settings  # noqa: E402


@pytest.fixture
def spool(tmp_path, monkeypatch):
    """A running converter worker (with a fake LibreOffice) and the web side pointed at it."""
    directory = tmp_path / "spool"

    def fake_convert(data, extension, *, soffice, timeout):
        if data == b"broken":
            raise ConversionError("Dosya bozuk.")
        if data == b"crash":
            raise RuntimeError("internal detail")
        return b"%PDF-converted:" + extension.encode() + data

    monkeypatch.setattr(worker, "convert_locally", fake_convert)
    monkeypatch.setattr(get_settings(), "converter_spool_dir", directory)
    stop = threading.Event()
    thread = threading.Thread(target=worker.run, args=(directory, 2, stop), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not (directory / "heartbeat").exists() and time.monotonic() < deadline:
        stop.wait(0.05)
    yield directory
    stop.set()
    thread.join(timeout=5)


def test_conversion_through_the_spool(spool):
    assert convert_to_pdf(b"data", ".docx") == b"%PDF-converted:.docxdata"
    with pytest.raises(ConversionError, match="Dosya bozuk."):
        convert_to_pdf(b"broken", ".pptx")
    with pytest.raises(ConversionError) as info:
        convert_to_pdf(b"crash", ".docx")
    assert "internal detail" not in str(info.value)
    # Nothing is left behind in the shared folder.
    assert [p.name for p in spool.rglob("*") if p.is_file()] == ["heartbeat"]


def test_parallel_conversions_through_the_spool(spool):
    results = {}

    def convert(number):
        results[number] = convert_to_pdf(f"job{number}".encode(), ".docx")

    threads = [threading.Thread(target=convert, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == {n: f"%PDF-converted:.docxjob{n}".encode() for n in range(6)}


def test_spool_without_running_converter(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "converter_spool_dir", tmp_path / "spool")
    with pytest.raises(ConversionError, match="çalışmıyor"):
        convert_to_pdf(b"x", ".docx")
    (tmp_path / "spool").mkdir()
    heartbeat = tmp_path / "spool" / "heartbeat"
    heartbeat.touch()
    old = time.time() - 600
    os.utime(heartbeat, (old, old))
    with pytest.raises(ConversionError, match="çalışmıyor"):
        convert_to_pdf(b"x", ".docx")
