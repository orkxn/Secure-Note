"""Upload type checking and Word/PowerPoint to PDF conversion. See MIMARI.md section 8."""

import io
import os
import shutil
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path

from app.config import get_settings

ALLOWED_EXTENSIONS = (".pdf", ".docx", ".doc", ".pptx", ".ppt")

_PDF_MAGIC = b"%PDF-"
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# Office Open XML: the part that must exist inside the ZIP container.
_ZIP_MEMBERS = {".docx": "word/document.xml", ".pptx": "ppt/presentation.xml"}
# Legacy Office: stream name stored (UTF-16) in the OLE directory.
_OLE_STREAMS = {".doc": "WordDocument", ".ppt": "PowerPoint Document"}


class ConversionError(Exception):
    """The message is shown to the admin, so it must not contain internal details."""


def checked_extension(filename: str, data: bytes) -> str:
    """Return the lower-case extension if it is allowed AND the content matches it."""
    extension = Path(filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise ConversionError(
            "Desteklenmeyen dosya türü. Kabul edilenler: " + ", ".join(ALLOWED_EXTENSIONS)
        )
    if not _content_matches(extension, data):
        raise ConversionError(f"Dosya içeriği {extension} uzantısıyla uyuşmuyor.")
    return extension


def _content_matches(extension: str, data: bytes) -> bool:
    if extension == ".pdf":
        return data.startswith(_PDF_MAGIC)
    if extension in _ZIP_MEMBERS:
        if not data.startswith(_ZIP_MAGIC):
            return False
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, ValueError, NotImplementedError):
            return False
        return "[Content_Types].xml" in names and _ZIP_MEMBERS[extension] in names
    return data.startswith(_OLE_MAGIC) and _OLE_STREAMS[extension].encode("utf-16-le") in data


def find_soffice() -> str | None:
    configured = get_settings().soffice_path
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("soffice")
    if found:
        return found
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)"):  # default Windows install
        base = os.environ.get(variable)
        if base:
            candidate = Path(base) / "LibreOffice" / "program" / "soffice.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _kill_tree(process: subprocess.Popen) -> None:
    # soffice starts child processes; killing only the parent would leave them running.
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.kill()


def convert_to_pdf(data: bytes, extension: str) -> bytes:
    """Convert an Office document to PDF with headless LibreOffice."""
    soffice = find_soffice()
    if soffice is None:
        raise ConversionError("Sunucuda LibreOffice bulunamadı; yalnızca PDF yüklenebilir.")
    timeout = get_settings().conversion_timeout_seconds

    with tempfile.TemporaryDirectory(prefix="convert-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        source = work / f"input{extension}"  # never the user's file name
        source.write_bytes(data)
        out_dir = work / "out"
        command = [
            soffice,
            # A private profile per conversion, so parallel runs do not lock each other out.
            f"-env:UserInstallation={(work / 'profile').as_uri()}",
            "--headless",
            "--norestore",
            "--convert-to",
            "pdf",
            "--outdir",
            str(out_dir),
            str(source),
        ]
        environment = {k: v for k, v in os.environ.items() if k != "SECRET_KEY"}
        process = subprocess.Popen(
            command,
            cwd=work,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
        )
        try:
            return_code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(process)
            process.wait()
            raise ConversionError(
                f"Dönüştürme {timeout} saniyede tamamlanamadı. Dosya çok büyük veya bozuk olabilir."
            ) from None

        result = out_dir / "input.pdf"
        # LibreOffice can exit with 0 without producing anything, so check the file too.
        if return_code != 0 or not result.is_file():
            raise ConversionError("Dosya PDF'e dönüştürülemedi. Bozuk veya parolalı olabilir.")
        return result.read_bytes()
