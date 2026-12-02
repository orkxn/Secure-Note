"""Following courses and the notification e-mails about new notes."""

import re
import smtplib
from datetime import timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy import select

import app.mailer as mailer
from app.accounts import close_account
from app.config import get_settings
from app.models import CourseSubscription, Document, Notification, UserRole, UserStatus, utcnow
from app.notifications import (
    MAX_ATTEMPTS,
    send_due,
    unsubscribe_token,
    user_for_verify_token,
    verify_token,
)
from tests.helpers import csrf_token, login, post
from tests.test_uploads import upload

BASE = "https://notlar.example.com"


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "storage_dir", tmp_path / "storage")


@pytest.fixture
def outbox(monkeypatch):
    """Mail is configured; messages are collected here instead of being sent."""
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "mail_from", "notify@example.com")
    monkeypatch.setattr(settings, "public_base_url", BASE)
    monkeypatch.setattr(settings, "notify_delay_minutes", 10)
    sent = []
    monkeypatch.setattr(mailer, "deliver", sent.append)
    return sent


@pytest.fixture
def follower(make_user, db):
    user = make_user("takipci@example.com", full_name="Deniz Kaya", email_verified_at=utcnow())
    db.add(CourseSubscription(user_id=user.id, course_key="ceng383", course="CENG 383"))
    db.commit()
    return user


@pytest.fixture
def uploader(make_user):
    return make_user("yukleyen@example.com", full_name="Ali Veli")


def later(minutes=11):
    return utcnow() + timedelta(minutes=minutes)


def body(message) -> str:
    return message.get_content()


def publish(client, uploader, **fields):
    login(client, uploader.email)
    response = upload(client, **{"title": "Ödev 1", "course": "CENG383", **fields})
    assert response.status_code == 303, response.text
    client.post("/logout", data={"csrf_token": csrf_token(client, "/")})


# --- Queue and digest ----------------------------------------------------------


