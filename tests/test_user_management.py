"""USR-1 to USR-11 and the rules U1 to U12: the super admin manages users, admins read them."""

from dataclasses import dataclass

import pytest
from sqlalchemy import func, select

from app.models import AuditLog, Department, RefreshToken, Role, User
from app.services import users as service
from tests.conftest import bearer, login


def error_code(res) -> str:
    return res.json()["error"]["code"]


@dataclass
class Org:
    """Sam (super admin) and Ada (admin) run things. Max manages Ann and Ben in Engineering."""

    engineering: Department
    sales: Department
    closed: Department  # inactive
    sam: User
    ada: User
    max: User
    ann: User
    ben: User

    @property
    def su(self) -> dict[str, str]:
        return bearer(self.sam)

    @property
    def admin(self) -> dict[str, str]:
        return bearer(self.ada)


@pytest.fixture
def org(db, make_user) -> Org:
    engineering, sales = Department(name="Engineering"), Department(name="Sales")
    closed = Department(name="Closed office", is_active=False)
    db.add_all([engineering, sales, closed])
    db.commit()
    sam = make_user(name="Sam Super", email="sam@example.test", role=Role.super_admin, department_id=engineering.id)
    ada = make_user(name="Ada Admin", email="ada@example.test", role=Role.admin, department_id=engineering.id)
    max_ = make_user(name="Max Manager", email="max@example.test", role=Role.manager, department_id=engineering.id)
    ann = make_user(name="Ann Lee", email="ann@example.test", department_id=engineering.id, manager_id=max_.id)
    ben = make_user(name="Ben Fox", email="ben@example.test", department_id=sales.id, manager_id=max_.id)
    return Org(engineering, sales, closed, sam, ada, max_, ann, ben)


def sessions(db, user: User) -> int:
    # End the test's transaction first: on MySQL a second read in it would see the old snapshot.
    db.commit()
    return db.scalar(select(func.count()).select_from(RefreshToken).where(RefreshToken.user_id == user.id)) or 0


def new_user(org: Org, **overrides) -> dict:
    return {
        "name": "Nia New",
        "email": "nia@example.test",
        "role": "employee",
        "departmentId": org.engineering.id,
        "managerId": org.max.id,
    } | overrides


# ------------------------------------------------------------------ reads


