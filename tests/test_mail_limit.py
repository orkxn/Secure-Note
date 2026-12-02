"""Daily e-mail limit (MAIL_DAILY_LIMIT): notifications stop first, resets still go out."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

import app.mailer as mailer
from app.config import get_settings
from app.models import CourseSubscription, Notification, utcnow
from app.notifications import send_due
from tests.helpers import csrf_token
from tests.test_notifications import publish


@pytest.fixture
def limited(outbox, monkeypatch, tmp_path):
    """Mail configured with a limit of 10 a day (notifications: 8)."""
    settings = get_settings()
    monkeypatch.setattr(settings, "storage_dir", tmp_path / "storage")
    monkeypatch.setattr(settings, "mail_daily_limit", 10)
    return outbox


def send_many(count, **kwargs):
    for number in range(count):
        mailer.send(f"kisi{number}@example.com", "Konu", "Metin", **kwargs)


def test_counts_survive_and_stop_at_the_limit(limited):
    send_many(10)
    assert mailer.sent_today() == 10
    with pytest.raises(mailer.MailQuotaExceeded):
        mailer.send("fazla@example.com", "Konu", "Metin")
    assert len(limited) == 10
    # Kept in the storage volume, so a restart does not reset it.
    data = json.loads((get_settings().storage_dir / "mail-usage.json").read_text())
    assert data["sent"] == 10


def test_notifications_leave_room_for_important_mail(limited):
    send_many(8, bulk=True)
    assert not mailer.bulk_allowed()
    with pytest.raises(mailer.MailQuotaExceeded):
        mailer.send("bildirim@example.com", "Konu", "Metin", bulk=True)
    send_many(2)  # password resets and confirmations still go out
    assert len(limited) == 10


def test_new_day_starts_from_zero(limited, monkeypatch):
    send_many(10)
    monkeypatch.setattr(mailer, "_today", lambda: "2099-01-01")
    assert mailer.sent_today() == 0
    mailer.send("yarin@example.com", "Konu", "Metin")


def test_failed_delivery_does_not_count(limited, monkeypatch):
    def refuse(_message):
        raise mailer.MailError("relay down")

    monkeypatch.setattr(mailer, "deliver", refuse)
    with pytest.raises(mailer.MailError):
        mailer.send("a@example.com", "Konu", "Metin")
    assert mailer.sent_today() == 0


def test_no_limit_when_zero(outbox, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "storage_dir", tmp_path / "storage")
    send_many(20)
    assert len(outbox) == 20


def test_damaged_counter_file_is_ignored(limited):
    path = get_settings().storage_dir / "mail-usage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{bozuk")
    assert mailer.sent_today() == 0
    mailer.send("a@example.com", "Konu", "Metin")
    assert mailer.sent_today() == 1


def test_notifications_wait_for_tomorrow(client, db, limited, make_user, monkeypatch):
    followers = [
        make_user(f"takipci{n}@example.com", full_name=f"Takipçi {n}", email_verified_at=utcnow())
        for n in range(3)
    ]
    for user in followers:
        db.add(CourseSubscription(user_id=user.id, course_key="ceng383", course="CENG 383"))
    db.commit()
    uploader = make_user("yukleyen@example.com")
    send_many(7)  # one notification left today
    publish(client, uploader)
    later = utcnow() + timedelta(minutes=11)
    assert send_due(db, later) == 1
    rows = db.scalars(select(Notification).order_by(Notification.id)).all()
    assert sum(row.sent_at is not None for row in rows) == 1
    # The others wait, without counting as failed attempts.
    assert all(row.attempts == 0 for row in rows)
    monkeypatch.setattr(mailer, "_today", lambda: "2099-01-01")
    assert send_due(db, later) == 2


def test_reset_mail_still_sent_when_notifications_are_paused(client, limited, make_user):
    make_user("ogrenci@example.com")
    send_many(8, bulk=True)
    token = csrf_token(client, "/forgot-password")
    client.post("/forgot-password", data={"email": "ogrenci@example.com", "csrf_token": token})
    assert limited[-1]["Subject"] == "Parola sıfırlama"
