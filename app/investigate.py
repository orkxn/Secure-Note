"""Find download codes in a leaked PDF, screenshot or photo. See MIMARI.md section 9.

`analyze_pdf` is a pure function without web or database dependency (it runs in a worker
process); the uploaded file is only read from memory. Pages without text, and images, are
read with OCR (Tesseract) when it is installed.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import pymupdf

from app.codes import find_codes, normalize_code
from app.watermark import open_pdf_locked

MAX_PAGES = 3000
MAX_RELEVANT_LINES = 40
MAX_PREVIEW_PAGES = 5
MAX_PREVIEW_CHARS = 1500
# OCR takes about a second per page.
MAX_OCR_PAGES = 10
MAX_ROTATED_OCR_PAGES = 3
OCR_DPI = 200

INVESTIGATE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")

# Re-saved files sometimes replace "-" with a look-alike dash.
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})
# Lines that look like the visible watermark, even when the code itself is gone. OCR reads
# Turkish letters poorly ("kisiye ozel"), so the date alone also counts.
_WATERMARK_LINE = re.compile(
    r"ki[sş]iye [oö0]zel|Payla[sşg][iı1l]lmas[iı1]|yasakt[iı1]r|\b\d{2}[.,]\d{2}[.,]\d{4}\b",
    re.IGNORECASE,
)
# A code as OCR may read it: spaces around the dashes, look-alike letters (fixed by
# normalize_code), lower case.
_LOOSE_CODE = re.compile(r"D\s*L\s*[-.]?\s*([0-9A-Z]{5})\s*[-.]?\s*([0-9A-Z]{5})", re.IGNORECASE)


def find_codes_loose(text: str) -> list[str]:
    """Codes in OCR output, tolerating the usual misreadings."""
    codes = []
    for match in _LOOSE_CODE.finditer(text):
        code = normalize_code(match.group(1) + match.group(2))
        if code and code not in codes:
            codes.append(code)
    return codes


@lru_cache
def _ocr_language(wanted: str) -> str | None:
    """The wanted Tesseract languages that are installed ("tur+eng"), or None without OCR."""
    try:
        tessdata = pymupdf.get_tessdata()
    except Exception:  # Tesseract is not installed
        return None
    if not tessdata:
        return None
    installed = {p.stem for p in Path(tessdata).glob("*.traineddata")}
    languages = [lang for lang in wanted.split("+") if lang in installed]
    if languages:
        return "+".join(languages)
    return "eng" if "eng" in installed else None


def _ocr_page(page: pymupdf.Page, language: str, rotate: float = 0) -> str:
    """OCR text of a page. With `rotate`, the page is turned and its contrast raised first,
    to read the faint diagonal mark."""
    if not rotate:
        textpage = page.get_textpage_ocr(language=language, dpi=OCR_DPI, full=True)
        return page.get_text(textpage=textpage)
    pix = page.get_pixmap(
        dpi=OCR_DPI, matrix=pymupdf.Matrix(1, 1).prerotate(rotate), colorspace=pymupdf.csGRAY
    )
    pix.gamma_with(0.3)  # darkens the light grey mark
    with pymupdf.open() as scratch:
        turned = scratch.new_page(width=pix.width, height=pix.height)
        turned.insert_image(turned.rect, pixmap=pix)
        textpage = turned.get_textpage_ocr(language=language, dpi=72, full=True)
        return turned.get_text(textpage=textpage)


@dataclass
class FoundCode:
    code: str
    in_metadata: bool = False
    in_xmp: bool = False
    pages: list[int] = field(default_factory=list)


@dataclass
class Report:
    page_count: int
    scanned_pages: int
    codes: list[FoundCode]
    has_text: bool
    relevant_lines: list[tuple[int, str]]  # (page number, line)
    previews: list[tuple[int, str]]  # (page number, start of the page text)
    is_image: bool = False
    ocr_pages: list[int] = field(default_factory=list)  # pages read with OCR
    ocr_available: bool = True


def _clean(text: str) -> str:
    return unicodedata.normalize("NFC", text).translate(_DASHES)


def _full_text(doc: pymupdf.Document, page: pymupdf.Page) -> str:
    """All text of a page, including what was merely cropped out of view.

    Cropping only hides content, but text extraction skips it. So the crop box is
    widened to the whole page first (in memory; the upload itself is not changed).
    """
    media = " ".join(f"{v:g}" for v in page.mediabox)
    doc.xref_set_key(page.xref, "CropBox", f"[{media}]")
    page = doc.reload_page(page)
    return page.get_text(clip=pymupdf.INFINITE_RECT())


def _as_pdf(data: bytes, extension: str) -> bytes:
    if extension == ".pdf":
        return data
    try:
        with pymupdf.open(stream=data, filetype=extension.lstrip(".")) as image:
            return image.convert_to_pdf()
    except Exception as exc:
        from app.watermark import WatermarkError

        raise WatermarkError("not a readable image") from exc


def analyze_pdf(data: bytes, extension: str = ".pdf", ocr_languages: str | None = None) -> Report:
    """Search metadata, XMP and the text of every page; read pages without text with OCR
    when `ocr_languages` is given and Tesseract is installed.

    Raises WatermarkError when the data is not a readable PDF or image.
    """
    found: dict[str, FoundCode] = {}

    def record(code: str) -> FoundCode:
        return found.setdefault(code, FoundCode(code))

    relevant: dict[str, int] = {}  # line -> first page it appears on
    previews: list[tuple[int, str]] = []
    has_text = False
    is_image = extension != ".pdf"
    language = _ocr_language(ocr_languages) if ocr_languages else None
    ocr_pages: list[int] = []

    with open_pdf_locked(_as_pdf(data, extension)) as doc:
        values = " ".join(str(v) for v in (doc.metadata or {}).values() if v)
        for code in find_codes(_clean(values)):
            record(code).in_metadata = True
        for code in find_codes(_clean(doc.get_xml_metadata() or "")):
            record(code).in_xmp = True

        page_count = doc.page_count
        scanned = min(page_count, MAX_PAGES)
        for number in range(1, scanned + 1):
            text = _clean(_full_text(doc, doc[number - 1]))
            codes = find_codes(text)
            if not text.strip() and language and len(ocr_pages) < MAX_OCR_PAGES:
                ocr_pages.append(number)
                page = doc[number - 1]
                text = _clean(_ocr_page(page, language))
                if len(ocr_pages) <= MAX_ROTATED_OCR_PAGES:
                    # The large diagonal mark reads more reliably than the small footer.
                    for angle in (45, -45):
                        text += "\n" + _clean(_ocr_page(page, language, rotate=angle))
                codes = find_codes_loose(text)
            for code in codes:
                record(code).pages.append(number)
            stripped = text.strip()
            if not stripped:
                continue
            has_text = True
            if len(previews) < MAX_PREVIEW_PAGES:
                previews.append((number, stripped[:MAX_PREVIEW_CHARS]))
            for line in stripped.splitlines():
                line = line.strip()[:300]
                if len(relevant) < MAX_RELEVANT_LINES and _WATERMARK_LINE.search(line):
                    relevant.setdefault(line, number)

    return Report(
        page_count=page_count,
        scanned_pages=scanned,
        codes=list(found.values()),
        has_text=has_text,
        relevant_lines=[(page, line) for line, page in relevant.items()],
        previews=previews,
        is_image=is_image,
        ocr_pages=ocr_pages,
        ocr_available=language is not None or not ocr_languages,
    )


def _fold_ascii(text: str) -> str:
    """Lower case without Turkish letters, as OCR usually reads them ("Şahin" -> "sahin")."""
    text = text.replace("İ", "i").replace("I", "ı").lower()
    return text.translate(str.maketrans("çğıöşü", "cgiosu"))


def match_users(db, report: Report) -> list[dict]:
    """Accounts whose student number or full name appears in watermark-like lines.

    For leaks whose code is gone or unreadable. Only a lead: the admin must check the file.
    """
    from sqlalchemy import select  # here: worker processes import this module without a database

    from app.models import User

    lines = [line for _, line in report.relevant_lines]
    if not lines:
        return []
    text = _fold_ascii("\n".join(lines))
    tokens = set(re.findall(r"[0-9a-z-]+", text))
    candidates = []
    # Closed accounts too: their name and number are kept as long as their downloads.
    for user in db.scalars(select(User)):
        reasons = []
        if user.student_no and len(user.student_no) >= 4 and _fold_ascii(user.student_no) in tokens:
            reasons.append("öğrenci numarası")
        name = _fold_ascii(" ".join(user.full_name.split()))
        if len(name) >= 5 and name in " ".join(text.split()):
            reasons.append("ad soyad")
        if reasons:
            candidates.append({"user": user, "reasons": reasons})
    candidates.sort(key=lambda c: -len(c["reasons"]))
    return candidates[:20]