class TestListAndView:
    def test_admins_and_super_admins_list_users_sorted_by_name(self, client, org):
        for headers in (org.su, org.admin):
            res = client.get("/api/users", headers=headers)
            assert res.status_code == 200
            body = res.json()
            assert [u["name"] for u in body["items"]] == ["Ada Admin", "Ann Lee", "Ben Fox", "Max Manager", "Sam Super"]
            assert (body["page"], body["pageSize"], body["total"]) == (1, 20, 5)
        ann = next(u for u in body["items"] if u["name"] == "Ann Lee")
        assert ann == {
            "id": org.ann.id,
            "name": "Ann Lee",
            "email": "ann@example.test",
            "role": "employee",
            "department": {"id": org.engineering.id, "name": "Engineering"},
            "manager": {"id": org.max.id, "name": "Max Manager"},
            "isActive": True,
        }

    @pytest.mark.parametrize(
        ("query", "names"),
        [
            ("?search=FOX", ["Ben Fox"]),
            ("?search=ann@", ["Ann Lee"]),
            ("?search=%25", []),
            ("?role=manager", ["Max Manager"]),
            ("?managerId={max}", ["Ann Lee", "Ben Fox"]),
            ("?departmentId={sales}", ["Ben Fox"]),
            ("?isActive=false", []),
            ("?pageSize=2&page=2", ["Ben Fox", "Max Manager"]),
        ],
    )
    def test_filters(self, client, org, query, names):
        url = "/api/users" + query.format(max=org.max.id, sales=org.sales.id)
        body = client.get(url, headers=org.admin).json()
        assert [u["name"] for u in body["items"]] == names

    @pytest.mark.parametrize(
        ("query", "names"),
        [
            ("?sortBy=name&sortDir=desc", ["Sam Super", "Max Manager", "Ben Fox", "Ann Lee", "Ada Admin"]),
            ("?sortBy=email&sortDir=desc", ["Sam Super", "Max Manager", "Ben Fox", "Ann Lee", "Ada Admin"]),
            # By the role's name; equal values keep the order they were added in (Ann before Ben).
            ("?sortBy=role&sortDir=desc", ["Sam Super", "Max Manager", "Ann Lee", "Ben Fox", "Ada Admin"]),
            ("?sortBy=department", ["Sam Super", "Ada Admin", "Max Manager", "Ann Lee", "Ben Fox"]),
            ("?sortBy=department&sortDir=desc", ["Ben Fox", "Sam Super", "Ada Admin", "Max Manager", "Ann Lee"]),
            # Ann is deactivated below: inactive (false) sorts first.
            ("?sortBy=isActive", ["Ann Lee", "Sam Super", "Ada Admin", "Max Manager", "Ben Fox"]),
            ("?sortBy=isActive&sortDir=desc", ["Sam Super", "Ada Admin", "Max Manager", "Ben Fox", "Ann Lee"]),
            ("?sortBy=department&sortDir=desc&pageSize=2&page=2", ["Ada Admin", "Max Manager"]),
            ("?sortBy=email&managerId={max}&sortDir=desc", ["Ben Fox", "Ann Lee"]),
        ],
    )
    def test_sorting(self, client, db, org, query, names):
        org.ann.is_active = False
        db.commit()
        url = "/api/users" + query.format(max=org.max.id)
        res = client.get(url, headers=org.admin)
        assert res.status_code == 200, res.text
        assert [u["name"] for u in res.json()["items"]] == names

    def test_users_without_a_department_sort_last(self, client, db, org, make_user):
        make_user(name="Abe Nowhere", email="abe@example.test", department_id=None)
        for direction in ("asc", "desc"):
            body = client.get(f"/api/users?sortBy=department&sortDir={direction}", headers=org.admin).json()
            assert body["items"][-1]["name"] == "Abe Nowhere"

    @pytest.mark.parametrize(
        "query",
        [
            "?role=boss",
            "?pageSize=101",
            "?page=0",
            "?departmentId=0",
            "?colour=red",
            "?sortBy=password",
            "?sortBy=name&sortDir=sideways",
        ],
    )
    def test_invalid_filters(self, client, org, query):
        res = client.get("/api/users" + query, headers=org.admin)
        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"

    def test_view_one_user(self, client, org):
        res = client.get(f"/api/users/{org.max.id}", headers=org.admin)
        assert res.status_code == 200
        body = res.json()
        assert (body["name"], body["role"], body["activeReportCount"]) == ("Max Manager", "manager", 2)
        assert (body["emailVerified"], body["mustChangePassword"], body["isActive"]) == (True, False, True)
        assert "passwordHash" not in body

    def test_unknown_user(self, client, org):
        res = client.get("/api/users/999999", headers=org.admin)
        assert res.status_code == 404
        assert error_code(res) == service.NOT_FOUND

    @pytest.mark.parametrize("who", ["max", "ann"])
    def test_employees_and_managers_cannot_read_users(self, client, org, who):
        headers = bearer(getattr(org, who))
        assert client.get("/api/users", headers=headers).status_code == 403
        assert client.get(f"/api/users/{org.ann.id}", headers=headers).status_code == 403

    def test_a_token_is_needed(self, client, org):
        assert client.get("/api/users").status_code == 401

    def test_me_still_works_for_everyone(self, client, org):
        res = client.get("/api/users/me", headers=bearer(org.ann))
        assert (res.status_code, res.json()["id"]) == (200, org.ann.id)


# ----------------------------------------------------------------- create


