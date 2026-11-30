"""Request body size limit.

The CSRF check parses every posted form, also from anonymous visitors, so the size
must be bounded before the body is read.
"""

from starlette.exceptions import HTTPException
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings
from app.security import SESSION_COOKIE, unsign

MAX_FORM_BYTES = 64 * 1024
UPLOAD_PATHS = {"/upload", "/admin/investigate"}
_UPLOAD_OVERHEAD = 256 * 1024  # multipart framing and the other form fields


def _has_signed_session(headers: dict[bytes, bytes]) -> bool:
    """True if the request carries a session cookie that this server signed.

    Only a logged-in visitor can have one, so anonymous requests cannot make the server
    receive (and parse) uploads of up to MAX_UPLOAD_MB. Whether the session is still valid
    is checked later, as for every request.
    """
    cookies = cookie_parser(headers.get(b"cookie", b"").decode("latin-1"))
    return unsign("session", cookies.get(SESSION_COOKIE)) is not None


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = dict(scope["headers"])
        limit = MAX_FORM_BYTES
        if scope["path"] in UPLOAD_PATHS and _has_signed_session(headers):
            limit = get_settings().max_upload_bytes + _UPLOAD_OVERHEAD
        declared = headers.get(b"content-length", b"")
        too_large = declared.isdigit() and int(declared) > limit
        received = 0

        async def limited_receive() -> Message:
            nonlocal received
            if too_large:
                raise HTTPException(status_code=413, detail="Gönderilen veri çok büyük.")
            message = await receive()
            # Count the real bytes too: Content-Length may be absent (chunked requests).
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413, detail="Gönderilen veri çok büyük.")
            return message

        await self.app(scope, limited_receive, send)
