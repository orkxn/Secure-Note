"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.config import get_settings
from app.limits import BodySizeLimitMiddleware
from app.routers import account, admin, auth, documents
from app.security import CSRF_SEED_COOKIE, LoginRequired, csrf_protect, set_cookie
from app.templating import BASE_DIR, templates

settings = get_settings()

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings.ensure_storage_dirs()
    yield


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
    for name, value in SECURITY_HEADERS.items():
        # The development-only API docs load scripts from a CDN, which the CSP would block.
        if name == "Content-Security-Policy" and settings.debug and request.url.path == "/docs":
            continue
        response.headers.setdefault(name, value)
    if not request.url.path.startswith("/static/"):
        # Pages contain personal data: do not keep them in browser or proxy caches.
        response.headers.setdefault("Cache-Control", "no-store")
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
async def login_required_handler(_request: Request, _exc: LoginRequired):
    return RedirectResponse("/login", status_code=303)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    defaults = {404: "Sayfa bulunamadı.", 405: "Bu işlem desteklenmiyor."}
    return _error_page(request, exc.status_code, defaults.get(exc.status_code, str(exc.detail)))


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, _exc: RequestValidationError):
    # The default response lists internal field names; show a generic message instead.
    return _error_page(request, 400, "Geçersiz istek.")


# Only CSS/images of the UI live here. Uploaded documents are never served statically.
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")

app.include_router(auth.router)
app.include_router(documents.router)
app.include_router(account.router)
app.include_router(admin.router)


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict[str, str]:
    return {"status": "ok"}
