"""Application configuration, read from environment variables and the .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = {"change-me", "changeme", "secret"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Ders Notları"
    debug: bool = False

    # Required: there is deliberately no default, the app refuses to start without it.
    secret_key: str = Field(min_length=32)

    database_url: str = "sqlite:///storage/app.db"
    storage_dir: Path = Path("storage")
    max_upload_mb: int = Field(default=50, gt=0)

    # LibreOffice. Leave soffice_path empty to find it automatically.
    soffice_path: str | None = None
    conversion_timeout_seconds: int = Field(default=60, gt=0)

    # A session ends after this much inactivity, and in any case after session_max_days.
    session_idle_minutes: int = Field(default=480, gt=0)
    session_max_days: int = Field(default=7, gt=0)
    # Secure cookies are only sent over HTTPS (browsers make an exception for localhost).
    cookie_secure: bool = True

    # Header in which a trusted proxy states the visitor's IP, e.g. "CF-Connecting-IP"
    # behind Cloudflare. Set it ONLY when every outside request passes through that proxy,
    # otherwise visitors can write the header themselves.
    client_ip_header: str | None = None

    # Shown in the privacy notice (/kvkk).
    kvkk_controller_name: str = "[VERİ SORUMLUSU]"
    kvkk_contact_email: str = "[İLETİŞİM E-POSTASI]"
    # Download records older than this are deleted automatically (about two months).
    retention_days: int = Field(default=60, gt=0)

    # Audit log entries (admin actions, investigations, account security) are kept this long.
    audit_retention_days: int = Field(default=365, gt=0)

    # Admins must set up two-factor authentication before they can open admin pages.
    admin_2fa_required: bool = True

    # Worker processes for PDF work. Downloads use their own pool, so a long investigation or
    # upload never makes them wait. 0 runs the work in the web process (tests, development).
    pdf_workers: int = Field(default=2, ge=0)
    pdf_heavy_workers: int = Field(default=1, ge=0)

    # Tesseract languages for reading screenshots and scans in the leak investigation.
    ocr_languages: str = "tur+eng"

    # Shared folder of the separate converter container (docker-compose.yml). When set,
    # Word/PowerPoint files are converted there instead of in the web container.
    converter_spool_dir: Path | None = None

    # AGPL-3.0 section 13: users of the site must be offered the source of the running version.
    source_code_url: str = "https://github.com/orkxn/Secure-Note"

    @field_validator("secret_key")
    @classmethod
    def _reject_placeholder(cls, value: str) -> str:
        if value.strip().lower() in _PLACEHOLDER_SECRETS:
            raise ValueError("SECRET_KEY must be replaced with a long random value")
        return value

    @property
    def originals_dir(self) -> Path:
        return self.storage_dir / "originals"

    @property
    def masters_dir(self) -> Path:
        return self.storage_dir / "masters"

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    def ensure_storage_dirs(self) -> None:
        for directory in (self.storage_dir, self.originals_dir, self.masters_dir):
            directory.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    return Settings()