class TestCreate:
    def test_create_a_user_with_a_temporary_password(self, client, org):
        res = client.post("/api/users", headers=org.su, json=new_user(org, email="  Nia@Example.TEST "))
        assert res.status_code == 201, res.text
        body = res.json()
        user = body["user"]
        assert res.headers["Location"] == f"/api/users/{user['id']}"
        assert (user["email"], user["role"], user["isActive"]) == ("nia@example.test", "employee", True)
        assert user["department"] == {"id": org.engineering.id, "name": "Engineering"}
        assert user["manager"] == {"id": org.max.id, "name": "Max Manager"}
        assert (user["emailVerified"], user["mustChangePassword"]) == (True, True)
        password = body["temporaryPassword"]
        assert len(password) == 12

        # AUTH-6: the temporary password logs in, and a new one must be set first.
        session = login(client, "nia@example.test", password)
        assert session.status_code == 200
        assert session.json()["mustChangePassword"] is True

    def test_the_manager_is_optional(self, client, org):
        res = client.post("/api/users", headers=org.su, json=new_user(org, managerId=None, role="admin"))
        assert res.status_code == 201
        assert res.json()["user"]["manager"] is None

    def test_an_email_belongs_to_one_user(self, client, org):
        # U3. Emails are compared in lower case.
        res = client.post("/api/users", headers=org.su, json=new_user(org, email="ANN@example.test"))
        assert res.status_code == 409
        assert error_code(res) == service.EMAIL_TAKEN

    @pytest.mark.parametrize(
        ("change", "status", "code"),
        [
            ({"departmentId": 999999}, 400, service.DEPARTMENT_NOT_FOUND),
            ({"departmentId": "closed"}, 409, service.DEPARTMENT_INACTIVE),
            ({"managerId": 999999}, 400, service.MANAGER_NOT_FOUND),
            ({"managerId": "ann"}, 409, service.MANAGER_ROLE),
        ],
    )
    def test_department_and_manager_are_checked(self, client, org, change, status, code):
        # D3, D7 and U9.
        values = {key: (getattr(org, value).id if isinstance(value, str) else value) for key, value in change.items()}
        res = client.post("/api/users", headers=org.su, json=new_user(org, **values))
        assert res.status_code == status
        assert error_code(res) == code

    def test_a_deactivated_manager_cannot_be_chosen(self, client, db, org):
        org.max.is_active = False
        db.commit()
        res = client.post("/api/users", headers=org.su, json=new_user(org))
        assert res.status_code == 409
        assert error_code(res) == service.MANAGER_INACTIVE

    @pytest.mark.parametrize(
        "body",
        [
            {"role": "boss"},
            {"departmentId": None},
            {"departmentId": "1"},
            {"email": "not-an-email"},
            {"name": " "},
            {"extra": True},
        ],
    )
    def test_invalid_bodies(self, client, org, body):
        res = client.post("/api/users", headers=org.su, json=new_user(org) | body)
        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"


# ----------------------------------------------------------------- update


class TestUpdate:
    def test_change_name_email_and_department(self, client, org):
        res = client.patch(
            f"/api/users/{org.ann.id}",
            headers=org.su,
            json={"name": "Ann Lee-Smith", "email": "ann.smith@example.test", "departmentId": org.sales.id},
        )
        assert res.status_code == 200
        body = res.json()
        assert (body["name"], body["email"]) == ("Ann Lee-Smith", "ann.smith@example.test")
        assert body["department"] == {"id": org.sales.id, "name": "Sales"}

    def test_keeping_the_same_email_is_fine(self, client, org):
        res = client.patch(f"/api/users/{org.ann.id}", headers=org.su, json={"email": "ann@example.test"})
        assert res.status_code == 200

    def test_another_users_email_is_refused(self, client, org):
        res = client.patch(f"/api/users/{org.ann.id}", headers=org.su, json={"email": "BEN@example.test"})
        assert res.status_code == 409
        assert error_code(res) == service.EMAIL_TAKEN

    def test_an_inactive_department_is_refused(self, client, org):
        res = client.patch(f"/api/users/{org.ann.id}", headers=org.su, json={"departmentId": org.closed.id})
        assert res.status_code == 409
        assert error_code(res) == service.DEPARTMENT_INACTIVE

    @pytest.mark.parametrize("body", [{}, {"departmentId": None}, {"name": None}, {"role": "admin"}])
    def test_invalid_bodies(self, client, org, body):
        res = client.patch(f"/api/users/{org.ann.id}", headers=org.su, json=body)
        assert res.status_code == 400
        assert error_code(res) == "VALIDATION_ERROR"

    def test_unknown_user(self, client, org):
        res = client.patch("/api/users/999999", headers=org.su, json={"name": "Nobody"})
        assert res.status_code == 404


# ---------------------------------------------------------------- manager


