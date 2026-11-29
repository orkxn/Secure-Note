"""Personalised PDF watermarking. See MIMARI.md section 7.

`watermark_pdf` is a pure function (bytes in, bytes out) with no web or database
dependency. To add a technique later, write a function and add it to PAGE_LAYERS.
"""

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from xml.sax.saxutils import escape

import pymupdf

from app.codes import is_valid_code
from app.timezones import LOCAL_TZ

# Visible diagonal mark
DIAGONAL_ANGLE = 45
DIAGONAL_OPACITY = 0.15
DIAGONAL_COLOR = (0.3, 0.3, 0.3)
DIAGONAL_MAX_FONT_SIZE = 48
# Pages whose long side exceeds A4 (842 pt), e.g. A3 or 16:9 slides, get several copies.
LARGE_PAGE_THRESHOLD = 860
LARGE_PAGE_COPIES = 3

# Visible footer
FOOTER_FONT_SIZE = 7
FOOTER_COLOR = (0.35, 0.35, 0.35)
FOOTER_MARGIN = 8

# Hidden trace: positions as fractions of (width, height)
HIDDEN_FONT_SIZE = 1
HIDDEN_COLOR = (1, 1, 1)
HIDDEN_POSITIONS = ((0.02, 0.015), (0.80, 0.02), (0.02, 0.50), (0.85, 0.70), (0.35, 0.985))

# MuPDF is not thread-safe, and the web server runs requests in several threads.
_MUPDF_LOCK = threading.Lock()


class WatermarkError(ValueError):
    """The input cannot be watermarked."""


class Recipient(Protocol):
    full_name: str
    student_no: str | None


@dataclass(frozen=True)
class Mark:
    """The texts to be placed on every page."""

    diagonal: str
    footer: str
    code: str


def _build_mark(user: Recipient, code: str, timestamp: datetime) -> Mark:
    date = timestamp.astimezone(LOCAL_TZ).strftime("%d.%m.%Y")
    parts = [user.full_name, user.student_no, date]
    return Mark(
        diagonal=" · ".join(p for p in parts if p),  # admins have no student number
        footer=(
            f"Bu dosya {user.full_name} için kişiye özel üretilmiştir. "
            f"Paylaşılması yasaktır. {code}"
        ),
        code=code,
    )


def _write(
    page: pymupdf.Page,
    point: pymupdf.Point,
    text: str,
    font: pymupdf.Font,
    size: float,
    color: tuple[float, float, float],
    opacity: float = 1,
    morph: tuple[pymupdf.Point, pymupdf.Matrix] | None = None,
) -> None:
    writer = pymupdf.TextWriter(page.rect)
    writer.append(point, text, font=font, fontsize=size)
    writer.write_text(page, color=color, opacity=opacity, morph=morph)


def _diagonal_cells(rect: pymupdf.Rect) -> list[pymupdf.Rect]:
    """Split the page along its long side; one diagonal mark goes into each cell."""
    copies = LARGE_PAGE_COPIES if max(rect.width, rect.height) > LARGE_PAGE_THRESHOLD else 1
    if rect.height >= rect.width:
        step = rect.height / copies
        return [
            pymupdf.Rect(rect.x0, rect.y0 + i * step, rect.x1, rect.y0 + (i + 1) * step)
            for i in range(copies)
        ]
    step = rect.width / copies
    return [
        pymupdf.Rect(rect.x0 + i * step, rect.y0, rect.x0 + (i + 1) * step, rect.y1)
        for i in range(copies)
    ]


def _draw_diagonal(page: pymupdf.Page, mark: Mark, font: pymupdf.Font) -> None:
    for cell in _diagonal_cells(page.rect):
        # Longest 45° line that fits into the cell, with some air around it.
        available = min(cell.width, cell.height) * 2**0.5 * 0.85
        size = min(DIAGONAL_MAX_FONT_SIZE, available / font.text_length(mark.diagonal, 1))
        center = pymupdf.Point((cell.x0 + cell.x1) / 2, (cell.y0 + cell.y1) / 2)
        start = pymupdf.Point(
            center.x - font.text_length(mark.diagonal, size) / 2, center.y + size * 0.35
        )
        _write(
            page,
            start,
            mark.diagonal,
            font,
            size,
            DIAGONAL_COLOR,
            DIAGONAL_OPACITY,
            morph=(center, pymupdf.Matrix(DIAGONAL_ANGLE)),
        )


def _draw_footer(page: pymupdf.Page, mark: Mark, font: pymupdf.Font) -> None:
    rect = page.rect
    available = rect.width - 2 * FOOTER_MARGIN
    # Shrink for long names or narrow pages so the code is never cut off.
    size = min(FOOTER_FONT_SIZE, available / font.text_length(mark.footer, 1))
    x = rect.x0 + (rect.width - font.text_length(mark.footer, size)) / 2
    _write(
        page,
        pymupdf.Point(x, rect.y1 - FOOTER_MARGIN),
        mark.footer,
        font,
        size,
        FOOTER_COLOR,
    )


def _draw_hidden(page: pymupdf.Page, mark: Mark, font: pymupdf.Font) -> None:
    rect = page.rect
    for fx, fy in HIDDEN_POSITIONS:
        point = pymupdf.Point(rect.x0 + fx * rect.width, rect.y0 + fy * rect.height)
        _write(page, point, mark.code, font, HIDDEN_FONT_SIZE, HIDDEN_COLOR)


PageLayer = Callable[[pymupdf.Page, Mark, pymupdf.Font], None]
PAGE_LAYERS: tuple[PageLayer, ...] = (_draw_diagonal, _draw_footer, _draw_hidden)


