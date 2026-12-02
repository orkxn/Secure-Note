"""'Şifremi unuttum': password reset links sent by e-mail."""

import re
from datetime import timedelta

from sqlalchemy import select

import app.mailer as mailer
from app.accounts import close_account
from app.models import AuditEvent, PasswordReset, UserStatus, utcnow
from app.security import verify_password
from tests.conftest import MAIL_BASE_URL, PASSWORD
from tests.helpers import csrf_token, login

NEW_PASSWORD = "yepyeni-bir-parola"
SENT = "Bu adrese kayıtlı aktif bir hesap varsa"


def ask(client, email, **headers):
    token = csrf_token(client, "/forgot-password")
    return client.post(
        "/forgot-password", data={"email": email, "csrf_token": token}, headers=headers
    )


def link_in(message) -> str:
    match = re.search(rf"{re.escape(MAIL_BASE_URL)}(/reset/\S+)", message.get_content())
    assert match, message.get_content()
    return match.group(1)


def test_login_page_links_to_it_only_when_mail_works(client, monkeypatch, outbox):
    assert "Şifremi unuttum" in client.get("/login").text
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "smtp_host", None)
    page = client.get("/login").text
    assert "Şifremi unuttum" not in page and "yöneticiye başvurun" in page
    assert client.get("/forgot-password").headers["location"] == "/login"


def test_reset_by_email(client, db, outbox, make_user):
    user = make_user("ogrenci@example.com")
    response = ask(client, "  Ogrenci@Example.com ")
    assert response.status_code == 200 and SENT in response.text
    [message] = outbox
    assert message["To"] == "ogrenci@example.com"
    assert message["Subject"] == "Parola sıfırlama"
    path = link_in(message)

    assert client.get(path).status_code == 200
    token = csrf_token(client, path)
    response = client.post(
        path,
        data={"new_password": NEW_PASSWORD, "new_password_confirm": NEW_PASSWORD,
              "csrf_token": token},
    )
    assert response.status_code == 303
    db.expire_all()
    assert verify_password(user.password_hash, NEW_PASSWORD)
    assert client.get(path).status_code == 404  # one use only
    assert login(client, user.email, NEW_PASSWORD).status_code == 303
    actions = db.scalars(select(AuditEvent.action).order_by(AuditEvent.id)).all()
    assert actions == ["account.reset_mail", "account.password_reset"]


def test_unknown_and_inactive_accounts_get_the_same_answer(client, db, outbox, make_user):
    pending = make_user("bekleyen@example.com", status=UserStatus.PENDING)
    make_user("engelli@example.com", status=UserStatus.BLOCKED)
    closed = make_user("kapali@example.com")
    close_account(db, closed)
    db.commit()
    known = make_user("ogrenci@example.com")
    answers = {
        email: ask(client, email)
        for email in ("yok@example.com", pending.email, "engelli@example.com", closed.email)
    }
    reference = ask(client, known.email)
    for response in answers.values():
        assert response.status_code == reference.status_code == 200
        assert SENT in response.text
    assert [m["To"] for m in outbox] == [known.email]


def test_link_is_short_lived(client, db, outbox, make_user):
    make_user("ogrenci@example.com")
    ask(client, "ogrenci@example.com")
    reset = db.scalars(select(PasswordReset)).one()
    assert timedelta(minutes=59) < reset.expires_at - reset.created_at <= timedelta(hours=1)
    assert reset.created_by is None
    reset.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get(link_in(outbox[0])).status_code == 404


def test_new_request_replaces_the_old_link(client, outbox, make_user):
    make_user("ogrenci@example.com")
    ask(client, "ogrenci@example.com")
    ask(client, "ogrenci@example.com")
    first, second = (link_in(m) for m in outbox)
    assert client.get(first).status_code == 404
    assert client.get(second).status_code == 200


def test_per_account_limit_is_silent(client, outbox, make_user):
    make_user("ogrenci@example.com")
    for _ in range(4):
        response = ask(client, "ogrenci@example.com")
        assert response.status_code == 200 and SENT in response.text
    assert len(outbox) == 3


def test_per_ip_limit(client, outbox):
    for _ in range(10):
        ask(client, "yok@example.com")
    response = ask(client, "yok@example.com")
    assert response.status_code == 429


def test_link_ignores_forged_host_header(client, outbox, make_user):
    make_user("ogrenci@example.com")
    token = csrf_token(client, "/forgot-password")
    client.post(
        "/forgot-password",
        data={"email": "ogrenci@example.com", "csrf_token": token},
        headers={"host": "kotu-site.example"},
    )
    text = outbox[0].get_content()
    assert "kotu-site" not in text and f"{MAIL_BASE_URL}/reset/" in text


def test_mail_failure_does_not_reveal_anything(client, outbox, make_user, monkeypatch):
    def refuse(_message):
        raise mailer.MailError("relay down")

    monkeypatch.setattr(mailer, "deliver", refuse)
    make_user("ogrenci@example.com")
    response = ask(client, "ogrenci@example.com")
    assert response.status_code == 200 and SENT in response.text


def test_invalid_address(client, outbox):
    response = ask(client, "adres-degil")
    assert response.status_code == 400 and outbox == []


def test_password_is_unchanged_until_the_link_is_used(client, db, outbox, make_user):
    user = make_user("ogrenci@example.com")
    ask(client, user.email)
    db.expire_all()
    assert verify_password(user.password_hash, PASSWORD)
    assert login(client, user.email).status_code == 303
