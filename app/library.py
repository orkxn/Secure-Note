"""Storing uploaded documents: validation, conversion and files on disk."""

import hashlib
import secrets
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.codes import generate_code
from app.config import get_settings
from app.converter import ConversionError, checked_extension, convert_to_pdf
from app.models import Document, User
from app.watermark import WatermarkError, pdf_page_count, watermark_pdf


class UploadError(Exception):
    """The message is shown to the admin."""


def display_filename(filename: str) -> str:
    """The uploaded name, cleaned for display. It is never used as a filesystem path."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    return "".join(c for c in name if c.isprintable()).strip()[:255] or "dosya"


def stored_path(relative: str) -> Path:
    """Absolute path of a stored file; refuses anything that leaves the storage directory."""
    root = get_settings().storage_dir.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError("path outside the storage directory")
    return path


def _build_master(data: bytes, extension: str, uploader: User) -> tuple[bytes, int]:
    try:
        master = data if extension == ".pdf" else convert_to_pdf(data, extension)
        page_count = pdf_page_count(master)
        # Trial run: a file that cannot be watermarked must be rejected now, not at download.
        watermark_pdf(master, uploader, generate_code(), datetime.now(UTC))
    except ConversionError as exc:
        raise UploadError(str(exc)) from exc
    except WatermarkError as exc:
        raise UploadError("PDF işlenemiyor. Bozuk, parolalı veya boş olabilir.") from exc
    return master, page_count


def add_document(
    db: Session,
    *,
    data: bytes,
    filename: str,
    title: str,
    course: str,
    description: str | None,
    uploader: User,
) -> Document:
    """Validate, convert and save. On any failure neither files nor a record remain."""
    settings = get_settings()
    if not data:
        raise UploadError("Dosya boş.")
    if len(data) > settings.max_upload_bytes:
        raise UploadError(f"Dosya en fazla {settings.max_upload_mb} MB olabilir.")
    name = display_filename(filename)
    try:
        # The extension comes from the uncut name: truncation could remove it.
        extension = checked_extension(filename, data)
    except ConversionError as exc:
        raise UploadError(str(exc)) from exc
    master, page_count = _build_master(data, extension, uploader)

    settings.ensure_storage_dirs()
    original_path = f"originals/{secrets.token_hex(16)}{extension}"
    master_path = f"masters/{secrets.token_hex(16)}.pdf"
    try:
        stored_path(original_path).write_bytes(data)
        stored_path(master_path).write_bytes(master)
        document = Document(
            title=title,
            course=course,
            description=description,
            original_filename=name,
            original_path=original_path,
            master_pdf_path=master_path,
            page_count=page_count,
            sha256=hashlib.sha256(data).hexdigest(),
            uploaded_by=uploader.id,
        )
        db.add(document)
        db.commit()
    except Exception:
        db.rollback()
        for relative in (original_path, master_path):
            stored_path(relative).unlink(missing_ok=True)
        raise
    return document
