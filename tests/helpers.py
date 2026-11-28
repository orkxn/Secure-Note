import re

from tests.conftest import PASSWORD

_TOKEN_RE = re.compile(r'name="csrf_token" value="([0-9a-f]+)"')


def csrf_token(client, path="/login") -> str:
    match = _TOKEN_RE.search(client.get(path).text)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def login(client, email, password=PASSWORD):
    return client.post(
        "/login", data={"email": email, "password": password, "csrf_token": csrf_token(client)}
    )


def post(client, path, data=None, token_page="/kvkk"):
    """POST with a valid CSRF token (taken from a page the current visitor can open)."""
    token = csrf_token(client, token_page)
    return client.post(path, data={**(data or {}), "csrf_token": token})
