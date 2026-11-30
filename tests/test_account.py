from sqlalchemy import select

from app.models import UserSession
from tests.conftest import PASSWORD
from tests.helpers import login, post

NEW_PASSWORD = "yepyeni-bir-parola"


def change_password(client, current=PASSWORD, new=NEW_PASSWORD, confirm=None):
    return post(
        client,
        "/account/password",
        {"current_password": current, "new_password": new, "new_password_confirm": confirm or new},
    )


def change_email(client, email, current=PASSWORD):
    return post(client, "/account/email", {"email": email, "current_password": current})


def test_requires_login(client):
    assert client.get("/account").headers["location"] == "/login?next=%2Faccount"
    response = post(client, "/account/password", token_page="/login")
    assert response.headers["location"] == "/login"


def test_change_email(client, db, make_user):
    user = make_user()
    login(client, user.email)
    response = change_email(client, " Yeni@Example.com ")
    assert response.headers["location"] == "/account?saved=email"
    db.refresh(user)
    assert user.email == "yeni@example.com"
    post(client, "/logout")
    assert login(client, "yeni@example.com").status_code == 303


def test_change_email_rejections(client, db, make_user):
    user = make_user()
    make_user("baskasi@example.com")
    login(client, user.email)
    assert change_email(client, "yeni@example.com", "yanlis-parola").status_code == 400
    assert change_email(client, "bozuk").status_code == 400
    taken = change_email(client, "baskasi@example.com")
    assert taken.status_code == 400 and "kullanılamıyor" in taken.text
    db.refresh(user)
    assert user.email == "ogrenci@example.com"


def test_name_and_student_number_cannot_be_changed(client, db, make_user):
    user = make_user(student_no="111")
    login(client, user.email)
    post(
        client,
        "/account/email",
        {
            "email": "yeni@example.com",
            "current_password": PASSWORD,
            "full_name": "Başka Biri",
            "student_no": "999",
            "role": "admin",
        },
    )
    db.refresh(user)
    assert (user.full_name, user.student_no, user.is_admin) == ("Test Kullanıcı", "111", False)


def test_change_password_logs_out_other_devices(client, db, make_user):
    user = make_user()
    login(client, user.email)
    other_device = client.cookies.get("session")
    client.cookies.clear()
    login(client, user.email)
    this_device = client.cookies.get("session")

    response = change_password(client)
    assert response.headers["location"] == "/account?saved=password"
    assert client.cookies.get("session") != this_device
    assert client.get("/account").status_code == 200  # still logged in here
    assert len(db.scalars(select(UserSession)).all()) == 1

    for stale in (other_device, this_device):
        client.cookies.clear()
        client.cookies.set("session", stale)
        assert client.get("/account").status_code == 303
    client.cookies.clear()
    assert login(client, user.email).status_code == 401
    assert login(client, user.email, NEW_PASSWORD).status_code == 303


def test_change_password_rejections(client, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    assert change_password(client, current="yanlis-parola").status_code == 400
    assert change_password(client, new="kisa").status_code == 400
    assert change_password(client, confirm="eslesmiyor-parola").status_code == 400
    post(client, "/logout")
    assert login(client, "ogrenci@example.com").status_code == 303


def test_current_password_guessing_is_limited(client, make_user):
    make_user()
    login(client, "ogrenci@example.com")
    for _ in range(5):
        assert change_password(client, current="yanlis-parola").status_code == 400
    assert change_password(client).status_code == 429
    assert change_email(client, "yeni@example.com").status_code == 429
