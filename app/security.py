"""Security helpers: passwords, sessions, CSRF, rate limiting and authorization dependencies."""

import hashlib
import hmac
import ipaddress
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable, Hashable
from datetime import timedelta
from urllib.parse import urlsplit

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import User, UserSession, UserStatus, utcnow

# --- Passwords ---------------------------------------------------------------

MIN_PASSWORD_LENGTH = 10
MAX_PASSWORD_LENGTH = 128  # bounds the work an anonymous request can cause

# argon2-cffi's PasswordHasher uses argon2id with OWASP-recommended defaults.
_hasher = PasswordHasher()
# Verified when the e-mail is unknown, so response time does not reveal which accounts exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(32))


class PasswordPolicyError(ValueError):
    pass


def normalize_email(email: str) -> str:
    return email.strip().lower()


_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")


def is_valid_email(email: str) -> bool:
    return len(email) <= 255 and _EMAIL_RE.fullmatch(email) is not None


def validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"Parola en az {MIN_PASSWORD_LENGTH} karakter olmalıdır.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"Parola en fazla {MAX_PASSWORD_LENGTH} karakter olabilir.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """True when the hash was made with weaker parameters than the current defaults."""
    return _hasher.check_needs_rehash(password_hash)


def authenticate(db: Session, email: str, password: str) -> User | None:
    """Return the user if the credentials are correct (regardless of account status)."""
    if len(password) > MAX_PASSWORD_LENGTH:
        return None
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None:
        verify_password(_DUMMY_HASH, password)
        return None
    if not verify_password(user.password_hash, password):
        return None
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    return user


# --- Signed cookies ----------------------------------------------------------

SESSION_COOKIE = "session"
CSRF_SEED_COOKIE = "csrf_seed"
_TOUCH_INTERVAL = timedelta(minutes=1)


def _mac(purpose: str, value: str) -> str:
    # `purpose` separates the uses of SECRET_KEY: a MAC made for one cannot be replayed as another.
    key = get_settings().secret_key.encode()
    return hmac.new(key, f"{purpose}:{value}".encode(), hashlib.sha256).hexdigest()


def sign(purpose: str, value: str) -> str:
    return f"{value}.{_mac(purpose, value)}"


def unsign(purpose: str, signed: str | None) -> str | None:
    if not signed or "." not in signed:
        return None
    value, signature = signed.rsplit(".", 1)
    if not hmac.compare_digest(signature.encode(), _mac(purpose, value).encode()):
        return None
    return value


def set_cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="lax",
    )


def delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(
        name, path="/", httponly=True, secure=get_settings().cookie_secure, samesite="lax"
    )


# --- Server-side sessions ----------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(db: Session, response: Response, request: Request, user: User) -> None:
    """Create a fresh session (a new token on every login prevents session fixation)."""
    settings = get_settings()
    now = utcnow()
    old: UserSession | None = getattr(request.state, "session", None)
    if old is not None:
        db.delete(old)
    db.execute(delete(UserSession).where(UserSession.expires_at <= now))

    token = secrets.token_urlsafe(32)
    lifetime = timedelta(days=settings.session_max_days)
    db.add(
        UserSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            created_at=now,
            last_seen_at=now,
            expires_at=now + lifetime,
        )
    )
    user.last_login_at = now
    db.commit()
    set_cookie(
        response, SESSION_COOKIE, sign("session", token), max_age=int(lifetime.total_seconds())
    )
    delete_cookie(response, CSRF_SEED_COOKIE)


def end_session(db: Session, response: Response, request: Request) -> None:
    session: UserSession | None = getattr(request.state, "session", None)
    if session is not None:
        db.delete(session)
        db.commit()
    delete_cookie(response, SESSION_COOKIE)


def end_all_sessions(db: Session, user_id: int) -> None:
    """Log a user out everywhere. The caller commits."""
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))


def _find_session(db: Session, token: str) -> UserSession | None:
    session = db.scalar(select(UserSession).where(UserSession.token_hash == _token_hash(token)))
    if session is None:
        return None
    now = utcnow()
    idle_limit = timedelta(minutes=get_settings().session_idle_minutes)
    if now >= session.expires_at or now - session.last_seen_at >= idle_limit:
        db.delete(session)
        db.commit()
        return None
    if now - session.last_seen_at >= _TOUCH_INTERVAL:
        session.last_seen_at = now
        db.commit()
    return session