def _write_metadata(doc: pymupdf.Document, code: str) -> None:
    metadata = dict(doc.metadata or {})
    metadata["subject"] = code
    metadata["keywords"] = code
    doc.set_metadata(metadata)

    # The XMP packet replaces any existing one, so no stale values survive.
    value = escape(code)
    doc.set_xml_metadata(
        '<?xpacket begin="﻿" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:pdf="http://ns.adobe.com/pdf/1.3/">'
        f"<pdf:Keywords>{value}</pdf:Keywords>"
        "<dc:subject><rdf:Bag>"
        f"<rdf:li>{value}</rdf:li>"
        "</rdf:Bag></dc:subject>"
        '<dc:description><rdf:Alt><rdf:li xml:lang="x-default">'
        f"{value}"
        "</rdf:li></rdf:Alt></dc:description>"
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )


def _open_pdf(data: bytes) -> pymupdf.Document:
    """Open a usable PDF, or raise WatermarkError. The caller holds _MUPDF_LOCK."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except (RuntimeError, ValueError) as exc:
        raise WatermarkError("input is not a readable PDF") from exc
    if not doc.is_pdf or doc.needs_pass or doc.page_count == 0:
        doc.close()
        raise WatermarkError("input is not a readable, unencrypted PDF with pages")
    return doc


@contextmanager
def open_pdf_locked(data: bytes) -> Iterator[pymupdf.Document]:
    """The only way to open a PDF: holds the MuPDF lock while the document is in use."""
    with _MUPDF_LOCK, _open_pdf(data) as doc:
        yield doc


_SAFE_LINK_PREFIXES = ("http://", "https://", "mailto:")


def sanitize_pdf(data: bytes) -> bytes:
    """Remove active content from an uploaded PDF: scripts, attachments, automatic actions
    and links that start programs or open other files. Visible content stays as it is.
    """
    with open_pdf_locked(data) as doc:
        doc.scrub(
            attached_files=True,
            embedded_files=True,
            javascript=True,
            clean_pages=False,
            hidden_text=False,
            metadata=False,
            redactions=False,
            remove_links=False,
            reset_fields=False,
            reset_responses=False,
            thumbnails=False,
            xml_metadata=False,
        )
        catalog = doc.pdf_catalog()
        for key in ("OpenAction", "AA"):
            if doc.xref_get_key(catalog, key)[0] != "null":
                doc.xref_set_key(catalog, key, "null")
        for page in doc:
            if doc.xref_get_key(page.xref, "AA")[0] != "null":
                doc.xref_set_key(page.xref, "AA", "null")
            for link in page.get_links():
                kind = link["kind"]
                unsafe_uri = kind == pymupdf.LINK_URI and not link.get("uri", "").lower().startswith(
                    _SAFE_LINK_PREFIXES
                )
                if unsafe_uri or kind in (pymupdf.LINK_LAUNCH, pymupdf.LINK_GOTOR):
                    page.delete_link(link)
            for annot in list(page.annots()):
                if doc.xref_get_key(annot.xref, "AA")[0] != "null":
                    doc.xref_set_key(annot.xref, "AA", "null")
        for xref in range(1, doc.xref_length()):
            # Form fields and annotations may carry their own actions.
            if doc.xref_get_key(xref, "A/S")[1] in ("/JavaScript", "/Launch", "/SubmitForm",
                                                    "/ImportData", "/GoToR", "/GoToE"):
                doc.xref_set_key(xref, "A", "null")
        return doc.tobytes(garbage=3, deflate=True)


def pdf_page_count(data: bytes) -> int:
    with open_pdf_locked(data) as doc:
        return doc.page_count


def _stamp_pages(doc: pymupdf.Document, mark: Mark, font: pymupdf.Font) -> None:
    """Draw the layers on blank overlay pages and place those on top of the document.

    An overlay page has the size the reader sees, so the layers need not care about
    /Rotate or CropBox, and the original page keeps both unchanged.
    """
    with pymupdf.open() as overlays:
        overlay_numbers: dict[tuple[float, float], int] = {}  # one overlay per page size
        for page in doc:
            size = (round(page.rect.width, 2), round(page.rect.height, 2))
            if size not in overlay_numbers:
                overlay = overlays.new_page(width=size[0], height=size[1])
                for layer in PAGE_LAYERS:
                    layer(overlay, mark, font)
                overlay_numbers[size] = overlay.number
        overlays.subset_fonts()  # embed only the glyphs that are used

        for page in doc:
            size = (round(page.rect.width, 2), round(page.rect.height, 2))
            # Isolate the original content, so its graphics state cannot distort the overlay.
            page.wrap_contents()
            # PyMuPDF misplaces overlays on pages that are both rotated and cropped, so the
            # rotation flag is cleared while placing and restored right after.
            rotation = page.rotation
            page.set_rotation(0)
            page.show_pdf_page(
                page.rect,
                overlays,
                overlay_numbers[size],
                rotate=rotation,
                keep_proportion=False,
            )
            page.set_rotation(rotation)


def watermark_pdf(
    master_pdf_bytes: bytes, user: Recipient, download_code: str, timestamp: datetime
) -> bytes:
    """Return a personalised copy of the master PDF. Nothing is written to disk.

    `timestamp` must be timezone-aware. Raises WatermarkError for unusable input.
    """
    if not is_valid_code(download_code):
        raise WatermarkError("invalid download code")
    if timestamp.tzinfo is None:
        raise WatermarkError("timestamp must be timezone-aware")
    mark = _build_mark(user, download_code, timestamp)

    with open_pdf_locked(master_pdf_bytes) as doc:
        font = pymupdf.Font("helv")  # built in, covers Turkish characters
        _stamp_pages(doc, mark, font)
        _write_metadata(doc, download_code)
        return doc.tobytes(garbage=3, deflate=True)
