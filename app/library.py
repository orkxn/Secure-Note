"""Storing uploaded documents: rules, validation, conversion and files on disk."""

import hashlib
import secrets
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.codes import generate_code
from app.config import get_settings
from app.converter import (
    ConversionError,
    check_no_external_content,
    checked_extension,
    convert_to_pdf,
)
from app.investigate import analyze_pdf
from app.models import Document, User, utcnow
from app.watermark import WatermarkError, pdf_page_count, sanitize_pdf, watermark_pdf

# Rules for students. Administrators are trusted and not limited by them.
USER_EXTENSIONS = (".pdf", ".docx", ".pptx")  # legacy .doc/.ppt cannot be inspected
USER_UPLOADS_PER_DAY = 10

# Conversion and PDF processing are expensive; only a few may run at the same time.
_PROCESSING_SLOTS = threading.BoundedSemaphore(2)
_SLOT_WAIT_SECONDS = 30
_SAVE_LOCK = threading.Lock()


class UploadError(Exception):
    """The message is shown to the uploader."""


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


def _check_user_rules(db: Session, uploader: User, extension: str, digest: str) -> None:
    if extension not in USER_EXTENSIONS:
        raise UploadError(
            "Bu dosya türünü yalnızca yönetici yükleyebilir. Dosyayı PDF, DOCX veya PPTX "
            "olarak kaydedip tekrar deneyin."
        )
    recent = db.scalar(
        select(func.count())
        .select_from(Document)
        .where(
            Document.uploaded_by == uploader.id,
            Document.created_at > utcnow() - timedelta(days=1),
        )
    )
    if recent >= USER_UPLOADS_PER_DAY:
        raise UploadError(
            f"24 saat içinde en fazla {USER_UPLOADS_PER_DAY} not yükleyebilirsiniz."
        )
    # Includes deactivated documents, so removed content cannot simply be uploaded again.
    if db.scalar(select(Document.id).where(Document.sha256 == digest).limit(1)) is not None:
        raise UploadError("Bu dosya daha önce yüklenmiş.")


def _build_master(data: bytes, extension: str, uploader: User) -> tuple[bytes, int]:
    try:
        if extension in (".docx", ".pptx"):
            check_no_external_content(data)
        converted = data if extension == ".pdf" else convert_to_pdf(data, extension)
        if analyze_pdf(converted).codes:
            raise UploadError(
                "Bu dosya sistemden indirilmiş kişiye özel bir kopya (indirme kodu içeriyor). "
                "İndirilen dosyalar yeniden yüklenemez."
            )
        master = sanitize_pdf(converted)
        page_count = pdf_page_count(master)
        # Trial run: a file that cannot be watermarked must be rejected now, not at download.
        watermark_pdf(master, uploader, generate_code(), datetime.now(UTC))
    except ConversionError as exc:
        raise UploadError(str(exc)) from exc
    except WatermarkError as exc:
        raise UploadError("PDF işlenemiyor. Bozuk, parolalı veya boş olabilir.") from exc
    except UploadError:
        raise
    except Exception as exc:  # damaged files can fail deep inside the PDF library
        raise UploadError("Dosya işlenemedi. Bozuk olabilir.") from exc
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
    show_uploader: bool = False,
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
    digest = hashlib.sha256(data).hexdigest()
    if not uploader.is_admin:
        _check_user_rules(db, uploader, extension, digest)

    if not _PROCESSING_SLOTS.acquire(timeout=_SLOT_WAIT_SECONDS):
        raise UploadError("Sunucu şu anda başka dosyaları işliyor. Biraz sonra tekrar deneyin.")
    try:
        master, page_count = _build_master(data, extension, uploader)
    finally:
        _PROCESSING_SLOTS.release()

    settings.ensure_storage_dirs()
    original_path = f"originals/{secrets.token_hex(16)}{extension}"
    master_path = f"masters/{secrets.token_hex(16)}.pdf"
    try:
        stored_path(original_path).write_bytes(data)
        stored_path(master_path).write_bytes(master)
        # Checked again here: parallel uploads of one user must not slip past the daily limit.
        with _SAVE_LOCK:
            if not uploader.is_admin:
                _check_user_rules(db, uploader, extension, digest)
            document = Document(
                title=title,
                course=course,
                description=description,
                original_filename=name,
                original_path=original_path,
                master_pdf_path=master_path,
                page_count=page_count,
                sha256=digest,
                uploaded_by=uploader.id,
                show_uploader=show_uploader,
            )
            db.add(document)
            db.commit()
    except Exception:
        db.rollback()
        for relative in (original_path, master_path):
            stored_path(relative).unlink(missing_ok=True)
        raise
    return document