def load_session(request: Request, db: Session = Depends(get_db)) -> None:
    """Resolve the session cookie and derive the CSRF token for this request."""
    token = unsign("session", request.cookies.get(SESSION_COOKIE))
    session = _find_session(db, token) if token else None
    request.state.session = session
    request.state.user = session.user if session else None
    request.state.pending_users = 0

    if session is not None:
        user = session.user
        if user.is_admin and user.is_active:
            # Shown next to "Kullanıcılar" in the admin menu.
            # Accounts still confirming their e-mail address cannot be approved yet.
            waiting = [User.status == UserStatus.PENDING]
            if get_settings().mail_enabled:
                waiting.append(User.email_verified_at.is_not(None))
            request.state.pending_users = db.scalar(
                select(func.count()).select_from(User).where(*waiting)
            )
        request.state.csrf_token = _mac("csrf", token)
        return

    # Anonymous visitors (login/register forms): the token is bound to a signed random cookie.
    seed = unsign("csrf-seed", request.cookies.get(CSRF_SEED_COOKIE))
    if seed is None:
        seed = secrets.token_urlsafe(32)
        request.state.new_csrf_seed = sign("csrf-seed", seed)
    request.state.csrf_token = _mac("csrf", seed)


# --- CSRF --------------------------------------------------------------------

CSRF_FIELD = "csrf_token"
CSRF_EXEMPT_PREFIX = "/unsubscribe/"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


async def csrf_protect(request: Request, _: None = Depends(load_session)) -> None:
    """App-wide dependency, so no POST endpoint can forget the check."""
    if request.method in _SAFE_METHODS:
        return
    # Unsubscribe links in e-mails: mail programs post to them without a form (RFC 8058).
    # The secret token in the path proves the request may act; a forged one changes nothing.
    if request.url.path.startswith(CSRF_EXEMPT_PREFIX):
        return
    form = await request.form()
    sent = form.get(CSRF_FIELD)
    expected: str = request.state.csrf_token
    if not isinstance(sent, str) or not hmac.compare_digest(sent.encode(), expected.encode()):
        raise HTTPException(
            status_code=403, detail="Form doğrulanamadı. Sayfayı yenileyip tekrar deneyin."
        )


# --- Authorization -----------------------------------------------------------


class LoginRequired(Exception):
    """Handled in main.py by redirecting to the login page (and back afterwards)."""

    def __init__(self, next_path: str | None = None) -> None:
        super().__init__()
        self.next_path = next_path


class TwoFactorSetupRequired(Exception):
    """Handled in main.py by redirecting to the 2FA setup page."""


def safe_next(value: str | None) -> str | None:
    """A local path to return to after login, or None. Refuses other sites ("//x", "/\\x")."""
    if not value or len(value) > 500 or not value.startswith("/"):
        return None
    if value.startswith("//") or "\\" in value or not value.isprintable():
        return None
    return value


def require_active_user(request: Request) -> User:
    user: User | None = getattr(request.state, "user", None)
    if user is None:
        next_path = None
        if request.method == "GET":
            next_path = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(safe_next(next_path))
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Hesabınız aktif değil.")
    return user


def require_admin(user: User = Depends(require_active_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status_code=403, detail="Bu sayfaya erişim yetkiniz yok.")
    if get_settings().admin_2fa_required and not user.has_2fa:
        raise TwoFactorSetupRequired()
    return user


def reject_other_sites(request: Request) -> None:
    """For GET endpoints that change state: refuse links and embeds on other websites.

    Browsers state the origin of a navigation in Sec-Fetch-Site ("none" means typed,
    bookmarked or opened by another program). Without that header (old browsers, or
    plain HTTP) the Referer is checked; if both are missing the request is allowed.
    """
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None:
        allowed = fetch_site in ("same-origin", "none")
    else:
        referer = request.headers.get("referer")
        allowed = referer is None or (
            urlsplit(referer).netloc.lower() == request.url.netloc.lower()
        )
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail="Bu bağlantı başka bir siteden açıldı. "
            "Dosyayı ana sayfadaki listeden indirin.",
        )


# --- Rate limiting -----------------------------------------------------------


