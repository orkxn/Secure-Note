import pytest

from app.models import UserRole, UserStatus
from tests.helpers import login, post


@pytest.fixture
def admin(make_user):
    return make_user("admin@example.com", role=UserRole.ADMIN)


@pytest.mark.parametrize(
    ("path", "target"),
    [("/", "/login"), ("/admin/users", "/login?next=%2Fadmin%2Fusers")],
)
def test_anonymous_is_redirected_to_login(client, path, target):
    response = client.get(path)
    assert response.status_code == 303
    assert response.headers["location"] == target


def test_anonymous_cannot_change_users(client, db, make_user):
    target = make_user(status=UserStatus.PENDING)
    response = post(client, f"/admin/users/{target.id}/approve", token_page="/login")
    assert response.headers["location"] == "/login"
    db.refresh(target)
    assert target.status == UserStatus.PENDING


def test_normal_user_cannot_use_admin_pages(client, db, make_user):
    make_user()
    target = make_user("p@example.com", status=UserStatus.PENDING)
    login(client, "ogrenci@example.com")
    assert client.get("/admin/users").status_code == 403
    assert "p@example.com" not in client.get("/").text
    for action in ("approve", "block"):
        assert post(client, f"/admin/users/{target.id}/{action}").status_code == 403
    db.refresh(target)
    assert target.status == UserStatus.PENDING


@pytest.mark.parametrize("status", [UserStatus.PENDING, UserStatus.BLOCKED])
@pytest.mark.parametrize("role", [UserRole.USER, UserRole.ADMIN])
def test_inactive_user_with_existing_session_is_refused(client, db, make_user, status, role):
    user = make_user(role=role)
    login(client, user.email)
    user.status = status
    db.commit()
    assert client.get("/").status_code == 403
    assert client.get("/admin/users").status_code == 403


def test_admin_sees_users_and_approves(client, db, admin, make_user):
    pending = make_user("p@example.com", status=UserStatus.PENDING)
    login(client, admin.email)
    page = client.get("/admin/users")
    assert page.status_code == 200
    assert "p@example.com" in page.text
    assert "$argon2" not in page.text
    assert "p@example.com" not in client.get("/admin/users?status=blocked").text

    assert post(client, f"/admin/users/{pending.id}/approve").status_code == 303
    db.refresh(pending)
    assert pending.status == UserStatus.ACTIVE


def test_blocking_ends_the_users_sessions(client, db, admin, make_user):
    victim = make_user()
    login(client, victim.email)
    victim_cookie = client.cookies.get("session")
    client.cookies.clear()

    login(client, admin.email)
    assert post(client, f"/admin/users/{victim.id}/block").status_code == 303
    db.refresh(victim)
    assert victim.status == UserStatus.BLOCKED

    # Unblocking must not bring the old session back to life.
    post(client, f"/admin/users/{victim.id}/approve")
    client.cookies.clear()
    client.cookies.set("session", victim_cookie)
    assert client.get("/").headers["location"] == "/login"


def test_admin_cannot_block_themselves(client, db, admin):
    login(client, admin.email)
    assert post(client, f"/admin/users/{admin.id}/block").status_code == 400
    db.refresh(admin)
    assert admin.status == UserStatus.ACTIVE


def test_unknown_user_and_bad_id(client, admin):
    login(client, admin.email)
    assert post(client, "/admin/users/9999/block").status_code == 404
    response = post(client, "/admin/users/abc/block")
    assert response.status_code == 400
    assert "user_id" not in response.text
