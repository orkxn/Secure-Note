"""FastAPI application entry point."""

import asyncio
import logging
import tempfile
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.db import get_db
from app.headers import apply_security_headers
from app.limits import BodySizeLimitMiddleware
from app.notifications import send_periodically
from app.pdfjobs import download_pool, heavy_pool
from app.retention import purge_periodically
from app.routers import account, admin, auth, documents, notifications, uploads
from app.security import (
    CSRF_SEED_COOKIE,
    LoginRequired,
    TwoFactorSetupRequired,
    csrf_protect,
    set_cookie,
)
from app.templating import BASE_DIR, templates

settings = get_settings()
logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_storage_dirs()
    tasks = [asyncio.create_task(purge_periodically()), asyncio.create_task(send_periodically())]
    yield
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    download_pool.shutdown()
    heavy_pool.shutdown()


app = FastAPI(
    title=settings.app_name,
    lifespan=lifespan,
    # Applied to every route: session loading and CSRF verification.
    dependencies=[Depends(csrf_protect)],
    # The interactive API docs are only useful during development.
    docs_url="/docs" if settings.debug else None,
    redoc_url=None,
    openapi_url="/openapi.json" if settings.debug else None,
)


# Added first, so the security headers below also cover its error responses.
app.add_middleware(BodySizeLimitMiddleware)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    response = await call_next(request)
    apply_security_headers(request, response)
    seed = getattr(request.state, "new_csrf_seed", None)
    # Skip if the handler just logged the user in and removed this cookie.
    if seed and CSRF_SEED_COOKIE not in response.headers.get("set-cookie", ""):
        set_cookie(response, CSRF_SEED_COOKIE, seed)
    return response


def _error_page(request: Request, status_code: int, message: str):
    return templates.TemplateResponse(
        request,
        "error.html",
        {"status_code": status_code, "message": message},
        status_code=status_code,
    )


@app.exception_handler(LoginRequired)
async def login_required_handler(_request: Request, exc: LoginRequired):
    target = "/login"
    if exc.next_path and exc.next_path != "/":
        target += "?" + urlencode({"next": exc.next_path})
    return RedirectResponse(target, status_code=303)


@app.exception_handler(TwoFactorSetupRequired)
async def two_factor_required_handler(_request: Request, _exc: TwoFactorSetupRequired):
    return RedirectResponse("/account/2fa?required=1", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    defaults = {404: "Sayfa bulunamadı.", 405: "Bu işlem desteklenmiyor."}
    return _error_page(request, exc.status_code, defaults.get(exc.status_code, str(exc.detail)))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, _exc: RequestValidationError):
    # The default response lists internal field names; show a generic message instead.
    return _error_page(request, 400, "Geçersiz istek.")


_SERVER_ERROR_PAGE = (
    '<!doctype html><html lang="tr"><meta charset="utf-8"><title>Hata</title>'
    "<h1>Hata 500</h1><p>Beklenmeyen bir hata oluştu. Daha sonra tekrar deneyin.</p></html>"
)


@app.exception_handler(Exception)
async def server_error_handler(request: Request, _exc: Exception):
    # Runs outside the middleware above, so the headers are added here. The page is a
    # constant: rendering a template could fail again (e.g. when the database is down).
    # Starlette still logs the exception.
    response = HTMLResponse(_SERVER_ERROR_PAGE, status_code=500)
    apply_security_headers(request, response)
    return response


# Only CSS/images of the UI live here. Uploaded documents are never served statically.
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(uploads.router)
app.include_router(account.router)
app.include_router(notifications.router)
app.include_router(admin.router)


@app.get("/favicon.ico", include_in_schema=False)
def favicon_redirect() -> RedirectResponse:
    # Browsers request /favicon.ico by default; the icon itself lives under /static.
    return RedirectResponse("/static/favicon.svg", status_code=301)


@app.get("/healthz", include_in_schema=False)
def healthz(db: Session = Depends(get_db)):
    """Used by Docker and scripts/update.sh: the database answers and storage is writable."""
    try:
        db.execute(text("SELECT 1 FROM users LIMIT 1"))
        with tempfile.TemporaryFile(dir=settings.storage_dir):
            pass
    except Exception:
        logger.exception("health check failed")
        return JSONResponse({"status": "error"}, status_code=503)
    return {"status": "ok"}
