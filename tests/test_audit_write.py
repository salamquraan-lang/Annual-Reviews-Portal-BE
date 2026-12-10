"""AUD-1: writing audit rows (L1, L2, L3, L6). A row and its change are saved as one."""

from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from app.models import (
    AuditAction,
    AuditLog,
    AuditLogHidden,
    AuditTable,
    CycleStatus,
    Department,
)
from app.services import audit
from app.services.audit import AuditError

# MySQL's error number for SIGNAL SQLSTATE '45000', which the triggers raise.
MYSQL_SIGNAL = 1644

T = AuditTable
A = AuditAction


def stored_rows(db):
    """The stored rows as plain columns, so the session's cache cannot hide anything."""
    return db.execute(
        select(
            AuditLog.id,
            AuditLog.created_at,
            AuditLog.actor_id,
            AuditLog.table_name,
            AuditLog.record_key,
            AuditLog.action,
            AuditLog.old_values,
            AuditLog.new_values,
            AuditLog.change_id,
        ).order_by(AuditLog.id)
    ).all()


def hidden_rows(db):
    return db.execute(
        select(AuditLogHidden.audit_log_id, AuditLogHidden.user_id).order_by(
            AuditLogHidden.user_id
        )
    ).all()


class TestRecord:
    def test_writes_one_row_with_only_the_changed_fields(
        self, db, admin, make_department
    ):
        department = make_department("Sales")

        row = audit.record(
            db,
            actor_id=admin.id,
            table=T.departments,
            record=department.id,
            action=A.rename,
            old={"name": "Sales"},
            new={"name": "Sales EU"},
        )
        db.commit()

        (stored,) = stored_rows(db)
        assert stored.actor_id == admin.id
        assert stored.table_name == "departments"
        assert stored.record_key == str(department.id)
        assert stored.action == "rename"
        assert stored.old_values == {"name": "Sales"}
        assert stored.new_values == {"name": "Sales EU"}
        # The time in memory is the stored time: it is cut to milliseconds first.
        assert stored.created_at == row.created_at
        assert row.created_at.microsecond % 1000 == 0

    def test_stores_a_two_part_key_as_text(self, db, admin):
        audit.record(
            db,
            actor_id=admin.id,
            table=T.results,
            record=(12, 34),
            action=A.adjust,
            new={"adjustedScore": Decimal("4.25")},
            reason="Late feedback.",
        )
        db.commit()

        (stored,) = stored_rows(db)
        assert stored.record_key == "12:34"

    def test_puts_the_reason_into_the_new_values(self, db, admin):
        audit.record(
            db,
            actor_id=admin.id,
            table=T.reward_proposals,
            record=7,
            action=A.reverse,
            old={"status": "approved"},
            new={"status": "proposed"},
            reason="Approved by mistake.",
        )
        db.commit()

        (stored,) = stored_rows(db)
        assert stored.new_values == {
            "status": "proposed",
            "reason": "Approved by mistake.",
        }

    def test_turns_dates_decimals_and_enums_into_plain_json(self, db, admin):
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycles,
            record=3,
            action=A.update,
            old={"endDate": date(2026, 12, 31), "status": CycleStatus.draft},
            new={"endDate": date(2027, 1, 15), "status": CycleStatus.draft},
        )
        audit.record(
            db,
            actor_id=admin.id,
            table=T.reward_proposals,
            record=8,
            action=A.adjust,
            new={"raisePct": Decimal("3.50")},
            reason="Market rate.",
        )
        db.commit()

        first, second = stored_rows(db)
        assert first.old_values == {"endDate": "2026-12-31", "status": "draft"}
        # A decimal keeps its exact digits.
        assert second.new_values["raisePct"] == "3.50"

    def test_rows_of_one_transaction_share_a_change_id_and_the_next_gets_another(
        self, db, admin
    ):
        for question_id in (1, 2):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.questions,
                record=question_id,
                action=A.archive,
                new={"archived": True, "cycleId": 5},
                reason="unused for 3 cycles",
            )
        db.commit()
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycles,
            record=5,
            action=A.close,
            new={"status": "closed"},
        )
        db.commit()

        first, second, third = stored_rows(db)
        assert first.change_id == second.change_id
        assert third.change_id != first.change_id
        assert len(first.change_id) == 32

    def test_stores_who_the_row_is_hidden_from_once_each(self, db, admin, make_user):
        reviewee = make_user(name="Rae Reviewee", email="rae@example.test")

        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycle_participants,
            record=(1, reviewee.id),
            action=A.add_peer,
            new={"assignmentId": 9, "peerId": admin.id},
            hidden_from=[reviewee.id, None, reviewee.id],
        )
        db.commit()

        (stored,) = stored_rows(db)
        assert [tuple(row) for row in hidden_rows(db)] == [(stored.id, reviewee.id)]