class TestManager:
    def url(self, user: User) -> str:
        return f"/api/users/{user.id}/manager"

    def test_change_and_clear_the_manager(self, client, org):
        res = client.put(self.url(org.ann), headers=org.su, json={"managerId": org.ada.id})
        assert res.status_code == 200
        assert res.json()["manager"] == {"id": org.ada.id, "name": "Ada Admin"}
        res = client.put(self.url(org.ann), headers=org.su, json={"managerId": None})
        assert res.json()["manager"] is None

    def test_nobody_manages_themselves(self, client, org):
        # U4.
        res = client.put(self.url(org.max), headers=org.su, json={"managerId": org.max.id})
        assert res.status_code == 409
        assert error_code(res) == service.MANAGER_LOOP

    def test_manager_chains_cannot_loop(self, client, org):
        # U4: Sam manages Ada, who manages Max. Making Max manage Sam would close a circle.
        client.put(self.url(org.max), headers=org.su, json={"managerId": org.ada.id})
        client.put(self.url(org.ada), headers=org.su, json={"managerId": org.sam.id})
        res = client.put(self.url(org.sam), headers=org.su, json={"managerId": org.max.id})
        assert res.status_code == 409
        assert error_code(res) == service.MANAGER_LOOP

    def test_an_employee_cannot_be_a_manager(self, client, org):
        # U9.
        res = client.put(self.url(org.ben), headers=org.su, json={"managerId": org.ann.id})
        assert res.status_code == 409
        assert error_code(res) == service.MANAGER_ROLE

    def test_unknown_manager_or_user(self, client, org):
        res = client.put(self.url(org.ann), headers=org.su, json={"managerId": 999999})
        assert (res.status_code, error_code(res)) == (400, service.MANAGER_NOT_FOUND)
        res = client.put("/api/users/999999/manager", headers=org.su, json={"managerId": org.max.id})
        assert res.status_code == 404

    def test_the_manager_field_is_required(self, client, org):
        res = client.put(self.url(org.ann), headers=org.su, json={})
        assert res.status_code == 400


# ------------------------------------------------------------------- role


class TestRole:
    def url(self, user: User) -> str:
        return f"/api/users/{user.id}/role"

    def test_change_a_role_ends_the_sessions(self, client, db, org):
        # USR-6 and U12.
        assert login(client, "ann@example.test").status_code == 200
        assert sessions(db, org.ann) == 1
        res = client.put(self.url(org.ann), headers=org.su, json={"role": "manager"})
        assert res.status_code == 200
        assert res.json()["role"] == "manager"
        assert sessions(db, org.ann) == 0

    def test_the_same_role_changes_nothing(self, client, db, org):
        login(client, "ann@example.test")
        res = client.put(self.url(org.ann), headers=org.su, json={"role": "employee"})
        assert res.status_code == 200
        assert sessions(db, org.ann) == 1

    def test_a_manager_with_active_reports_cannot_become_an_employee(self, client, db, org):
        # U10.
        res = client.put(self.url(org.max), headers=org.su, json={"role": "employee"})
        assert res.status_code == 409
        assert error_code(res) == service.HAS_ACTIVE_REPORTS
        # Another manager role is fine.
        assert client.put(self.url(org.max), headers=org.su, json={"role": "admin"}).status_code == 200
        # Once the reports are gone, it works.
        org.ann.is_active = org.ben.is_active = False
        db.commit()
        assert client.put(self.url(org.max), headers=org.su, json={"role": "employee"}).status_code == 200

    def test_the_last_super_admin_cannot_be_demoted(self, client, org, make_user):
        # U6.
        res = client.put(self.url(org.sam), headers=org.su, json={"role": "admin"})
        assert res.status_code == 409
        assert error_code(res) == service.LAST_SUPER_ADMIN
        make_user(name="Sue Super", email="sue@example.test", role=Role.super_admin)
        assert client.put(self.url(org.sam), headers=org.su, json={"role": "admin"}).status_code == 200

    def test_a_demoted_super_admin_loses_access_at_once(self, client, org, make_user):
        sue = make_user(name="Sue Super", email="sue@example.test", role=Role.super_admin)
        client.put(self.url(sue), headers=org.su, json={"role": "employee"})
        assert client.get("/api/users", headers=bearer(sue, Role.super_admin)).status_code == 403


# ------------------------------------------------------- deactivate, reactivate


