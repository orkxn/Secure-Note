"""Shared Jinja2 environment."""

import hashlib
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.config import get_settings
from app.timezones import LOCAL_TZ

BASE_DIR = Path(__file__).resolve().parent


def _request_context(request: Request) -> dict:
    return {
        "current_user": getattr(request.state, "user", None),
        "csrf_token": getattr(request.state, "csrf_token", ""),
    }


def local_datetime(value: datetime | None) -> str:
    """Stored UTC timestamp -> Turkish local time for display."""
    return value.astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M") if value else "-"


def initials(full_name: str) -> str:
    """Up to two letters for the avatar, with Turkish upper-casing."""
    words = full_name.split()
    letters = [w[0] for w in (words[:1] + words[1:][-1:])]
    return "".join(letters).replace("i", "İ").upper()


@lru_cache
def static_url(name: str) -> str:
    """URL of a static file with a content hash, so browsers and proxies (Cloudflare)
    never keep showing an old stylesheet after an update."""
    digest = hashlib.sha256((BASE_DIR / "static" / name).read_bytes()).hexdigest()[:12]
    return f"/static/{name}?v={digest}"


templates = Jinja2Templates(directory=BASE_DIR / "templates", context_processors=[_request_context])
templates.env.globals["app_name"] = get_settings().app_name
templates.env.filters["localtime"] = local_datetime
templates.env.filters["initials"] = initials
templates.env.globals["static_url"] = static_url
templates.env.globals["max_upload_mb"] = get_settings().max_upload_mb
templates.env.globals["retention_days"] = get_settings().retention_days
templates.env.globals["audit_retention_days"] = get_settings().audit_retention_days
# A function, not a value: tests switch e-mail on after this module is imported.
templates.env.globals["mail_enabled"] = lambda: get_settings().mail_enabled
templates.env.globals["source_code_url"] = get_settings().source_code_url