class TestRefuses:
    """A wrong row is a bug in the caller. It fails before anything is saved."""

    @pytest.mark.parametrize(
        ("table", "action", "new"),
        [
            # An action that does not fit the table.
            (T.departments, A.finalize, {"name": "X"}),
            # A key that is not on the table's list (L6 allow-list).
            (T.departments, A.create, {"name": "X", "budget": 5}),
            # A forbidden key, even nested deep inside an allowed one (L6 deny-list).
            (
                T.cycle_participants,
                A.refresh,
                {"removedAssignments": [{"comment": "secret"}]},
            ),
            (
                T.cycle_participants,
                A.refresh,
                {"removedAssignments": [{"password_hash": "x"}]},
            ),
            # A float has no exact form. Scores and percentages are Decimal.
            (T.results, A.adjust, {"adjustedScore": 4.25}),
            # A value with no JSON form.
            (T.cycles, A.update, {"name": object()}),
        ],
    )
    def test_refuses_values_the_rules_do_not_allow(self, db, admin, table, action, new):
        with pytest.raises(AuditError):
            audit.record(
                db, actor_id=admin.id, table=table, record=1, action=action, new=new
            )

    @pytest.mark.parametrize("actor_id", [0, -1, True, "1", None])
    def test_refuses_an_actor_that_is_not_a_user_id(self, db, actor_id):
        with pytest.raises(AuditError):
            audit.record(
                db,
                actor_id=actor_id,
                table=T.cycles,
                record=1,
                action=A.open,
                new={"status": "open"},
            )

    @pytest.mark.parametrize(
        "record", [0, -5, True, (), (1, 2, 3, 4), (1, "2"), 2_147_483_648]
    )
    def test_refuses_a_record_key_that_is_not_made_of_ids(self, db, admin, record):
        with pytest.raises(AuditError):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.cycles,
                record=record,
                action=A.open,
                new={"status": "open"},
            )

    @pytest.mark.parametrize("reason", ["", "   ", "x" * 501, 5])
    def test_refuses_a_bad_reason(self, db, admin, reason):
        with pytest.raises(AuditError):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.reward_proposals,
                record=1,
                action=A.reverse,
                new={"status": "proposed"},
                reason=reason,
            )

    def test_refuses_values_that_are_too_large(self, db, admin):
        huge = [{"assignmentId": index, "status": "draft"} for index in range(1000)]

        with pytest.raises(AuditError):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.cycle_participants,
                record=(1, 2),
                action=A.refresh,
                new={"removedAssignments": huge},
            )

    def test_the_error_names_the_key_but_never_the_value(self, db, admin):
        with pytest.raises(AuditError) as caught:
            audit.record(
                db,
                actor_id=admin.id,
                table=T.users,
                record=1,
                action=A.update,
                new={"password": "S3cret!"},
            )

        assert "password" in str(caught.value)
        assert "S3cret!" not in str(caught.value)


class TestTogetherWithTheChange:
    """Decision D2: the row lives in the caller's transaction."""

    def test_a_change_that_rolls_back_leaves_no_row(self, db, admin, make_department):
        department = make_department("Sales")

        department.name = "Sales EU"
        audit.record(
            db,
            actor_id=admin.id,
            table=T.departments,
            record=department.id,
            action=A.rename,
            old={"name": "Sales"},
            new={"name": "Sales EU"},
        )
        db.flush()
        db.rollback()

        assert stored_rows(db) == []
        assert (
            db.scalar(select(Department.name).where(Department.id == department.id))
            == "Sales"
        )

    def test_a_refused_row_means_the_change_is_not_saved(
        self, db, admin, make_department
    ):
        department = make_department("Sales")

        department.name = "Sales EU"
        with pytest.raises(AuditError):
            audit.record(
                db,
                actor_id=admin.id,
                table=T.departments,
                record=department.id,
                action=A.rename,
                new={"name": "Sales EU", "token": "abc"},
            )
        # A service never reaches its commit after the error. Its session rolls back.
        db.rollback()

        assert (
            db.scalar(select(Department.name).where(Department.id == department.id))
            == "Sales"
        )


class TestAppendOnly:
    """L1: the database itself refuses to change or remove a row (decision D1)."""

    @pytest.mark.parametrize(
        "statement",
        [
            "UPDATE audit_log SET action = 'delete'",
            "DELETE FROM audit_log",
            "UPDATE audit_log_hidden_from SET user_id = user_id",
            "DELETE FROM audit_log_hidden_from",
        ],
    )
    def test_the_database_refuses(self, db, admin, make_user, statement):
        other = make_user(name="Oli Other", email="oli@example.test")
        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycle_participants,
            record=(1, other.id),
            action=A.remove_peer,
            old={"assignmentId": 3, "peerId": admin.id, "status": "pending"},
            hidden_from=[other.id],
        )
        db.commit()

        with pytest.raises(OperationalError) as caught:
            db.execute(text(statement))
        db.rollback()

        assert caught.value.orig.args[0] == MYSQL_SIGNAL
        assert len(stored_rows(db)) == 1
        assert len(hidden_rows(db)) == 1

    def test_the_stored_time_is_the_time_of_the_row(self, db, admin, monkeypatch):
        moment = datetime(2026, 12, 3, 8, 30, 15, 123000)
        monkeypatch.setattr(audit, "_now", lambda: moment)

        audit.record(
            db,
            actor_id=admin.id,
            table=T.cycles,
            record=1,
            action=A.open,
            new={"status": "open"},
        )
        db.commit()

        (stored,) = stored_rows(db)
        assert stored.created_at == moment
