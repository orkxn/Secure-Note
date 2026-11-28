"""Shared Jinja2 environment."""

from datetime import datetime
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


templates = Jinja2Templates(directory=BASE_DIR / "templates", context_processors=[_request_context])
templates.env.globals["app_name"] = get_settings().app_name
templates.env.filters["localtime"] = local_datetime
templates.env.globals["max_upload_mb"] = get_settings().max_upload_mb
templates.env.globals["retention_days"] = get_settings().retention_days
templates.env.globals["source_code_url"] = get_settings().source_code_url