class TestActivation:
    def test_deactivate_a_user(self, client, db, org):
        # USR-7, U2 and U5.
        login(client, "ann@example.test")
        res = client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        assert res.status_code == 200
        assert res.json()["isActive"] is False
        assert sessions(db, org.ann) == 0
        assert login(client, "ann@example.test").status_code == 401
        # Never deleted: still listed.
        listed = client.get("/api/users?isActive=false", headers=org.admin).json()["items"]
        assert [u["name"] for u in listed] == ["Ann Lee"]

    def test_a_super_admin_cannot_deactivate_themselves(self, client, org):
        # U6.
        res = client.post(f"/api/users/{org.sam.id}/deactivate", headers=org.su)
        assert res.status_code == 409
        assert error_code(res) == service.CANNOT_DEACTIVATE_SELF

    def test_a_manager_with_active_reports_cannot_be_deactivated(self, client, org):
        # U11.
        res = client.post(f"/api/users/{org.max.id}/deactivate", headers=org.su)
        assert res.status_code == 409
        assert error_code(res) == service.HAS_ACTIVE_REPORTS

    def test_deactivate_twice(self, client, org):
        client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        res = client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        assert (res.status_code, error_code(res)) == (409, service.ALREADY_INACTIVE)

    def test_reactivate_a_user(self, client, org):
        # USR-8.
        client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        res = client.post(f"/api/users/{org.ann.id}/reactivate", headers=org.su)
        assert res.status_code == 200
        assert res.json()["isActive"] is True
        assert login(client, "ann@example.test").status_code == 200
        res = client.post(f"/api/users/{org.ann.id}/reactivate", headers=org.su)
        assert (res.status_code, error_code(res)) == (409, service.ALREADY_ACTIVE)

    def test_reactivating_needs_an_active_department_and_manager(self, client, db, org):
        client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        org.engineering.is_active = False
        db.commit()
        res = client.post(f"/api/users/{org.ann.id}/reactivate", headers=org.su)
        assert (res.status_code, error_code(res)) == (409, service.DEPARTMENT_INACTIVE)

        org.engineering.is_active = True
        org.max.is_active = False
        db.commit()
        res = client.post(f"/api/users/{org.ann.id}/reactivate", headers=org.su)
        assert (res.status_code, error_code(res)) == (409, service.MANAGER_INACTIVE)


# ----------------------------------------------------------------- password


class TestResetPassword:
    def test_reset_a_password(self, client, db, org):
        # USR-9.
        login(client, "ann@example.test")
        res = client.post(f"/api/users/{org.ann.id}/reset-password", headers=org.su)
        assert res.status_code == 200
        password = res.json()["temporaryPassword"]
        assert sessions(db, org.ann) == 0
        assert login(client, "ann@example.test").status_code == 401
        session = login(client, "ann@example.test", password)
        assert (session.status_code, session.json()["mustChangePassword"]) == (200, True)

    def test_a_deactivated_user_is_reactivated_first(self, client, org):
        client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su)
        res = client.post(f"/api/users/{org.ann.id}/reset-password", headers=org.su)
        assert (res.status_code, error_code(res)) == (409, service.USER_INACTIVE)

    def test_temporary_passwords_follow_the_password_rules(self):
        for _ in range(50):
            value = service.temporary_password()
            assert len(value) == 12 and any(c.isalpha() for c in value) and any(c.isdigit() for c in value)


# ------------------------------------------------------------- move reports


class TestMoveReports:
    def test_move_the_active_reports(self, client, db, make_user, org):
        # USR-11. An inactive report stays where they are.
        old = make_user(name="Old Timer", email="old@example.test", manager_id=org.max.id, is_active=False)
        res = client.post(f"/api/users/{org.max.id}/move-reports", headers=org.su, json={"targetManagerId": org.ada.id})
        assert res.status_code == 200
        assert res.json() == {"movedCount": 2}
        db.expire_all()
        assert (db.get(User, org.ann.id).manager_id, db.get(User, org.ben.id).manager_id) == (org.ada.id, org.ada.id)
        assert db.get(User, old.id).manager_id == org.max.id
        # Now Max can be deactivated (U11).
        assert client.post(f"/api/users/{org.max.id}/deactivate", headers=org.su).status_code == 200

    def test_the_target_must_be_able_to_manage(self, client, org):
        res = client.post(f"/api/users/{org.max.id}/move-reports", headers=org.su, json={"targetManagerId": org.ann.id})
        assert (res.status_code, error_code(res)) == (409, service.MANAGER_ROLE)

    def test_the_target_cannot_report_to_the_old_manager(self, client, org):
        # U4: Ann would end up managing herself.
        client.put(f"/api/users/{org.ann.id}/role", headers=org.su, json={"role": "manager"})
        res = client.post(f"/api/users/{org.max.id}/move-reports", headers=org.su, json={"targetManagerId": org.ann.id})
        assert (res.status_code, error_code(res)) == (409, service.MANAGER_LOOP)

    def test_same_or_unknown_manager(self, client, org):
        res = client.post(f"/api/users/{org.max.id}/move-reports", headers=org.su, json={"targetManagerId": org.max.id})
        assert (res.status_code, error_code(res)) == (400, service.SAME_MANAGER)
        res = client.post("/api/users/999999/move-reports", headers=org.su, json={"targetManagerId": org.max.id})
        assert res.status_code == 404


