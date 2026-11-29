import hashlib
import re
from datetime import timedelta

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.config import get_settings
from app.headers import SECURITY_HEADERS
from app.main import app
from app.models import User, UserSession, UserStatus, utcnow
from app.security import RateLimiter, client_ip, verify_password
from app.templating import BASE_DIR
from tests.helpers import csrf_token, login, post

REGISTRATION = {
    "full_name": "Ali  Veli",
    "email": "Ali@Example.com",
    "student_no": "20230001",
    "password": "uzun-bir-parola",
    "password_confirm": "uzun-bir-parola",
    "kvkk": "1",
}


def register(client, **overrides):
    return post(client, "/register", {**REGISTRATION, **overrides}, token_page="/register")


def all_users(db):
    db.expire_all()
    return db.scalars(select(User)).all()


# --- Registration ------------------------------------------------------------


def test_register_creates_pending_user(client, db):
    response = register(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/register/done"
    (user,) = all_users(db)
    assert user.email == "ali@example.com"
    assert user.full_name == "Ali Veli"
    assert user.status == UserStatus.PENDING
    assert not user.is_admin
    assert user.kvkk_accepted_at is not None
    assert verify_password(user.password_hash, "uzun-bir-parola")


def test_register_ignores_injected_role_and_status(client, db):
    register(client, role="admin", status="active")
    (user,) = all_users(db)
    assert not user.is_admin
    assert user.status == UserStatus.PENDING


def test_register_validation(client, db):
    bad_inputs = [
        {"kvkk": ""},
        {"student_no": ""},
        {"email": "not-an-email"},
        {"password": "kisa", "password_confirm": "kisa"},
        {"password_confirm": "baska-bir-parola"},
        {"full_name": "A"},
    ]
    for overrides in bad_inputs:
        assert register(client, **overrides).status_code == 400, overrides
    assert all_users(db) == []


def test_register_does_not_reveal_existing_accounts(client, db):
    first = register(client)
    same_email = register(client, student_no="999999")
    same_number = register(client, email="other@example.com")
    for response in (same_email, same_number):
        assert response.status_code == first.status_code
        assert response.headers["location"] == first.headers["location"]
    assert len(all_users(db)) == 1


# --- Login / logout ----------------------------------------------------------


def test_login_and_logout(client, db, make_user):
    make_user()
    response = login(client, "OGRENCI@example.com ")
    assert response.status_code == 303
    cookie = next(
        c for c in response.headers.get_list("set-cookie") if c.startswith("session=")
    ).lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/").status_code == 200

    old_cookie = client.cookies.get("session")
    assert post(client, "/logout").status_code == 303
    assert db.scalars(select(UserSession)).all() == []
    # The old cookie is useless once the server-side session is gone.
    client.cookies.set("session", old_cookie)
    assert client.get("/").headers["location"] == "/login"


def test_database_does_not_store_session_token(client, db, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    token = client.cookies.get("session").split(".")[0]
    (session,) = db.scalars(select(UserSession)).all()
    assert session.token_hash != token


def test_login_error_is_generic(client, make_user):
    make_user()
    wrong_password = login(client, "ogrenci@example.com", "yanlis-parola")
    unknown_email = login(client, "yok@example.com", "yanlis-parola")
    for response in (wrong_password, unknown_email):
        assert response.status_code == 401
        assert "E-posta veya parola hatalı." in response.text
        assert "session" not in client.cookies


def test_pending_and_blocked_users_get_no_session(client, db, make_user):
    make_user("p@example.com", status=UserStatus.PENDING)
    make_user("b@example.com", status=UserStatus.BLOCKED)
    for email, text in (("p@example.com", "onaylanmadı"), ("b@example.com", "engellenmiş")):
        response = login(client, email)
        assert response.status_code == 403
        assert text in response.text
    assert db.scalars(select(UserSession)).all() == []
    # With a wrong password the account status is not revealed.
    assert "onaylanmadı" not in login(client, "p@example.com", "yanlis-parola").text


def test_tampered_session_cookie_is_rejected(client, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    token, signature = client.cookies.get("session").split(".")
    client.cookies.clear()
    client.cookies.set("session", f"{token}x.{signature}")
    assert client.get("/").headers["location"] == "/login"


def test_session_expires_when_idle(client, db, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    session = db.scalars(select(UserSession)).one()
    session.last_seen_at = utcnow() - timedelta(hours=8, minutes=1)
    db.commit()
    assert client.get("/").headers["location"] == "/login"


def test_session_has_absolute_expiry(client, db, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    session = db.scalars(select(UserSession)).one()
    session.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get("/").headers["location"] == "/login"


# --- CSRF --------------------------------------------------------------------


def test_post_without_csrf_token_is_rejected(client, db, make_user):
    make_user()
    credentials = {"email": "ogrenci@example.com", "password": "uzun-bir-parola"}
    csrf_token(client)
    assert client.post("/login", data=credentials).status_code == 403
    assert client.post("/login", data={**credentials, "csrf_token": "0" * 64}).status_code == 403
    assert client.post("/register", data=REGISTRATION).status_code == 403
    assert db.scalars(select(UserSession)).all() == []


def test_csrf_token_from_another_visitor_is_rejected(client, make_user):
    make_user()
    foreign = csrf_token(client)
    client.cookies.clear()
    csrf_token(client)
    response = client.post(
        "/login",
        data={"email": "ogrenci@example.com", "password": "uzun-bir-parola", "csrf_token": foreign},
    )
    assert response.status_code == 403


def test_logged_in_post_requires_session_bound_token(client, make_user):
    make_user()
    anonymous_token = csrf_token(client)
    login(client, "ogrenci@example.com")
    assert client.post("/logout", data={"csrf_token": anonymous_token}).status_code == 403
    assert client.get("/").status_code == 200


# --- Rate limiting -----------------------------------------------------------


def test_login_rate_limit(client, make_user):
    make_user()
    for _ in range(5):
        assert login(client, "ogrenci@example.com", "yanlis-parola").status_code == 401
    # Even the correct password is refused while the limit is active.
    assert login(client, "ogrenci@example.com").status_code == 429
    # The limit is per e-mail (and IP), so other accounts are unaffected.
    make_user("diger@example.com")
    assert login(client, "diger@example.com").status_code == 303


def test_successful_login_resets_counter(client, make_user):
    make_user()
    for _ in range(2):
        for _ in range(4):
            login(client, "ogrenci@example.com", "yanlis-parola")
        assert login(client, "ogrenci@example.com").status_code == 303
        post(client, "/logout")


def test_rate_limiter_window():
    now = [0.0]
    limiter = RateLimiter(limit=2, window_seconds=10, clock=lambda: now[0])
    assert limiter.hit("a") and limiter.hit("a")
    assert not limiter.hit("a")
    assert limiter.hit("b")
    now[0] = 10.0
    assert limiter.hit("a")


def test_ip_limit_stops_password_spraying(client, make_user):
    make_user()
    for number in range(50):
        assert login(client, f"u{number}@example.com", "yanlis-parola").status_code == 401
    assert login(client, "u50@example.com", "yanlis-parola").status_code == 429
    assert login(client, "ogrenci@example.com").status_code == 429


def test_successful_and_refused_logins_do_not_fill_ip_quota(client, make_user):
    make_user()
    for _ in range(60):
        assert login(client, "ogrenci@example.com").status_code == 303
        post(client, "/logout")
    # One account being hammered is stopped by its own limit, not at the IP's expense.
    for _ in range(60):
        login(client, "kurban@example.com", "yanlis-parola")
    assert login(client, "ogrenci@example.com").status_code == 303


def test_own_login_does_not_clear_ip_failures(client, make_user):
    make_user()
    for number in range(49):
        login(client, f"u{number}@example.com", "yanlis-parola")
    assert login(client, "ogrenci@example.com").status_code == 303
    post(client, "/logout")
    assert login(client, "u49@example.com", "yanlis-parola").status_code == 401
    assert login(client, "u50@example.com", "yanlis-parola").status_code == 429


def test_registration_ip_limit(client, db):
    for _ in range(40):  # invalid forms do not count
        register(client, kvkk="")
    for number in range(30):
        response = register(client, email=f"u{number}@example.com", student_no=f"N{number:04}")
        assert response.status_code == 303
    assert register(client, email="son@example.com", student_no="N9999").status_code == 429
    assert len(all_users(db)) == 30


# --- Pages -------------------------------------------------------------------


def test_kvkk_page_discloses_marking_and_logging(client):
    text = client.get("/kvkk").text
    assert "kişiye özel" in text
    assert "loglanır" in text


def test_security_headers(client):
    headers = client.get("/login").headers
    assert "default-src 'none'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["referrer-policy"] == "same-origin"
    assert headers["cache-control"] == "no-store"


def test_security_headers_on_every_kind_of_response(client):
    responses = {
        "page": client.get("/login"),
        "redirect": client.get("/"),
        "not found": client.get("/yok"),
        "bad method": client.delete("/login"),
        "csrf failure": client.post("/login", data={}),
        "too large": client.post("/login", data={"email": "a" * 100_000}),
        "static": client.get("/static/style.css"),
    }
    for name, response in responses.items():
        for header, value in SECURITY_HEADERS.items():
            assert response.headers.get(header.lower()) == value, (name, header)
        assert response.headers["strict-transport-security"] == "max-age=31536000", name


def test_favicon_is_served_for_browsers(client):
    response = client.get("/favicon.ico")
    assert response.status_code == 301
    icon = client.get(response.headers["location"])
    assert icon.status_code == 200
    assert icon.headers["content-type"].startswith("image/svg+xml")
    assert 'rel="icon"' in client.get("/login").text


def test_csp_allows_same_origin_requests_only(client):
    csp = client.get("/login").headers["content-security-policy"]
    assert "connect-src 'self'" in csp
    assert "default-src 'none'" in csp


def test_static_files_are_versioned_by_content(client):
    page = client.get("/login").text
    for name in ("style.css", "favicon.svg"):
        content = (BASE_DIR / "static" / name).read_bytes()
        url = f"/static/{name}?v={hashlib.sha256(content).hexdigest()[:12]}"
        assert url in page
        assert client.get(url).status_code == 200


def test_no_hsts_over_plain_http(client):
    response = client.get("http://testserver/login")
    assert "strict-transport-security" not in response.headers


def test_server_error_is_generic_and_has_headers(db):
    def boom():
        raise RuntimeError("secret internal detail /app/storage")

    app.add_api_route("/test-boom", boom)
    try:
        with TestClient(app, base_url="https://testserver", raise_server_exceptions=False) as c:
            response = c.get("/test-boom")
    finally:
        app.router.routes.pop()
    assert response.status_code == 500
    assert "secret" not in response.text and "Traceback" not in response.text
    for header, value in SECURITY_HEADERS.items():
        assert response.headers.get(header.lower()) == value, header
    assert response.headers["cache-control"] == "no-store"


@pytest.fixture
def behind_cloudflare(client, monkeypatch):
    """The real setup: uvicorn trusts every proxy (FORWARDED_ALLOW_IPS=*)."""
    monkeypatch.setattr(get_settings(), "client_ip_header", "CF-Connecting-IP")
    proxied = ProxyHeadersMiddleware(app, trusted_hosts="*")
    with TestClient(proxied, base_url="https://testserver", follow_redirects=False) as c:
        yield c


def spray(client, number, headers):
    token = csrf_token(client)
    data = {"email": f"u{number}@example.com", "password": "yanlis-parola", "csrf_token": token}
    return client.post("/login", data=data, headers=headers).status_code


def test_faked_forwarded_for_cannot_bypass_ip_limit(behind_cloudflare):
    # What Cloudflare delivers when the visitor sends their own X-Forwarded-For.
    def headers(number):
        return {
            "x-forwarded-for": f"10.0.{number}.1, 203.0.113.7",
            "cf-connecting-ip": "203.0.113.7",
        }

    for number in range(50):
        assert spray(behind_cloudflare, number, headers(number)) == 401
    assert spray(behind_cloudflare, 50, headers(50)) == 429
    # Another visitor is not affected.
    assert spray(behind_cloudflare, 51, {"cf-connecting-ip": "198.51.100.9"}) == 401


@pytest.mark.parametrize(
    ("header", "values", "expected"),
    [
        (None, ["203.0.113.7"], "testclient"),  # not configured: header is ignored
        ("CF-Connecting-IP", ["203.0.113.7"], "203.0.113.7"),
        ("CF-Connecting-IP", ["2001:DB8:0:0::1"], "2001:db8::1"),
        ("CF-Connecting-IP", [], "unknown"),
        ("CF-Connecting-IP", ["not-an-ip"], "unknown"),
        ("CF-Connecting-IP", ["203.0.113.7, 10.0.0.1"], "unknown"),
        ("CF-Connecting-IP", ["203.0.113.7", "10.0.0.1"], "unknown"),
        ("CF-Connecting-IP", ["fe80::1%" + "x" * 80], "unknown"),
    ],
)
def test_client_ip(monkeypatch, header, values, expected):
    monkeypatch.setattr(get_settings(), "client_ip_header", header)
    scope = {
        "type": "http",
        "headers": [(b"cf-connecting-ip", v.encode()) for v in values],
        "client": ("testclient", 1),
    }
    assert client_ip(Request(scope)) == expected


def test_templates_are_compatible_with_the_csp():
    pattern = re.compile(r"<script|<style|\sstyle=|\son[a-z]+=|javascript:", re.IGNORECASE)
    for template in (BASE_DIR / "templates").rglob("*.html"):
        assert not pattern.search(template.read_text(encoding="utf-8")), template.name


def test_user_input_is_escaped(client):
    response = register(client, full_name="<script>alert(1)</script>", kvkk="")
    assert "<script>alert(1)</script>" not in response.text