def test_new_note_is_mailed_to_followers_after_the_delay(client, db, outbox, follower, uploader):
    publish(client, uploader)
    assert send_due(db) == 0  # still collecting
    assert send_due(db, later()) == 1
    [message] = outbox
    assert message["To"] == follower.email
    assert message["From"] == f"{get_settings().app_name} <notify@example.com>"
    assert message["Subject"] == "Yeni not: CENG 383 · Ödev 1"
    text = body(message)
    assert "Merhaba Deniz," in text and "Ödev 1" in text
    assert f"{BASE}/?course=ceng383" in text
    unsubscribe = f"{BASE}/unsubscribe/{unsubscribe_token(follower)}"
    assert unsubscribe in text
    assert message["List-Unsubscribe"] == f"<{unsubscribe}>"
    assert message["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"
    # Sent once only.
    assert send_due(db, later(30)) == 0


def test_several_notes_arrive_in_one_mail(client, db, outbox, follower, uploader, make_user):
    db.add(CourseSubscription(user_id=follower.id, course_key="mat101", course="MAT 101"))
    db.commit()
    other = make_user("diger@example.com", full_name="Başka Biri")
    publish(client, uploader, title="Ödev 1")
    publish(client, uploader, title="Ödev 2", course="ceng 383")
    publish(client, other, title="Türev", course="MAT 101")
    assert send_due(db, later()) == 1
    [message] = outbox
    assert message["Subject"] == "3 yeni not: CENG 383, MAT 101"
    text = body(message)
    assert all(title in text for title in ("Ödev 1", "Ödev 2", "Türev"))


def test_who_is_not_mailed(client, db, outbox, follower, uploader, make_user):
    unverified = make_user("dogrulanmamis@example.com")
    blocked = make_user("engelli@example.com", status=UserStatus.BLOCKED, email_verified_at=utcnow())
    other_course = make_user("baska@example.com", email_verified_at=utcnow())
    for user, key in ((unverified, "ceng383"), (blocked, "ceng383"), (other_course, "ceng384"),
                      (uploader, "ceng383")):
        db.add(CourseSubscription(user_id=user.id, course_key=key, course=key))
    uploader.email_verified_at = utcnow()
    db.commit()
    publish(client, uploader)
    send_due(db, later())
    assert [m["To"] for m in outbox] == [follower.email]


def test_nothing_is_queued_while_mail_is_off(client, db, follower, uploader):
    publish(client, uploader)
    assert db.scalars(select(Notification)).all() == []


def test_note_taken_down_before_sending_is_not_announced(client, db, outbox, follower, uploader):
    publish(client, uploader)
    login(client, uploader.email)
    document_id = db.scalars(select(Notification.document_id)).one()
    post(client, f"/documents/{document_id}/withdraw", token_page="/my-notes")
    assert send_due(db, later()) == 0
    assert outbox == []
    # Republished later: announced then, once.
    post(client, f"/documents/{document_id}/republish", token_page="/my-notes")
    db.expire_all()
    assert send_due(db, later(30)) == 1
    post(client, f"/documents/{document_id}/withdraw", token_page="/my-notes")
    post(client, f"/documents/{document_id}/republish", token_page="/my-notes")
    assert send_due(db, later(60)) == 0


def test_moving_a_note_to_a_followed_course_announces_it(client, db, outbox, follower, uploader):
    publish(client, uploader, course="FIZ 101")
    assert db.scalars(select(Notification)).all() == []
    login(client, uploader.email)
    document_id = db.scalars(select(Document.id)).one()
    response = post(
        client,
        f"/documents/{document_id}/edit",
        {"title": "Ödev 1", "course": "CENG 383", "description": ""},
        token_page="/my-notes",
    )
    assert response.status_code == 303
    assert send_due(db, later()) == 1


def test_unfollowed_course_is_not_sent(client, db, outbox, follower, uploader):
    publish(client, uploader)
    db.execute(CourseSubscription.__table__.delete())
    db.commit()
    assert send_due(db, later()) == 0
    assert db.scalars(select(Notification)).all() == []


def test_failed_delivery_is_retried_then_given_up(client, db, outbox, follower, uploader, monkeypatch):
    publish(client, uploader)

    def refuse(_message):
        raise mailer.MailError("relay down")

    monkeypatch.setattr(mailer, "deliver", refuse)
    for minute in range(MAX_ATTEMPTS):
        assert send_due(db, later(11 + minute)) == 0
    monkeypatch.setattr(mailer, "deliver", outbox.append)
    assert send_due(db, later(60)) == 0  # given up
    row = db.scalars(select(Notification)).one()
    assert row.attempts == MAX_ATTEMPTS and row.sent_at is None


def test_closing_the_account_drops_follows_and_queue(client, db, outbox, follower, uploader):
    publish(client, uploader)
    close_account(db, follower)
    db.commit()
    assert db.scalars(select(CourseSubscription)).all() == []
    assert db.scalars(select(Notification)).all() == []
    assert follower.email_verified_at is None


# --- Choosing courses -----------------------------------------------------------


def test_choose_courses(client, db, uploader, make_user):
    publish(client, uploader)  # CENG 383 now has a note
    student = make_user("ogrenci@example.com")
    login(client, student.email)
    page = client.get("/account/courses")
    assert page.status_code == 200 and "CENG 383" in page.text
    response = post(
        client,
        "/account/courses",
        {"course": ["ceng383", "not-a-course"], "other": "fiz101"},
        token_page="/account/courses",
    )
    assert response.status_code == 303
    followed = db.scalars(
        select(CourseSubscription).where(CourseSubscription.user_id == student.id)
    ).all()
    assert {(s.course_key, s.course) for s in followed} == {
        ("ceng383", "CENG 383"),
        ("fiz101", "FİZ 101"),
    }
    # A followed course without notes stays in the list and can be unticked.
    page = client.get("/account/courses")
    assert re.search(r'value="fiz101"\s+checked', page.text)
    post(client, "/account/courses", {"course": ["fiz101"]}, token_page="/account/courses")
    db.expire_all()
    assert [s.course_key for s in db.scalars(select(CourseSubscription).where(
        CourseSubscription.user_id == student.id))] == ["fiz101"]


def test_course_limit(client, db, make_user, monkeypatch):
    import app.notifications as notifications

    monkeypatch.setattr(notifications, "MAX_SUBSCRIPTIONS", 1)
    student = make_user("ogrenci@example.com")
    db.add(CourseSubscription(user_id=student.id, course_key="mat101", course="MAT 101"))
    db.commit()
    login(client, student.email)
    response = post(
        client, "/account/courses", {"course": ["mat101"], "other": "CENG 383"},
        token_page="/account/courses",
    )
    assert response.status_code == 400 and "En fazla 1 ders" in response.text


def test_courses_page_needs_login(client):
    assert client.get("/account/courses").headers["location"].startswith("/login")


# --- Confirming the address --------------------------------------------------------


def test_verify_email_flow(client, db, outbox, make_user):
    student = make_user("ogrenci@example.com")
    login(client, student.email)
    assert "Doğrulama e-postası gönder" in client.get("/account/courses").text
    response = post(client, "/account/verify-email", token_page="/account/courses")
    assert response.status_code == 303
    [message] = outbox
    assert message["To"] == student.email
    link = re.search(rf"{BASE}(/verify-email/\S+)", body(message)).group(1)
    assert client.get(link).status_code == 200
    db.expire_all()
    assert student.email_verified
    assert "adresine gönderilir" in client.get("/account/courses").text


def test_verify_link_checks(db, make_user):
    student = make_user("ogrenci@example.com")
    token = verify_token(student, now=1_000_000)
    assert user_for_verify_token(db, token, now=1_000_000 + 3600) == student
    assert user_for_verify_token(db, token, now=1_000_000 + 49 * 3600) is None  # expired
    assert user_for_verify_token(db, token[:-1] + "0", now=1_000_000) is None  # forged
    student.email = "yeni@example.com"  # the link was for the old address
    db.commit()
    assert user_for_verify_token(db, token, now=1_000_000) is None
    assert user_for_verify_token(db, "x", now=1_000_000) is None


def test_changing_email_needs_new_confirmation(client, db, follower):
    login(client, follower.email)
    post(
        client, "/account/email",
        {"email": "yeni@example.com", "current_password": "uzun-bir-parola"},
        token_page="/account",
    )
    db.expire_all()
    assert follower.email == "yeni@example.com" and not follower.email_verified


def test_verification_mail_is_rate_limited(client, outbox, make_user):
    from app.security import verify_mail_limiter

    verify_mail_limiter.clear()
    student = make_user("ogrenci@example.com")
    login(client, student.email)
    for _ in range(3):
        post(client, "/account/verify-email", token_page="/account/courses")
    response = post(client, "/account/verify-email", token_page="/account/courses")
    assert response.status_code == 429 and len(outbox) == 3
    verify_mail_limiter.clear()


def test_verification_mail_failure_is_shown(client, outbox, make_user, monkeypatch):
    def refuse(_message):
        raise mailer.MailError("relay down")

    monkeypatch.setattr(mailer, "deliver", refuse)
    student = make_user("ogrenci@example.com")
    login(client, student.email)
    response = post(client, "/account/verify-email", token_page="/account/courses")
    assert response.status_code == 502 and "gönderilemedi" in response.text


# --- Unsubscribing --------------------------------------------------------------------


def test_unsubscribe_link_asks_first(client, db, follower):
    url = f"/unsubscribe/{unsubscribe_token(follower)}"
    page = client.get(url)
    assert page.status_code == 200 and "Bildirimlerden çık" in page.text
    assert db.scalars(select(CourseSubscription)).all() != []  # GET changes nothing


def test_one_click_unsubscribe_without_login_or_csrf(client, db, outbox, follower, uploader):
    publish(client, uploader)
    url = f"/unsubscribe/{unsubscribe_token(follower)}"
    # What mail programs send (RFC 8058): no cookies, no CSRF token.
    response = client.post(url, data={"List-Unsubscribe": "One-Click"})
    assert response.status_code == 200 and "çıktınız" in response.text
    assert db.scalars(select(CourseSubscription)).all() == []
    assert send_due(db, later()) == 0


def test_forged_unsubscribe_token_is_refused(client, db, follower):
    response = client.post(f"/unsubscribe/{follower.id}.deadbeef")
    assert response.status_code == 400
    assert db.scalars(select(CourseSubscription)).all() != []


def test_csrf_exemption_is_limited_to_unsubscribe(client, follower):
    login(client, follower.email)
    response = client.post("/account/courses", data={"course": "ceng383"})
    assert response.status_code == 403


# --- SMTP transport ---------------------------------------------------------------------


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.calls = host, port, []
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context=None):
        assert context is not None and context.verify_mode.name == "CERT_REQUIRED"
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append(("login", user, password))

    def send_message(self, message):
        self.calls.append(("send", message["To"]))