# ------------------------------------------------------------------ import

HEADER = "name,email,role,departmentId,managerEmail\n"


class TestImport:
    def test_import_users(self, client, db, org):
        # USR-10. A manager can be an existing user or another row, before or after.
        csv = HEADER + (
            f"Zoe Lead,zoe@example.test,manager,{org.sales.id},max@example.test\n"
            f"Yan Dev,YAN@example.test,employee,{org.sales.id},zoe@example.test\n"
            "\n"
            f"Xia Ops,xia@example.test,employee,{org.engineering.id},\n"
        )
        res = client.post("/api/users/import", headers=org.su, json={"csv": "﻿" + csv})
        assert res.status_code == 201, res.text
        body = res.json()
        assert body["createdCount"] == 3
        assert [u["email"] for u in body["users"]] == ["zoe@example.test", "yan@example.test", "xia@example.test"]
        yan = db.scalar(select(User).where(User.email == "yan@example.test"))
        zoe = db.scalar(select(User).where(User.email == "zoe@example.test"))
        assert (yan.manager_id, zoe.manager_id, yan.must_change_password) == (zoe.id, org.max.id, True)
        password = body["users"][1]["temporaryPassword"]
        assert login(client, "yan@example.test", password).status_code == 200

    def test_every_problem_is_listed_and_nothing_is_created(self, client, db, org):
        csv = HEADER + (
            f"Al One,al@example.test,boss,{org.sales.id},\n"
            f"Bo Two,ann@example.test,employee,{org.sales.id},\n"
            f"Cy Three,cy@example.test,employee,999999,\n"
            f"Di Four,di@example.test,employee,{org.closed.id},nobody@example.test\n"
            f"Ed Five,ed@example.test,employee,{org.sales.id},ben@example.test\n"
            f"Fa Six,fa@example.test,manager,{org.sales.id},ga@example.test\n"
            f"Ga Seven,ga@example.test,manager,{org.sales.id},fa@example.test\n"
            f"Ha Eight,fa@example.test,employee,{org.sales.id},\n"
            "too,many,values,1,,extra\n"
        )
        before = db.scalar(select(func.count()).select_from(User))
        res = client.post("/api/users/import", headers=org.su, json={"csv": csv})
        assert res.status_code == 400
        assert error_code(res) == service.IMPORT_INVALID
        problems = {(d["row"], d["field"]) for d in res.json()["error"]["details"]}
        assert problems == {
            (2, "role"),
            (3, "email"),
            (4, "departmentId"),
            (5, "departmentId"),
            (5, "managerEmail"),
            (6, "managerEmail"),
            (7, "managerEmail"),
            (8, "managerEmail"),
            (9, "email"),
            (10, "row"),
        }
        db.expire_all()
        assert db.scalar(select(func.count()).select_from(User)) == before

    @pytest.mark.parametrize("csv", ["name,email\nA,a@example.test\n", HEADER, HEADER + "\n\n"])
    def test_a_wrong_header_or_an_empty_file(self, client, org, csv):
        res = client.post("/api/users/import", headers=org.su, json={"csv": csv})
        assert (res.status_code, error_code(res)) == (400, service.IMPORT_INVALID)


# ------------------------------------------------------------------ roles


@pytest.mark.parametrize("who", ["ada", "max", "ann"])
def test_only_the_super_admin_changes_users(client, org, who):
    # U8: admins read users but never change them.
    headers = bearer(getattr(org, who))
    calls = [
        ("post", "/api/users", new_user(org)),
        ("post", "/api/users/import", {"csv": HEADER}),
        ("patch", f"/api/users/{org.ben.id}", {"name": "Benny"}),
        ("put", f"/api/users/{org.ben.id}/manager", {"managerId": None}),
        ("put", f"/api/users/{org.ben.id}/role", {"role": "admin"}),
        ("post", f"/api/users/{org.ben.id}/deactivate", None),
        ("post", f"/api/users/{org.ben.id}/reactivate", None),
        ("post", f"/api/users/{org.ben.id}/reset-password", None),
        ("post", f"/api/users/{org.max.id}/move-reports", {"targetManagerId": org.ada.id}),
    ]
    for method, url, body in calls:
        res = client.request(method, url, headers=headers, json=body)
        assert res.status_code == 403, (method, url)


