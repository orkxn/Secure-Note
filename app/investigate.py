"""Find download codes in a leaked PDF. See MIMARI.md section 9.

Pure functions without web or database dependency. The uploaded file is only read
from memory.
"""

import re
import unicodedata
from dataclasses import dataclass, field

import pymupdf

from app.codes import find_codes
from app.watermark import open_pdf_locked

MAX_PAGES = 3000
MAX_RELEVANT_LINES = 40
MAX_PREVIEW_PAGES = 5
MAX_PREVIEW_CHARS = 1500

# Re-saved files sometimes replace "-" with a look-alike dash.
_DASHES = str.maketrans({c: "-" for c in "‐‑‒–—−"})
# Lines that look like the visible watermark, even when the code itself is gone.
_WATERMARK_LINE = re.compile(
    r"kişiye özel|Paylaşılması yasaktır|·.*\b\d{2}\.\d{2}\.\d{4}\b", re.IGNORECASE
)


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


def analyze_pdf(data: bytes) -> Report:
    """Search metadata, XMP and the text of every page.

    Raises WatermarkError when the data is not a readable PDF.
    """
    found: dict[str, FoundCode] = {}

    def record(code: str) -> FoundCode:
        return found.setdefault(code, FoundCode(code))

    relevant: dict[str, int] = {}  # line -> first page it appears on
    previews: list[tuple[int, str]] = []
    has_text = False

    with open_pdf_locked(data) as doc:
        values = " ".join(str(v) for v in (doc.metadata or {}).values() if v)
        for code in find_codes(_clean(values)):
            record(code).in_metadata = True
        for code in find_codes(_clean(doc.get_xml_metadata() or "")):
            record(code).in_xmp = True

        page_count = doc.page_count
        scanned = min(page_count, MAX_PAGES)
        for number in range(1, scanned + 1):
            text = _clean(_full_text(doc, doc[number - 1]))
            for code in find_codes(text):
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
    )
