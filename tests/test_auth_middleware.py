from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.auth_middleware import PUBLIC_PATHS
from app.config import get_settings
from app.models import Role
from tests.conftest import bearer, login

# The middleware's own answer. Routes that fail for other reasons give other messages.
NOT_SIGNED_IN = {"error": {"code": "UNAUTHORIZED", "message": "Authentication required."}}


def refused_by_middleware(res) -> bool:
    return res.status_code == 401 and res.json() == NOT_SIGNED_IN

PUBLIC_CALLS = [
    ("get", "/api/health"),
    ("post", "/api/auth/signup"),
    ("post", "/api/auth/verify-email"),
    ("post", "/api/auth/resend-verification"),
    ("post", "/api/auth/login"),
    ("post", "/api/auth/refresh"),
    ("post", "/api/auth/logout"),
    ("post", "/api/auth/forgot-password"),
    ("post", "/api/auth/reset-password/validate"),
    ("patch", "/api/auth/reset-password"),
]

PROTECTED_CALLS = [
    ("get", "/api/users/me"),
    ("post", "/api/auth/logout-all"),
    ("get", "/api/cycles"),
    ("get", "/api/criteria"),
    ("get", "/api/questions"),
    ("get", "/api/users/me/results"),
    ("get", "/api/does-not-exist"),
]


def call(client, method: str, path: str, headers: dict | None = None):
    if method == "get":
        return client.get(path, headers=headers)
    return client.request(method.upper(), path, json={}, headers=headers)


def test_the_public_list_matches_the_tested_calls():
    assert {path for _, path in PUBLIC_CALLS} == PUBLIC_PATHS


@pytest.mark.parametrize(("method", "path"), PUBLIC_CALLS)
def test_public_paths_work_without_a_token(client, method, path):
    res = call(client, method, path)

    assert not refused_by_middleware(res)


@pytest.mark.parametrize(("method", "path"), PROTECTED_CALLS)
def test_other_paths_need_a_token(client, method, path):
    res = call(client, method, path)

    assert res.status_code == 401
    assert res.json() == NOT_SIGNED_IN


@pytest.mark.parametrize(
    "authorization",
    [
        "Bearer not-a-token",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "not-a-scheme",
    ],
)
def test_a_missing_or_broken_token_is_refused(client, authorization):
    res = client.get("/api/users/me", headers={"Authorization": authorization})

    assert res.status_code == 401
    assert res.json() == NOT_SIGNED_IN


def test_an_expired_token_is_refused(client, make_user):
    user = make_user()
    expired = jwt.encode(
        {"sub": str(user.id), "role": user.role.value, "exp": datetime.now(UTC) - timedelta(minutes=1)},
        get_settings().jwt_access_secret,
        algorithm="HS256",
    )

    res = client.get("/api/users/me", headers={"Authorization": f"Bearer {expired}"})

    assert res.status_code == 401


def test_a_token_signed_with_another_secret_is_refused(client, make_user):
    user = make_user()
    forged = jwt.encode(
        {"sub": str(user.id), "role": "super_admin", "exp": datetime.now(UTC) + timedelta(minutes=5)},
        "another-secret-that-is-at-least-32-characters",
        algorithm="HS256",
    )

    res = client.get("/api/users/me", headers={"Authorization": f"Bearer {forged}"})

    assert res.status_code == 401


def test_a_valid_token_reaches_the_route(client, make_user):
    user = make_user()

    res = client.get("/api/users/me", headers=bearer(user))

    assert res.status_code == 200
    assert res.json()["email"] == user.email


def test_a_token_from_login_reaches_the_route(client, make_user):
    make_user()
    token = login(client).json()["accessToken"]

    res = client.get("/api/users/me", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200


def test_the_scheme_name_is_not_case_sensitive(client, make_user):
    token = bearer(make_user())["Authorization"].split(" ", 1)[1]

    res = client.get("/api/users/me", headers={"Authorization": f"bearer {token}"})

    assert res.status_code == 200


def test_routes_still_check_the_role(client, make_user):
    employee = make_user(role=Role.employee)

    res = client.get("/api/criteria", headers=bearer(employee))

    assert res.status_code == 403


def test_routes_still_refuse_a_deactivated_user(client, make_user, db):
    user = make_user()
    headers = bearer(user)
    user.is_active = False
    db.commit()

    res = client.get("/api/users/me", headers=headers)

    assert res.status_code == 401


def test_routes_still_block_a_pending_password_change(client, make_user):
    user = make_user(must_change_password=True)

    res = client.get("/api/cycles", headers=bearer(user))

    assert res.status_code == 403
    assert res.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"


def test_a_public_path_still_sees_a_signed_in_user(client, make_user):
    # Reset password works signed in or not, so a valid token must still reach it.
    user = make_user()

    res = client.patch("/api/auth/reset-password", json={}, headers=bearer(user))

    assert not refused_by_middleware(res)


def test_a_cors_preflight_needs_no_token(client):
    res = client.options(
        "/api/users/me",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )

    assert res.status_code == 200
    assert res.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_a_refused_request_still_gets_the_security_headers(client):
    res = client.get("/api/users/me")

    assert res.status_code == 401
    assert res.headers["x-content-type-options"] == "nosniff"