# ------------------------------------------------------------------ audit (U13)


def audit_rows(db, user_id: int) -> list[tuple[str, dict | None, dict | None, int]]:
    # End the test's transaction first, as in sessions().
    db.commit()
    rows = db.scalars(
        select(AuditLog).where(AuditLog.table_name == "users", AuditLog.record_key == str(user_id)).order_by(AuditLog.id)
    ).all()
    return [(row.action, row.old_values, row.new_values, row.actor_id) for row in rows]


class TestAuditRows:
    def test_create_writes_a_row_without_the_password(self, client, db, org):
        res = client.post("/api/users", headers=org.su, json=new_user(org))
        assert res.status_code == 201, res.text
        user_id = res.json()["user"]["id"]
        [(action, old, new, actor)] = audit_rows(db, user_id)
        assert (action, old, actor) == ("create", None, org.sam.id)
        assert new == {
            "name": "Nia New",
            "email": "nia@example.test",
            "role": "employee",
            "departmentId": org.engineering.id,
            "managerId": org.max.id,
            "mustChangePassword": True,
        }
        assert res.json()["temporaryPassword"] not in str(new)

    def test_update_logs_only_what_changed(self, client, db, org):
        body = {"name": "Ann Lee", "email": "ann.lee@example.test", "departmentId": org.sales.id}
        assert client.patch(f"/api/users/{org.ann.id}", headers=org.su, json=body).status_code == 200
        assert audit_rows(db, org.ann.id) == [
            (
                "update",
                {"email": "ann@example.test", "departmentId": org.engineering.id},
                {"email": "ann.lee@example.test", "departmentId": org.sales.id},
                org.sam.id,
            )
        ]

    def test_an_update_that_changes_nothing_writes_no_row(self, client, db, org):
        assert client.patch(f"/api/users/{org.ann.id}", headers=org.su, json={"name": "Ann Lee"}).status_code == 200
        assert audit_rows(db, org.ann.id) == []

    def test_role_manager_and_status_changes(self, client, db, org):
        assert client.put(f"/api/users/{org.ann.id}/role", headers=org.su, json={"role": "admin"}).status_code == 200
        res = client.put(f"/api/users/{org.ann.id}/manager", headers=org.su, json={"managerId": None})
        assert res.status_code == 200
        assert client.post(f"/api/users/{org.ann.id}/deactivate", headers=org.su).status_code == 200
        assert client.post(f"/api/users/{org.ann.id}/reactivate", headers=org.su).status_code == 200
        assert client.post(f"/api/users/{org.ann.id}/reset-password", headers=org.su).status_code == 200
        assert [(action, old, new) for action, old, new, _ in audit_rows(db, org.ann.id)] == [
            ("change_role", {"role": "employee"}, {"role": "admin"}),
            ("change_manager", {"managerId": org.max.id}, {"managerId": None}),
            ("deactivate", {"isActive": True}, {"isActive": False}),
            ("reactivate", {"isActive": False}, {"isActive": True}),
            ("reset_password", {"mustChangePassword": False}, {"mustChangePassword": True}),
        ]

    def test_moving_reports_writes_a_row_per_person(self, client, db, org):
        res = client.post(f"/api/users/{org.max.id}/move-reports", headers=org.su, json={"targetManagerId": org.ada.id})
        assert res.status_code == 200
        for report in (org.ann, org.ben):
            assert audit_rows(db, report.id) == [
                ("change_manager", {"managerId": org.max.id}, {"managerId": org.ada.id}, org.sam.id)
            ]

    def test_import_writes_a_create_row_per_user(self, client, db, org):
        csv = HEADER + f"Zoe Lead,zoe@example.test,manager,{org.sales.id},max@example.test\n"
        assert client.post("/api/users/import", headers=org.su, json={"csv": csv}).status_code == 201
        zoe = db.scalar(select(User).where(User.email == "zoe@example.test"))
        [(action, _, new, _)] = audit_rows(db, zoe.id)
        assert (action, new["managerId"], new["role"]) == ("create", org.max.id, "manager")

    def test_a_refused_change_writes_no_row(self, client, db, org):
        res = client.put(f"/api/users/{org.max.id}/role", headers=org.su, json={"role": "employee"})
        assert res.status_code == 409
        assert audit_rows(db, org.max.id) == []
