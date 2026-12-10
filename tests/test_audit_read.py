"""AUD-2 and AUD-3: who reads the audit log, what they see, the filters (L7, V4, V7)."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.models import AuditAction, AuditTable, Role
from app.services import audit
from tests.conftest import bearer, error_code

BASE = "/api/audit-log"

T = AuditTable
A = AuditAction

# One valid row per table, so a test only says which table it wants.
SAMPLES = {
    T.departments: (A.create, {"name": "Sales"}),
    T.users: (A.deactivate, {"isActive": False}),
    T.cycles: (A.open, {"status": "open"}),
    T.questions: (A.archive, {"archived": True}),
    T.reward_proposals: (A.approve, {"status": "approved"}),
}


@pytest.fixture
def add(db):
    """Write one committed audit row. Returns its id."""

    def factory(actor, table=T.departments, record=1, *, action=None, hidden_from=()):
        sample_action, new = SAMPLES[table]
        row = audit.record(
            db,
            actor_id=actor.id,
            table=table,
            record=record,
            action=action or sample_action,
            new=new,
            hidden_from=hidden_from,
        )
        db.commit()
        return row.id

    return factory


@pytest.fixture
def other_admin(make_user):
    return make_user(name="Otto Admin", email="otto@example.test", role=Role.admin)


def ids(response) -> list[int]:
    return [item["id"] for item in response.json()["items"]]


class TestAccess:
    def test_refuses_a_request_without_a_token(self, client):
        assert client.get(BASE).status_code == 401
        assert client.get(f"{BASE}/cycles/1").status_code == 401

    @pytest.mark.parametrize("role", [Role.employee, Role.manager])
    def test_refuses_employees_and_managers_with_403(self, client, make_user, role):
        user = make_user(role=role)

        for path in (BASE, f"{BASE}/departments/1"):
            res = client.get(path, headers=bearer(user))
            assert res.status_code == 403
            assert error_code(res) == "FORBIDDEN"

    @pytest.mark.parametrize("who", ["admin", "super_admin"])
    def test_lets_an_admin_and_the_super_admin_read(self, client, request, who):
        user = request.getfixturevalue(who)

        assert client.get(BASE, headers=bearer(user)).status_code == 200
        assert (
            client.get(f"{BASE}/departments/1", headers=bearer(user)).status_code == 200
        )

    def test_no_browser_or_proxy_keeps_a_copy(self, client, admin):
        for path in (BASE, f"{BASE}/departments/1"):
            assert (
                client.get(path, headers=bearer(admin)).headers["Cache-Control"]
                == "no-store"
            )


class TestSuperAdmin:
    """L7: the super admin reads only rows about users and departments."""

    @pytest.fixture
    def rows(self, add, admin):
        return {
            "department": add(admin, T.departments, 4),
            "user": add(admin, T.users, 5),
            "cycle": add(admin, T.cycles, 6),
            "question": add(admin, T.questions, 7),
        }

    def test_sees_only_users_and_departments_and_the_total_counts_only_those(
        self, client, super_admin, rows
    ):
        res = client.get(BASE, headers=bearer(super_admin))

        assert ids(res) == [rows["user"], rows["department"]]
        assert res.json()["total"] == 2

    def test_a_filter_on_another_table_gives_an_empty_page_not_an_error(
        self, client, super_admin, rows
    ):
        res = client.get(BASE, params={"table": "cycles"}, headers=bearer(super_admin))

        assert res.status_code == 200
        assert res.json()["items"] == []
        assert res.json()["total"] == 0

    def test_the_history_of_a_record_in_another_table_is_empty(
        self, client, super_admin, rows
    ):
        res = client.get(f"{BASE}/cycles/6", headers=bearer(super_admin))

        assert res.status_code == 200
        assert res.json()["total"] == 0

    def test_an_admin_sees_every_table(self, client, admin, rows):
        res = client.get(BASE, headers=bearer(admin))

        assert res.json()["total"] == 4


class TestHiddenRows:
    """V4, V6: a row that names who reviews someone is hidden from that someone."""

    def test_the_admin_it_is_hidden_from_does_not_see_it_anywhere(
        self, client, add, admin, other_admin
    ):
        visible = add(other_admin, T.cycles, 1)
        add(other_admin, T.cycles, 1, action=A.close, hidden_from=[admin.id])

        listed = client.get(BASE, headers=bearer(admin))
        history = client.get(f"{BASE}/cycles/1", headers=bearer(admin))

        assert ids(listed) == [visible]
        assert listed.json()["total"] == 1
        assert ids(history) == [visible]
        assert history.json()["total"] == 1

    def test_another_admin_sees_it(self, client, add, admin, other_admin):
        add(admin, T.cycles, 1, hidden_from=[admin.id])

        res = client.get(BASE, headers=bearer(other_admin))

        assert res.json()["total"] == 1


class TestListFilters:
    def test_lists_newest_first_with_the_paging_fields(self, client, add, admin):
        first = add(admin, T.departments, 1)
        second = add(admin, T.departments, 2)

        body = client.get(BASE, headers=bearer(admin)).json()

        assert [item["id"] for item in body["items"]] == [second, first]
        assert (body["page"], body["pageSize"], body["total"]) == (1, 20, 2)

    def test_returns_each_entry_in_this_shape(self, client, add, admin):
        add(admin, T.departments, 9)

        (item,) = client.get(BASE, headers=bearer(admin)).json()["items"]

        assert set(item) == {
            "id",
            "createdAt",
            "actor",
            "table",
            "recordKey",
            "action",
            "oldValues",
            "newValues",
            "changeId",
        }
        assert item["actor"] == {"id": admin.id, "name": admin.name}
        assert (item["table"], item["recordKey"], item["action"]) == (
            "departments",
            "9",
            "create",
        )
        assert item["oldValues"] is None
        assert item["newValues"] == {"name": "Sales"}
        assert item["createdAt"].endswith("Z")

    def test_filters_by_table_record_action_and_actor(
        self, client, add, admin, other_admin
    ):
        wanted = add(admin, T.cycles, 3, action=A.close)
        add(admin, T.cycles, 3, action=A.open)
        add(admin, T.cycles, 4, action=A.close)
        add(other_admin, T.cycles, 3, action=A.close)

        params = {
            "table": "cycles",
            "recordKey": "3",
            "action": "close",
            "actorId": admin.id,
        }
        res = client.get(BASE, params=params, headers=bearer(admin))

        assert ids(res) == [wanted]

    def test_filters_by_change_id(self, client, db, admin):
        for record in (1, 2):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.questions,
                record=record,
                action=A.archive,
                new={"archived": True},
            )
        db.commit()
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycles,
            record=1,
            action=A.open,
            new={"status": "open"},
        )
        db.commit()
        change_id = client.get(BASE, headers=bearer(admin)).json()["items"][-1][
            "changeId"
        ]

        res = client.get(BASE, params={"changeId": change_id}, headers=bearer(admin))

        assert res.json()["total"] == 2

    def test_dates_are_whole_days_in_the_company_timezone(
        self, client, add, admin, monkeypatch
    ):
        # Hebron is UTC+2 in December. 21:30 UTC on the 2nd is 23:30 local, still the
        # 2nd. 22:30 UTC on the 2nd is 00:30 local on the 3rd.
        monkeypatch.setattr(audit, "_zone", lambda: ZoneInfo("Asia/Hebron"))
        monkeypatch.setattr(audit, "_now", lambda: datetime(2026, 12, 2, 21, 30))
        on_the_2nd = add(admin, T.departments, 1)
        monkeypatch.setattr(audit, "_now", lambda: datetime(2026, 12, 2, 22, 30))
        on_the_3rd = add(admin, T.departments, 2)

        third = client.get(
            BASE,
            params={"from": "2026-12-03", "to": "2026-12-03"},
            headers=bearer(admin),
        )
        second = client.get(BASE, params={"to": "2026-12-02"}, headers=bearer(admin))

        assert ids(third) == [on_the_3rd]
        assert ids(second) == [on_the_2nd]

    def test_pages_the_results(self, client, add, admin):
        made = [add(admin, T.departments, record) for record in (1, 2, 3)]

        res = client.get(BASE, params={"page": 2, "pageSize": 2}, headers=bearer(admin))

        assert ids(res) == [made[0]]
        assert res.json()["total"] == 3

    @pytest.mark.parametrize(
        "params",
        [
            {"recordKey": "3"},
            {"table": "cycles", "recordKey": "0"},
            {"table": "cycles", "recordKey": "3:"},
            {"table": "answers"},
            {"action": "read"},
            {"from": "2026-12-03", "to": "2026-12-01"},
            {"from": "03/12/2026"},
            {"changeId": "not-an-id"},
            {"actorId": 0},
            {"pageSize": 101},
            {"unknown": 1},
        ],
    )
    def test_rejects_bad_query_values(self, client, admin, params):
        res = client.get(BASE, params=params, headers=bearer(admin))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"


class TestHistory:
    def test_lists_one_record_oldest_first(self, client, add, admin):
        opened = add(admin, T.cycles, 5, action=A.open)
        add(admin, T.cycles, 6, action=A.open)
        closed = add(admin, T.cycles, 5, action=A.close)

        res = client.get(f"{BASE}/cycles/5", headers=bearer(admin))

        assert ids(res) == [opened, closed]

    def test_a_two_part_key_works_in_the_path(self, client, db, admin):
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycle_participants,
            record=(5, 12),
            action=A.add,
            new={"departmentId": 1, "managerId": None, "assignmentCount": 1},
        )
        db.commit()

        res = client.get(f"{BASE}/cycle_participants/5:12", headers=bearer(admin))

        assert res.json()["total"] == 1

    def test_the_history_of_a_deleted_record_still_opens(self, client, db, admin):
        # L8: the cycle row is gone, its history is not. Nothing checks that it exists.
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycles,
            record=77,
            action=A.delete,
            old={"name": "Annual 2030", "type": "annual", "year": 2030},
        )
        db.commit()

        res = client.get(f"{BASE}/cycles/77", headers=bearer(admin))

        assert res.json()["items"][0]["oldValues"]["name"] == "Annual 2030"

    @pytest.mark.parametrize(
        "path", ["answers/1", "cycles/0", "cycles/abc", "cycles/1:2:3:4"]
    )
    def test_rejects_a_bad_table_or_key(self, client, admin, path):
        res = client.get(f"{BASE}/{path}", headers=bearer(admin))

        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"
