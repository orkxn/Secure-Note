"""Confirming the e-mail address at registration."""

import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import User, UserRole, UserStatus, utcnow
from app.retention import purge_expired
from tests.conftest import MAIL_BASE_URL, PASSWORD
from tests.helpers import login, post
from tests.test_auth import REGISTRATION, register


def verify_link(message) -> str:
    match = re.search(rf"{re.escape(MAIL_BASE_URL)}(/verify-email/\S+)", message.get_content())
    assert match, message.get_content()
    return match.group(1)



def new_user(db) -> User:
    db.expire_all()
    return db.scalars(select(User).where(User.email == "ali@example.com")).one()


@pytest.fixture
def admin(make_user):
    return make_user("admin@example.com", role=UserRole.ADMIN, full_name="Yönetici")


# --- Registration ---------------------------------------------------------------


def test_registration_sends_confirmation_and_approval_waits_for_it(client, db, outbox, admin):
    assert register(client).headers["location"] == "/register/done"
    assert "doğrulama bağlantısı gönderdik" in client.get("/register/done").text
    [message] = outbox
    assert message["To"] == "ali@example.com"
    user = new_user(db)
    assert user.status == UserStatus.PENDING and not user.email_verified

    login(client, admin.email)
    page = client.get("/admin/users").text
    assert "Doğrulanmadı" in page and re.search(r'<button type="submit" disabled', page)
    # The badge counts only accounts an admin can act on.
    assert 'title="Onay bekleyen hesap"' not in client.get("/").text
    response = post(client, f"/admin/users/{user.id}/approve", token_page="/admin/users")
    assert response.status_code == 400 and "doğrulanmadan" in response.text
    post(client, "/logout", token_page="/")

    page = client.get(verify_link(message))
    assert page.status_code == 200 and "yönetici onayından sonra" in page.text
    assert new_user(db).email_verified

    login(client, admin.email)
    assert 'title="Onay bekleyen hesap"' in client.get("/").text
    response = post(client, f"/admin/users/{user.id}/approve", token_page="/admin/users")
    assert response.status_code == 303
    assert new_user(db).status == UserStatus.ACTIVE


def test_duplicate_registration_sends_nothing(client, outbox, make_user):
    make_user("ali@example.com")
    assert register(client).headers["location"] == "/register/done"
    assert outbox == []


def test_without_mail_nothing_changes(client, db, admin):
    register(client)
    user = new_user(db)
    login(client, admin.email)
    assert "Doğrulanmadı" not in client.get("/admin/users").text
    response = post(client, f"/admin/users/{user.id}/approve", token_page="/admin/users")
    assert response.status_code == 303


def test_login_before_confirming_sends_the_link_again(client, db, outbox):
    register(client)
    assert len(outbox) == 1
    for _ in range(2):
        response = login(client, "ali@example.com")
        assert response.status_code == 403 and "yeniden gönderdik" in response.text
    assert len(outbox) == 3
    response = login(client, "ali@example.com")  # 3 mails an hour at most
    assert response.status_code == 403 and "bir saat sonra" in response.text
    assert len(outbox) == 3
    # A wrong password reveals nothing and sends nothing.
    assert login(client, "ali@example.com", "yanlis-parola").status_code == 401
    assert len(outbox) == 3


def test_confirmed_pending_account_waits_for_admin(client, db, outbox):
    register(client)
    client.get(verify_link(outbox[0]))
    response = login(client, "ali@example.com")
    assert response.status_code == 403 and "henüz onaylanmadı" in response.text
    assert len(outbox) == 1


def test_unconfirmed_registrations_are_deleted_after_a_week(db, outbox, make_user):
    old = utcnow() - timedelta(days=8)
    make_user("eski@example.com", status=UserStatus.PENDING, created_at=old)
    make_user("dogrulanmis@example.com", status=UserStatus.PENDING, created_at=old,
              email_verified_at=old)
    make_user("yeni@example.com", status=UserStatus.PENDING)
    make_user("aktif@example.com", created_at=old)  # approved before the rule: kept
    purge_expired(db)
    db.expire_all()
    left = set(db.scalars(select(User.email)))
    assert left == {"dogrulanmis@example.com", "yeni@example.com", "aktif@example.com"}


def test_without_mail_old_applications_are_kept(db, make_user):
    make_user("eski@example.com", status=UserStatus.PENDING,
              created_at=utcnow() - timedelta(days=30))
    purge_expired(db)
    assert db.scalars(select(User.email)).all() == ["eski@example.com"]


def test_changing_email_sends_confirmation(client, db, outbox, make_user):
    user = make_user("ogrenci@example.com", email_verified_at=utcnow())
    login(client, user.email)
    response = post(
        client, "/account/email",
        {"email": "yeni@example.com", "current_password": PASSWORD}, token_page="/account",
    )
    assert response.headers["location"] == "/account?saved=email_sent"
    [message] = outbox
    assert message["To"] == "yeni@example.com"
    client.get(verify_link(message))
    db.expire_all()
    assert db.get(User, user.id).email_verified


def test_registration_form_still_rejects_bad_input(client, outbox):
    response = post(client, "/register", {**REGISTRATION, "email": "x"}, token_page="/register")
    assert response.status_code == 400 and outbox == []