def test_smtp_starttls_and_login(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "smtp-relay.example.com")
    monkeypatch.setattr(settings, "mail_from", "notify@example.com")
    monkeypatch.setattr(settings, "smtp_username", "kullanici")
    monkeypatch.setattr(settings, "smtp_password", SecretStr("gizli"))
    FakeSMTP.instances.clear()
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    mailer.send("alici@example.com", "Konu", "Metin")
    [smtp] = FakeSMTP.instances
    assert (smtp.host, smtp.port) == ("smtp-relay.example.com", 587)
    assert smtp.calls == ["starttls", ("login", "kullanici", "gizli"), ("send", "alici@example.com")]


def test_smtp_errors_become_mail_errors(monkeypatch):
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.example.com")
    monkeypatch.setattr(get_settings(), "mail_from", "notify@example.com")

    def unreachable(*_args, **_kwargs):
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(smtplib, "SMTP", unreachable)
    with pytest.raises(mailer.MailError):
        mailer.send("alici@example.com", "Konu", "Metin")


def test_header_injection_is_refused(monkeypatch):
    monkeypatch.setattr(get_settings(), "mail_from", "notify@example.com")
    with pytest.raises(ValueError):
        mailer.build("alici@example.com", "Konu\r\nBcc: kurban@example.com", "Metin")


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("https://notlar.example.com/", "https://notlar.example.com"),
        ("http://localhost:8000", "http://localhost:8000"),
        ("http://notlar.example.com", None),
        ("https://notlar.example.com/yol", None),
        ("notlar.example.com", None),
    ],
)
def test_public_base_url_validation(value, ok):
    from pydantic import ValidationError

    from app.config import Settings

    if ok is None:
        with pytest.raises(ValidationError):
            Settings(public_base_url=value)
    else:
        assert Settings(public_base_url=value).public_base_url == ok


def test_admin_activation_queues(client, db, outbox, follower, uploader, make_user):
    admin = make_user("admin@example.com", role=UserRole.ADMIN)
    publish(client, uploader)
    document_id = db.scalars(select(Notification.document_id)).one()
    db.execute(Notification.__table__.delete())
    db.commit()
    login(client, admin.email)
    post(client, f"/admin/documents/{document_id}/deactivate", token_page="/admin/documents")
    post(client, f"/admin/documents/{document_id}/activate", token_page="/admin/documents")
    assert db.scalars(select(Notification.user_id)).all() == [follower.id]
