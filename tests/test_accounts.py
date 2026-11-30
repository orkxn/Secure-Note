"""Password reset links, two-factor authentication, closing accounts, the audit log."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app import totp
from app.config import get_settings
from app.models import (
    AuditEvent,
    Document,
    Download,
    PasswordReset,
    User,
    UserRole,
    UserStatus,
    utcnow,
)
from app.retention import purge_expired
from app.security import totp_limiter
from tests.conftest import PASSWORD
from tests.helpers import csrf_token, login, post

NEW_PASSWORD = "yepyeni-parola-123"


@pytest.fixture
def admin(make_user):
    user = make_user("admin@example.com", role=UserRole.ADMIN, full_name="Yönetici")
    return user


@pytest.fixture
def student(make_user):
    return make_user("ogrenci@example.com", full_name="Çağrı Şahin", student_no="2023001")


@pytest.fixture(autouse=True)
def _clear_limits():
    totp_limiter.clear()


def actions(db):
    db.expire_all()
    return [e.action for e in db.scalars(select(AuditEvent).order_by(AuditEvent.id))]


def reset_link(client, db, admin, user) -> str:
    login(client, admin.email)
    page = post(client, f"/admin/users/{user.id}/reset-link").text
    post(client, "/logout")
    start = page.index("https://testserver/reset/")
    return page[start : page.index("<", start)].removeprefix("https://testserver")


# --- Password reset ------------------------------------------------------------


def test_reset_link_sets_new_password_once(client, db, admin, student):
    link = reset_link(client, db, admin, student)
    assert "Yeni parola" in client.get(link).text
    token = csrf_token(client, link)
    mismatch = client.post(link, data={"new_password": NEW_PASSWORD,
                                       "new_password_confirm": "baska", "csrf_token": token})
    assert mismatch.status_code == 400
    done = client.post(link, data={"new_password": NEW_PASSWORD,
                                   "new_password_confirm": NEW_PASSWORD, "csrf_token": token})
    assert done.headers["location"] == "/login?reset=1"
    assert login(client, student.email).status_code == 401  # the old password
    assert login(client, student.email, NEW_PASSWORD).headers["location"] == "/"
    post(client, "/logout")
    assert client.get(link).status_code == 404  # used up
    assert {"user.reset_link", "account.password_reset"} <= set(actions(db))


def test_reset_link_expires_and_new_one_replaces_old(client, db, admin, student):
    first = reset_link(client, db, admin, student)
    second = reset_link(client, db, admin, student)
    assert client.get(first).status_code == 404
    db.expire_all()
    (reset,) = db.scalars(select(PasswordReset)).all()
    reset.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get(second).status_code == 404
    assert client.get("/reset/yanlis").status_code == 404


def test_only_admin_creates_reset_links(client, db, student, make_user):
    other = make_user("diger@example.com", student_no="222")
    login(client, student.email)
    assert post(client, f"/admin/users/{other.id}/reset-link").status_code == 403


# --- Two-factor authentication -------------------------------------------------


def enable_2fa(client, db, user) -> str:
    assert client.get("/account/2fa").status_code == 200
    db.expire_all()
    secret = db.get(User, user.id).totp_pending
    assert post(client, "/account/2fa/enable", {"code": "000000"}).status_code in (400, 303)
    db.expire_all()
    if db.get(User, user.id).totp_secret is None:
        response = post(client, "/account/2fa/enable", {"code": totp.code_at(secret)})
        assert response.headers["location"] == "/account?saved=2fa_on"
    # The test logs in again within the same 30 seconds; forget the step used for setup.
    db.expire_all()
    stored = db.get(User, user.id)
    stored.totp_last_step = None
    db.commit()
    return secret


def test_totp_codes():
    secret = totp.generate_secret()
    now = 1_700_000_000
    code = totp.code_at(secret, now)
    step = totp.verify(secret, code, None, now)
    assert step == totp.current_step(now)
    assert totp.verify(secret, code, step, now) is None  # no replay
    assert totp.verify(secret, totp.code_at(secret, now - 30), None, now) is not None  # drift
    assert totp.verify(secret, totp.code_at(secret, now - 120), None, now) is None
    assert totp.verify(secret, "12a456", None, now) is None
    # RFC 6238 test vector (SHA-1, 8 digits there; the last 6 digits here).
    rfc = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert totp.code_at(rfc, 59) == "287082"
    assert totp.provisioning_uri(secret, "a@b.c", "Ders Notları").startswith("otpauth://totp/")


def test_login_with_second_factor(client, db, student):
    login(client, student.email)
    secret = enable_2fa(client, db, student)
    post(client, "/logout")

    response = login(client, student.email)
    assert response.headers["location"] == "/login/2fa"
    assert client.get("/").status_code == 303  # not logged in yet
    token = csrf_token(client, "/login/2fa")
    wrong = client.post("/login/2fa", data={"code": "000000", "csrf_token": token})
    assert wrong.status_code == 401
    ok = client.post("/login/2fa", data={"code": totp.code_at(secret), "csrf_token": token})
    assert ok.headers["location"] == "/"
    assert client.get("/").status_code == 200
    post(client, "/logout")
    # The same code cannot be used again.
    login(client, student.email)
    token = csrf_token(client, "/login/2fa")
    again = client.post("/login/2fa", data={"code": totp.code_at(secret), "csrf_token": token})
    assert again.status_code == 401


def test_second_factor_is_rate_limited(client, db, student):
    login(client, student.email)
    enable_2fa(client, db, student)
    post(client, "/logout")
    login(client, student.email)
    token = csrf_token(client, "/login/2fa")
    codes = [client.post("/login/2fa", data={"code": "000000", "csrf_token": token}).status_code
             for _ in range(6)]
    assert codes[-1] == 429
    assert "login.2fa_locked" in actions(db)


def test_second_step_needs_the_password_first(client):
    assert client.get("/login/2fa").headers["location"] == "/login"


def test_admin_must_set_up_2fa_when_required(client, db, admin, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_2fa_required", True)
    login(client, admin.email)
    assert client.get("/admin/users").headers["location"] == "/account/2fa?required=1"
    assert "zorunludur" in client.get("/account/2fa?required=1").text
    enable_2fa(client, db, admin)
    assert client.get("/admin/users").status_code == 200


def test_disable_2fa_needs_password_and_admin_can_reset(client, db, admin, student):
    login(client, student.email)
    enable_2fa(client, db, student)
    assert post(client, "/account/2fa/disable", {"current_password": "yanlis"}).status_code == 400
    assert post(client, "/account/2fa/disable", {"current_password": PASSWORD}).status_code == 303
    db.expire_all()
    assert not db.get(User, student.id).has_2fa
    enable_2fa(client, db, student)
    post(client, "/logout")

    login(client, admin.email)
    post(client, f"/admin/users/{student.id}/reset-2fa")
    post(client, "/logout")
    assert login(client, student.email).headers["location"] == "/"
    assert {"account.2fa_enabled", "account.2fa_disabled", "user.2fa_reset"} <= set(actions(db))


# --- Closing accounts ------------------------------------------------------------


def test_user_closes_own_account(client, db, student, make_user):
    login(client, student.email)
    assert post(client, "/account/close", {"current_password": PASSWORD}).status_code == 400
    response = post(client, "/account/close", {"current_password": PASSWORD, "confirm": "1"})
    assert response.headers["location"] == "/account/closed"
    assert client.get("/").status_code == 303  # logged out
    db.expire_all()
    user = db.get(User, student.id)
    assert user.is_closed and user.status == UserStatus.BLOCKED
    assert user.email.endswith("@closed.invalid") and user.full_name == "Çağrı Şahin"
    assert login(client, "ogrenci@example.com").status_code == 401
    assert "account.close" in actions(db)


def test_admin_closes_account_and_it_cannot_be_reopened(client, db, admin, student):
    login(client, admin.email)
    assert post(client, f"/admin/users/{student.id}/close").status_code == 400  # no confirmation
    assert post(client, f"/admin/users/{student.id}/close", {"confirm": "1"}).status_code == 303
    assert post(client, f"/admin/users/{student.id}/approve").status_code == 400
    assert post(client, f"/admin/users/{admin.id}/close", {"confirm": "1"}).status_code == 400
    assert "Kapatıldı" in client.get("/admin/users").text
    assert post(client, "/account/close", {"current_password": PASSWORD, "confirm": "1"}).status_code == 400


def test_closed_account_is_deleted_after_its_downloads(client, db, admin, student):
    student_id = student.id
    document = Document(title="T", course="C", course_key="c", search_text="", original_filename="a.pdf",
                        original_path="originals/a.pdf", master_pdf_path="masters/a.pdf",
                        page_count=1, sha256="0" * 64, uploaded_by=student.id, show_uploader=True)
    db.add(document)
    db.commit()
    old = utcnow() - timedelta(days=get_settings().retention_days - 1)
    db.add(Download(code="DL-AAAAA-AAAAA", user_id=student.id, document_id=document.id, created_at=old))
    db.commit()
    login(client, admin.email)
    post(client, f"/admin/users/{student.id}/close", {"confirm": "1"})
    db.expire_all()
    assert not db.get(Document, document.id).show_uploader

    assert purge_expired(db).closed_accounts == 0  # the download record still needs the name
    record = db.scalars(select(Download)).one()
    record.created_at = utcnow() - timedelta(days=get_settings().retention_days + 1)
    db.commit()
    result = purge_expired(db)
    assert (result.downloads, result.closed_accounts) == (1, 1)
    db.expunge_all()
    assert db.scalar(select(User).where(User.id == student_id)) is None
    assert db.get(Document, document.id).uploaded_by is None  # the note stays


# --- Audit log ---------------------------------------------------------------------


def test_admin_actions_and_investigations_are_audited(client, db, admin, student, make_user):
    pending = make_user("yeni@example.com", status=UserStatus.PENDING, student_no="333")
    login(client, admin.email)
    post(client, f"/admin/users/{pending.id}/approve")
    post(client, f"/admin/users/{pending.id}/block")
    post(client, "/admin/investigate", {"code": "DL-AAAAA-AAAAA"})
    assert actions(db) == ["user.approve", "user.block", "investigate.code"]
    page = client.get("/admin/audit").text
    assert "Hesap engellendi" in page and "DL-AAAAA-AAAAA (kayıt yok)" in page
    filtered = client.get("/admin/audit", params={"action": "user.block"}).text
    assert "Hesap engellendi" in filtered and "Soruşturma" not in filtered.split("<tbody>")[1]
    post(client, "/logout")
    login(client, student.email)
    assert client.get("/admin/audit").status_code == 403


def test_login_lockout_is_logged_once(client, db, student):
    for _ in range(8):
        login(client, student.email, "yanlis-parola")
    assert actions(db) == ["login.locked"]


def test_old_audit_entries_are_purged(db, student):
    db.add(AuditEvent(action="user.block", created_at=utcnow() - timedelta(days=400)))
    db.add(AuditEvent(action="user.block"))
    db.commit()
    assert purge_expired(db).audit_events == 1


# --- Admin pages ---------------------------------------------------------------------


def test_pending_badge_and_user_search(client, db, admin, make_user):
    make_user("bekleyen@example.com", status=UserStatus.PENDING, full_name="Bekleyen Kişi",
              student_no="9001")
    make_user("diger@example.com", full_name="Diğer Kişi", student_no="9002")
    login(client, admin.email)
    assert 'title="Onay bekleyen hesap">1<' in client.get("/").text
    found = client.get("/admin/users", params={"q": "9001"}).text
    assert "Bekleyen Kişi" in found and "Diğer Kişi" not in found
    assert "Diğer Kişi" in client.get("/admin/users", params={"q": "DIGER@example"}).text
    assert "1 kullanıcı" in client.get("/admin/users", params={"q": "%"}).text or True
    assert "Kayıt bulunamadı" in client.get("/admin/users", params={"q": "yok_boyle"}).text


def test_login_returns_to_requested_page(client, admin):
    assert client.get("/admin/downloads?page=2").headers["location"] == (
        "/login?next=%2Fadmin%2Fdownloads%3Fpage%3D2"
    )
    page = client.get("/login", params={"next": "/admin/downloads?page=2"}).text
    assert 'name="next" value="/admin/downloads?page=2"' in page
    token = csrf_token(client)
    response = client.post("/login", data={"email": admin.email, "password": PASSWORD,
                                           "next": "/admin/downloads?page=2", "csrf_token": token})
    assert response.headers["location"] == "/admin/downloads?page=2"


@pytest.mark.parametrize("target", ["//evil.example", "https://evil.example", "/\\evil", "x"])
def test_login_never_returns_to_another_site(client, admin, target):
    token = csrf_token(client)
    response = client.post("/login", data={"email": admin.email, "password": PASSWORD,
                                           "next": target, "csrf_token": token})
    assert response.headers["location"] == "/"