class RateLimiter:
    """Sliding-window limiter kept in memory.

    Good for a single server process. It resets on restart; with several
    processes it would have to move to the database or Redis.
    """

    def __init__(
        self, limit: int, window_seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.limit = limit
        self.window = window_seconds
        self._clock = clock
        self._hits: dict[Hashable, deque[float]] = {}
        self._lock = threading.Lock()
        self._next_sweep = clock() + window_seconds

    def hit(self, key: Hashable) -> bool:
        """Record an attempt. Returns False (and records nothing) if the limit is reached.

        Checking and recording happen under one lock, so parallel requests cannot
        slip past the limit.
        """
        with self._lock:
            now = self._clock()
            self._sweep(now)
            hits = self._hits.setdefault(key, deque())
            while hits and now - hits[0] >= self.window:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(now)
            return True

    def undo(self, key: Hashable) -> None:
        """Take back the latest attempt, for attempts that should not count after all."""
        with self._lock:
            hits = self._hits.get(key)
            if hits:
                hits.pop()

    def reset(self, key: Hashable) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()

    def _sweep(self, now: float) -> None:
        # Drop idle keys now and then so memory does not grow without bound.
        if now < self._next_sweep:
            return
        for key in [k for k, v in self._hits.items() if not v or now - v[-1] >= self.window]:
            del self._hits[key]
        self._next_sweep = now + self.window


# 5 failed logins per 15 minutes per (IP, e-mail). A successful login clears the counter.
login_limiter = RateLimiter(limit=5, window_seconds=15 * 60)

# Wider per-IP limits against password spraying and sign-up floods. They are generous
# because a whole school or dormitory may share one public address.
login_ip_limiter = RateLimiter(limit=50, window_seconds=15 * 60)
register_ip_limiter = RateLimiter(limit=30, window_seconds=60 * 60)


# Current-password checks on the account page, per user (e.g. someone at an open session).
password_check_limiter = RateLimiter(limit=5, window_seconds=15 * 60)


# Upload attempts of one student (each may start a document conversion).
upload_limiter = RateLimiter(limit=20, window_seconds=60 * 60)

# Wrong two-factor codes, per user (the password was already right).
totp_limiter = RateLimiter(limit=5, window_seconds=15 * 60)
# Confirmation e-mails: each one costs relay quota and lands in someone's inbox.
verify_mail_limiter = RateLimiter(limit=3, window_seconds=60 * 60)
# "Şifremi unuttum": a few mails per address, and a wider cap per IP against address scanning.
reset_mail_limiter = RateLimiter(limit=3, window_seconds=60 * 60)
reset_mail_ip_limiter = RateLimiter(limit=10, window_seconds=60 * 60)


# --- Second login step (2FA) --------------------------------------------------

MFA_COOKIE = "mfa_pending"
MFA_MAX_AGE = 5 * 60


def _password_tag(user: User) -> str:
    # Ties a pending login to the current password: changing it cancels the pending step.
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def begin_second_step(response: Response, user: User, next_path: str | None) -> None:
    value = f"{user.id}:{int(time.time())}:{_password_tag(user)}:{next_path or ''}"
    set_cookie(response, MFA_COOKIE, sign("mfa", value), max_age=MFA_MAX_AGE)


def pending_second_step(db: Session, request: Request) -> tuple[User, str | None] | None:
    """The user whose password was accepted in the last few minutes, and where to go next."""
    value = unsign("mfa", request.cookies.get(MFA_COOKIE))
    if value is None:
        return None
    user_id, issued, tag, next_path = value.split(":", 3)
    if not (user_id.isdigit() and issued.isdigit()) or time.time() - int(issued) > MFA_MAX_AGE:
        return None
    user = db.get(User, int(user_id))
    if user is None or not user.is_active or not user.has_2fa or tag != _password_tag(user):
        return None
    return user, safe_next(next_path)


def client_ip(request: Request) -> str:
    """The visitor's IP, used for rate limits and download records."""
    header = get_settings().client_ip_header
    if not header:
        # Direct connection, or X-Forwarded-For already applied by uvicorn.
        return request.client.host if request.client else "unknown"
    # No fallback to request.client here: behind Cloudflare it may come from an
    # X-Forwarded-For value that the visitor wrote.
    values = request.headers.getlist(header)
    if len(values) != 1 or "%" in values[0]:  # "%": IPv6 zone id, free text
        return "unknown"
    try:
        return str(ipaddress.ip_address(values[0].strip()))
    except ValueError:
        return "unknown"
