"""Security response headers. See MIMARI.md section 10."""

from fastapi import Request, Response

from app.config import get_settings

SECURITY_HEADERS = {
    # Nothing is allowed unless listed. The pages use no JavaScript and no inline styles.
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    # For browsers that ignore frame-ancestors.
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
# One year. Only sent over HTTPS; subdomains are left alone on purpose.
HSTS = "max-age=31536000"


def apply_security_headers(request: Request, response: Response) -> None:
    # The development-only API docs load scripts from a CDN, which the CSP would block.
    skip_csp = get_settings().debug and request.url.path == "/docs"
    for name, value in SECURITY_HEADERS.items():
        if not (skip_csp and name == "Content-Security-Policy"):
            response.headers.setdefault(name, value)
    if request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", HSTS)
    if not request.url.path.startswith("/static/"):
        # Pages contain personal data: do not keep them in browser or proxy caches.
        response.headers.setdefault("Cache-Control", "no-store")
