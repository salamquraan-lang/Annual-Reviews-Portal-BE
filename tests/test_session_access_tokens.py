from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import create_app
from app.models import RefreshToken, Role
from app.security import create_access_token, decode_access_token
from tests.conftest import PASSWORD, bearer, login

ME_URL = "/api/users/me"


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def access_token(res) -> str:
    assert res.status_code == 200, res.text
    return res.json()["accessToken"]


class TestAccessTokensBelongToASession:
    def test_the_token_carries_the_id_of_its_login_session(self, client, db, employee):
        token = access_token(login(client))

        session_id = db.scalar(select(RefreshToken.id))
        assert decode_access_token(token)["sid"] == session_id

    def test_refreshing_keeps_the_session_so_the_current_token_keeps_working(self, client, db, employee):
        first = access_token(login(client))
        second = access_token(client.post("/api/auth/refresh"))

        assert decode_access_token(second)["sid"] == decode_access_token(first)["sid"]
        assert client.get(ME_URL, headers=auth(first)).status_code == 200
        assert client.get(ME_URL, headers=auth(second)).status_code == 200
        assert len(db.scalars(select(RefreshToken)).all()) == 1

    def test_logging_out_ends_the_access_token_of_that_device_at_once(self, client, employee):
        token = access_token(login(client))

        assert client.post("/api/auth/logout").status_code == 204

        assert client.get(ME_URL, headers=auth(token)).status_code == 401

    def test_logging_out_of_all_devices_ends_every_access_token_at_once(self, client, employee, mailer):
        with TestClient(create_app(mailer=mailer)) as other_device:
            stolen = access_token(login(other_device))
            mine = access_token(login(client))

            assert client.post("/api/auth/logout-all", headers=auth(mine)).status_code == 204

            assert client.get(ME_URL, headers=auth(stolen)).status_code == 401
            assert client.get(ME_URL, headers=auth(mine)).status_code == 401

    def test_changing_the_password_ends_other_devices_but_keeps_this_one(self, client, employee, mailer):
        with TestClient(create_app(mailer=mailer)) as other_device:
            other = access_token(login(other_device))
            mine = access_token(login(client))

            res = client.patch(
                "/api/auth/reset-password",
                headers=auth(mine),
                json={"currentPassword": PASSWORD, "newPassword": "NewPass123"},
            )

            assert res.status_code == 200
            assert client.get(ME_URL, headers=auth(other)).status_code == 401
            assert client.get(ME_URL, headers=auth(mine)).status_code == 200

    def test_resetting_the_password_with_a_link_ends_every_access_token(self, client, employee, mailer):
        token = access_token(login(client))
        client.post("/api/auth/forgot-password", json={"email": employee.email})

        res = client.patch(
            "/api/auth/reset-password", json={"token": mailer.token("reset-password", 0), "newPassword": "Brandnew123"}
        )

        assert res.status_code == 200
        assert client.get(ME_URL, headers=auth(token)).status_code == 401

    def test_refuses_a_session_id_of_another_user(self, client, employee, make_user):
        login(client)
        other = make_user(email="other@example.test")
        session_id = decode_access_token(access_token(login(client)))["sid"]

        forged = create_access_token(other.id, Role.employee, session_id)

        assert client.get(ME_URL, headers=auth(forged)).status_code == 401

    def test_refuses_a_session_id_that_is_not_a_number(self, client, employee):
        import jwt

        from app.config import get_settings

        payload = decode_access_token(access_token(login(client)))
        payload["sid"] = str(payload["sid"])
        token = jwt.encode(payload, get_settings().jwt_access_secret, algorithm="HS256")

        assert client.get(ME_URL, headers=auth(token)).status_code == 401

    def test_still_accepts_a_token_issued_without_a_session_id(self, client, employee):
        assert client.get(ME_URL, headers=bearer(employee)).status_code == 200
