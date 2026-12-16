"""K5: each service writes its audit rows (L3, L4, L5, D2, D10).

test_audit_write.py checks the rules of audit.record(). These tests check the other side:
that every event of the catalogue reaches the log with the right table, record, action and
values, in the same transaction as the change, and that the events the log must NOT hold
(draft saves, a manager's peer change, a draft template edit) write nothing.
"""

from datetime import date

import pytest
from sqlalchemy import func, select, update

from app.models import (
    Assignment,
    AssignmentStatus,
    AuditLog,
    AuditLogHidden,
    CycleParticipant,
    CycleStatus,
    CycleType,
    Department,
    QuestionKind,
    ReviewType,
    User,
)
from app.services import (
    audit,
    cycles,
    departments,
    participants,
    peers,
    question_bank,
    reviews,
    templates,
)
from app.services.audit import AuditError
from tests import cycle_world, review_helpers
from tests.bank_helpers import Bank
from tests.conftest import bearer

# Fixtures of the other test modules. Assigning them here makes pytest collect them in this
# module without an import that every test argument would then shadow (ruff F811).
world = cycle_world.world
make_review = review_helpers.make_review
today = review_helpers.today  # autouse: the same fixed day as the review tests


def rows(db, table=None, action=None):
    """The stored audit rows as plain columns, so the session's cache cannot hide any."""
    query = select(
        AuditLog.id,
        AuditLog.actor_id,
        AuditLog.table_name,
        AuditLog.record_key,
        AuditLog.action,
        AuditLog.old_values,
        AuditLog.new_values,
        AuditLog.change_id,
    ).order_by(AuditLog.id)
    if table is not None:
        query = query.where(AuditLog.table_name == table)
    if action is not None:
        query = query.where(AuditLog.action == action)
    return db.execute(query).all()


def only(db, table, action=None):
    found = rows(db, table, action)
    assert len(found) == 1, found
    return found[0]


def hidden_from(db, row_id):
    return sorted(
        db.scalars(
            select(AuditLogHidden.user_id).where(AuditLogHidden.audit_log_id == row_id)
        )
    )


# ------------------------------------------------------------------ departments


class TestDepartments:
    def test_create_logs_the_new_department(self, db, admin):
        parent = departments.create_department(db, admin.id, "Engineering", None)
        child = departments.create_department(db, admin.id, "Platform", parent.id)

        first, second = rows(db, "departments")
        assert (first.record_key, first.action) == (str(parent.id), "create")
        assert first.old_values is None
        assert first.new_values == {"name": "Engineering", "parentId": None}
        assert second.record_key == str(child.id)
        assert second.new_values == {"name": "Platform", "parentId": parent.id}
        assert second.actor_id == admin.id

    def test_rename_logs_the_old_and_the_new_name(self, db, admin, make_department):
        department = make_department("Sales")

        departments.update_department(db, admin.id, department.id, name="Revenue")

        row = only(db, "departments", "rename")
        assert row.record_key == str(department.id)
        assert row.old_values == {"name": "Sales"}
        assert row.new_values == {"name": "Revenue"}

    def test_a_rename_to_the_same_name_logs_nothing(self, db, admin, make_department):
        department = make_department("Sales")

        departments.update_department(db, admin.id, department.id, name="Sales")

        assert rows(db) == []

    def test_a_rename_and_a_deactivate_in_one_request_share_a_change_id(
        self, db, admin, make_department
    ):
        department = make_department("Sales")

        departments.update_department(
            db, admin.id, department.id, name="Revenue", is_active=False
        )

        rename, deactivate = rows(db, "departments")
        assert (rename.action, deactivate.action) == ("rename", "deactivate")
        assert rename.change_id == deactivate.change_id
        assert deactivate.old_values == {"isActive": True}
        assert deactivate.new_values == {"isActive": False}

    def test_reactivate_logs_the_state_change(self, db, admin, make_department):
        department = make_department("Old", is_active=False)

        departments.update_department(db, admin.id, department.id, is_active=True)

        row = only(db, "departments", "reactivate")
        assert row.old_values == {"isActive": False}
        assert row.new_values == {"isActive": True}

    def test_move_logs_the_old_and_the_new_parent(self, db, admin, make_department):
        old_parent = make_department("A")
        new_parent = make_department("B")
        child = make_department("Child", parent=old_parent)

        departments.change_department_parent(db, admin.id, child.id, new_parent.id)

        row = only(db, "departments", "move")
        assert row.old_values == {"parentId": old_parent.id}
        assert row.new_values == {"parentId": new_parent.id}

    def test_move_users_logs_one_row_for_the_whole_move(
        self, db, admin, make_user, make_department
    ):
        source = make_department("Source")
        target = make_department("Target")
        for number in range(3):
            make_user(
                name=f"User {number}",
                email=f"user{number}@example.test",
                department_id=source.id,
            )

        moved = departments.move_users(db, admin.id, source.id, target.id)

        assert moved == 3
        row = only(db, "departments", "move_users")
        assert row.record_key == str(source.id)
        assert row.new_values == {"targetDepartmentId": target.id, "movedCount": 3}

    def test_move_users_with_nobody_to_move_logs_nothing(
        self, db, admin, make_department
    ):
        source = make_department("Source")
        target = make_department("Target")

        assert departments.move_users(db, admin.id, source.id, target.id) == 0

        assert rows(db) == []

    def test_a_refused_change_leaves_no_row(self, db, admin):
        departments.create_department(db, admin.id, "Sales", None)
        before = len(rows(db))

        with pytest.raises(Exception, match="DEPARTMENT_NAME_TAKEN|name"):
            departments.create_department(db, admin.id, "Sales", None)

        assert len(rows(db)) == before

    def test_the_change_and_its_row_are_saved_together(self, db, admin, monkeypatch):
        """D2: if the row cannot be written, the change is not saved either."""

        def refuse(*args, **kwargs):
            raise AuditError("refused")

        monkeypatch.setattr(audit, "record", refuse)

        with pytest.raises(AuditError):
            departments.create_department(db, admin.id, "Ghost", None)
        db.rollback()

        assert db.scalar(select(func.count()).select_from(Department)) == 0


# ----------------------------------------------------------------------- cycles


def new_cycle(**overrides):
    values = {
        "name": "Annual 2027",
        "type": CycleType.annual,
        "year": 2027,
        "start_date": date(2027, 1, 1),
        "end_date": date(2027, 12, 31),
    } | overrides
    return cycles.NewCycle(**values)


class TestCycles:
    def test_create_logs_the_fields_in_the_api_names(self, db, admin):
        cycle = cycles.create_cycle(db, admin.id, new_cycle())

        row = only(db, "cycles", "create")
        assert row.record_key == str(cycle.id)
        assert row.new_values == {
            "name": "Annual 2027",
            "type": "annual",
            "year": 2027,
            "startDate": "2027-01-01",
            "endDate": "2027-12-31",
        }

    def test_copy_names_the_source(self, db, admin):
        source = cycles.create_cycle(db, admin.id, new_cycle())

        copy = cycles.copy_cycle(
            db, admin.id, source.id, new_cycle(name="Annual 2028", year=2028)
        )

        row = rows(db, "cycles", "create")[-1]
        assert row.record_key == str(copy.id)
        assert row.new_values["copiedFromId"] == source.id

    def test_update_logs_only_the_changed_fields(self, db, admin):
        cycle = cycles.create_cycle(db, admin.id, new_cycle())

        cycles.update_cycle(
            db,
            admin.id,
            cycle.id,
            {"name": "Annual 2027 (v2)", "end_date": date(2027, 11, 30)},
        )

        row = only(db, "cycles", "update")
        assert row.old_values == {"name": "Annual 2027", "endDate": "2027-12-31"}
        assert row.new_values == {"name": "Annual 2027 (v2)", "endDate": "2027-11-30"}

    def test_an_update_that_changes_nothing_logs_nothing(self, db, admin):
        cycle = cycles.create_cycle(db, admin.id, new_cycle())
        before = len(rows(db))

        cycles.update_cycle(db, admin.id, cycle.id, {"name": cycle.name})

        assert len(rows(db)) == before

    def test_delete_keeps_the_name_after_the_cycle_is_gone(self, db, admin):
        cycle = cycles.create_cycle(db, admin.id, new_cycle())
        cycle_id = cycle.id

        cycles.delete_cycle(db, admin.id, cycle_id)

        row = only(db, "cycles", "delete")
        assert row.record_key == str(cycle_id)
        assert row.old_values == {"name": "Annual 2027", "type": "annual", "year": 2027}
        assert row.new_values is None

    def test_change_end_date_logs_both_dates(self, db, admin, make_cycle):
        cycle = make_cycle(status=CycleStatus.open, end_date=date(2099, 6, 30))

        cycles.change_end_date(db, admin.id, cycle.id, date(2099, 9, 30))

        row = only(db, "cycles", "change_end_date")
        assert row.old_values == {"endDate": "2099-06-30"}
        assert row.new_values == {"endDate": "2099-09-30"}

    def test_close_reopen_and_finalize_log_the_status_change(
        self, db, admin, make_review, give_reward_bands
    ):
        review = make_review()
        cycle_id = review.cycle.id
        give_reward_bands(review.cycle)

        cycles.close_cycle(db, admin.id, cycle_id)
        cycles.reopen_cycle(db, admin.id, cycle_id)
        cycles.close_cycle(db, admin.id, cycle_id)
        cycles.finalize_cycle(db, admin.id, cycle_id)

        found = [(r.action, r.old_values, r.new_values) for r in rows(db, "cycles")]
        assert found == [
            ("close", {"status": "open"}, {"status": "closed"}),
            ("reopen", {"status": "closed"}, {"status": "open"}),
            ("close", {"status": "open"}, {"status": "closed"}),
            ("finalize", {"status": "closed"}, {"status": "finalized"}),
        ]


class TestOpeningACycle:
    """C12, Q8: one row for the cycle, and one row for each question archived with it."""

    def build(self, db, client, admin, make_cycle, give_templates):
        bank = Bank(client, bearer(admin), db)
        criterion = bank.criterion("Craft")

        def draft(year):
            cycle = make_cycle(
                year=year,
                name=f"Annual {year}",
                start_date=date(year, 1, 1),
                end_date=date(year, 12, 31),
            )
            give_templates(cycle)
            return cycle

        def use(cycle, question_id):
            for review_type in ("self", "manager", "peer", "upward"):
                bank.use_in(cycle, question_id, review_type=review_type)

        return bank, criterion, draft, use

    def test_open_logs_the_counts_and_the_automatic_archive(
        self,
        db,
        client,
        admin,
        employee,
        make_cycle,
        give_templates,
        give_everyone_a_department,
    ):
        bank, criterion, draft, use = self.build(
            db, client, admin, make_cycle, give_templates
        )
        old_question = bank.question(criterion, "Retired question.")
        current_question = bank.question(criterion, "Current question.")

        # Q12: a question used by an opened cycle, but by none of the last three.
        for year in (2021, 2022, 2023):
            cycle = draft(year)
            if year == 2021:
                use(cycle, old_question)
            bank.set_status(cycle, CycleStatus.closed)
        target = draft(2024)
        use(target, current_question)
        give_everyone_a_department()

        cycles.open_cycle(db, admin.id, target.id)

        opened = only(db, "cycles", "open")
        participant_count = db.scalar(
            select(func.count())
            .select_from(CycleParticipant)
            .where(CycleParticipant.cycle_id == target.id)
        )
        assignment_count = db.scalar(
            select(func.count())
            .select_from(Assignment)
            .where(Assignment.cycle_id == target.id)
        )
        assert participant_count > 0
        assert opened.old_values == {"status": "draft"}
        assert opened.new_values == {
            "status": "open",
            "participantCount": participant_count,
            "assignmentCount": assignment_count,
            "skippedCount": 2,
            "archivedQuestionCount": 1,
        }
        archived = only(db, "questions", "archive")
        assert archived.record_key == str(old_question)
        assert archived.actor_id == admin.id
        assert archived.new_values == {
            "archived": True,
            "cycleId": target.id,
            "reason": "unused for 3 cycles",
        }
        # One transaction: the cycle row and the question row share a change id.
        assert archived.change_id == opened.change_id


# --------------------------------------------------------------- question bank


class TestQuestionBank:
    def test_criterion_create_update_delete(self, db, admin):
        criterion = question_bank.create_criterion(db, admin.id, "Craft", "How well")
        question_bank.update_criterion(
            db, admin.id, criterion.id, {"name": "Craftsmanship"}
        )
        question_bank.delete_criterion(db, admin.id, criterion.id)

        created, updated, deleted = rows(db, "criteria")
        assert created.new_values == {"name": "Craft", "description": "How well"}
        assert updated.old_values == {"name": "Craft"}
        assert updated.new_values == {"name": "Craftsmanship"}
        assert deleted.old_values == {
            "name": "Craftsmanship",
            "description": "How well",
        }
        assert {r.record_key for r in (created, updated, deleted)} == {
            str(criterion.id)
        }

    def test_question_create_update_copy_delete(self, db, admin):
        criterion = question_bank.create_criterion(db, admin.id, "Craft", None)
        detail = question_bank.create_question(
            db, admin.id, criterion.id, "Ships work.", QuestionKind.rating
        )
        question_bank.update_question(
            db, admin.id, detail.question.id, {"text": "Ships good work."}
        )
        copy = question_bank.copy_question(db, admin.id, detail.question.id, {})
        question_bank.delete_question(db, admin.id, copy.question.id)

        created, updated, copied, deleted = rows(db, "questions")
        assert created.new_values == {
            "criterionId": criterion.id,
            "text": "Ships work.",
            "kind": "rating",
        }
        assert updated.old_values == {"text": "Ships work."}
        assert updated.new_values == {"text": "Ships good work."}
        assert copied.record_key == str(copy.question.id)
        assert copied.new_values["copiedFromId"] == detail.question.id
        assert deleted.record_key == str(copy.question.id)
        assert deleted.old_values["text"] == "Ships good work."

    def test_archive_and_unarchive_log_the_state(self, db, admin):
        criterion = question_bank.create_criterion(db, admin.id, "Craft", None)
        detail = question_bank.create_question(
            db, admin.id, criterion.id, "Ships work.", QuestionKind.rating
        )

        question_bank.archive_question(db, admin.id, detail.question.id)
        question_bank.archive_question(db, admin.id, detail.question.id)  # no change
        question_bank.unarchive_question(db, admin.id, detail.question.id)

        _, archived, unarchived = rows(db, "questions")
        assert (archived.action, archived.new_values) == ("archive", {"archived": True})
        assert (unarchived.action, unarchived.new_values) == (
            "unarchive",
            {"archived": False},
        )

    def test_a_refused_question_leaves_no_row(self, db, admin):
        with pytest.raises(Exception, match="rit"):
            question_bank.create_question(
                db, admin.id, 999_999, "Orphan.", QuestionKind.rating
            )

        assert rows(db) == []


class TestTemplates:
    def test_adding_an_archived_question_unarchives_it_and_logs_the_template(
        self, db, client, admin, make_cycle, give_templates
    ):
        bank = Bank(client, bearer(admin), db)
        question_id = bank.question(bank.criterion("Craft"))
        question_bank.archive_question(db, admin.id, question_id)
        cycle = make_cycle()
        give_templates(cycle)
        template_id = bank.template(cycle, "peer")

        assert bank.add(template_id, question_id).status_code == 201

        row = only(db, "questions", "unarchive")
        assert row.record_key == str(question_id)
        assert row.actor_id == admin.id
        assert row.old_values == {"archived": True}
        assert row.new_values == {"archived": False, "templateId": template_id}

    def test_editing_a_draft_template_is_not_logged(
        self, db, client, admin, make_cycle, give_templates
    ):
        """T10: draft template edits stay out of the log."""
        bank = Bank(client, bearer(admin), db)
        question_id = bank.question(bank.criterion("Craft"))
        cycle = make_cycle()
        give_templates(cycle)
        template_id = bank.use_in(cycle, question_id, review_type="peer")

        other_id = bank.question(bank.criterion("Other"), "Another.")
        before = rows(db)

        templates.rename_template(db, template_id, "A new name")
        assert bank.add(template_id, other_id).status_code == 201

        assert rows(db) == before
        # Only the bank's own rows are there: the two creates, not the template edits.
        assert {r.table_name for r in before} == {"criteria", "questions"}


# ----------------------------------------------------------------- participants


class TestParticipants:
    def test_add_logs_the_snapshot_and_the_new_reviews(
        self, db, admin, world, make_user
    ):
        eve = make_user(
            name="Eve Evans",
            email="eve@example.test",
            department_id=world.engineering.id,
            manager_id=world.ann.id,
        )

        participants.add_participant(db, admin.id, world.cycle.id, eve.id)

        row = only(db, "cycle_participants", "add")
        assert row.record_key == f"{world.cycle.id}:{eve.id}"
        created = db.scalar(
            select(func.count())
            .select_from(Assignment)
            .where(
                Assignment.cycle_id == world.cycle.id,
                (Assignment.reviewer_id == eve.id) | (Assignment.reviewee_id == eve.id),
            )
        )
        assert row.new_values == {
            "departmentId": world.engineering.id,
            "managerId": world.ann.id,
            "assignmentCount": created,
        }
        assert hidden_from(db, row.id) == []

    def test_refresh_with_a_new_manager_hides_the_row_from_all_three(
        self, db, admin, world
    ):
        db.execute(
            update(User)
            .where(User.id == world.bob.id)
            .values(department_id=world.sales.id, manager_id=world.cy.id)
        )
        db.commit()

        result = participants.refresh_participant(
            db, admin.id, world.cycle.id, world.bob.id
        )

        row = only(db, "cycle_participants", "refresh")
        assert row.record_key == f"{world.cycle.id}:{world.bob.id}"
        assert row.old_values == {
            "departmentId": world.engineering.id,
            "managerId": world.ann.id,
        }
        assert row.new_values["departmentId"] == world.sales.id
        assert row.new_values["managerId"] == world.cy.id
        assert row.new_values["createdAssignmentIds"] == result.created_ids
        removed = {
            item["assignmentId"] for item in row.new_values["removedAssignments"]
        }
        assert removed == {
            world.ids["manager_ann_bob"],
            world.ids["upward_bob_ann"],
            world.ids["peer_bob_cy"],
            world.ids["peer_cy_bob"],
        }
        # L6, D10: ids only, no names. The row names reviewers, so three people never see it.
        assert "name" not in str(row.new_values).lower().replace("assignment", "")
        assert hidden_from(db, row.id) == sorted(
            [world.bob.id, world.ann.id, world.cy.id]
        )

    def test_refresh_of_the_department_only_names_no_reviewer(self, db, admin, world):
        db.execute(
            update(User)
            .where(User.id == world.cy.id)
            .values(department_id=world.engineering.id, manager_id=world.ann.id)
        )
        db.commit()

        participants.refresh_participant(db, admin.id, world.cycle.id, world.cy.id)

        row = only(db, "cycle_participants", "refresh")
        assert row.old_values == {"departmentId": world.sales.id}
        assert row.new_values == {"departmentId": world.engineering.id}
        assert hidden_from(db, row.id) == []


class TestPeers:
    def test_an_admin_adding_a_peer_is_logged_on_the_reviewee_and_hidden_from_them(
        self, db, admin, world
    ):
        peers.add_peer(db, admin, world.cycle.id, world.cy.id, world.dee.id)

        row = only(db, "cycle_participants", "add_peer")
        assert row.record_key == f"{world.cycle.id}:{world.cy.id}"
        assignment_id = db.scalar(
            select(Assignment.id).where(
                Assignment.reviewer_id == world.dee.id,
                Assignment.reviewee_id == world.cy.id,
                Assignment.review_type == ReviewType.peer,
            )
        )
        assert row.new_values == {"assignmentId": assignment_id, "peerId": world.dee.id}
        assert row.actor_id == admin.id
        assert hidden_from(db, row.id) == [world.cy.id]

    def test_an_admin_removing_a_peer_logs_what_was_removed(self, db, admin, world):
        peers.remove_peer(db, admin, world.cycle.id, world.cy.id, world.bob.id)

        row = only(db, "cycle_participants", "remove_peer")
        assert row.old_values == {
            "assignmentId": world.ids["peer_bob_cy"],
            "peerId": world.bob.id,
            "status": "pending",
        }
        assert hidden_from(db, row.id) == [world.cy.id]

    def test_a_managers_peer_change_is_not_logged(self, db, world):
        """P12: only an admin's change reaches the log."""
        peers.add_peer(db, world.ann, world.cycle.id, world.bob.id, world.dee.id)
        peers.remove_peer(db, world.ann, world.cycle.id, world.bob.id, world.dee.id)

        assert rows(db) == []


# ---------------------------------------------------------------------- reviews


class TestSubmit:
    def rated(self, review):
        return [
            reviews.AnswerInput(question.id, 4, "Private words.")
            for question in review.questions[:2]
        ]

    def test_a_draft_save_is_not_logged(self, db, make_review):
        """L5: saving a draft writes nothing."""
        review = make_review()

        reviews.save_answers(db, review.reviewer, review.id, self.rated(review))

        assert rows(db) == []

    def test_submit_logs_the_status_and_a_count_and_no_answer(self, db, make_review):
        review = make_review()
        reviews.save_answers(db, review.reviewer, review.id, self.rated(review))

        reviews.submit(db, review.reviewer, review.id)

        row = only(db, "assignments", "submit")
        assert row.record_key == str(review.id)
        assert row.actor_id == review.reviewer.id
        assert row.old_values == {"status": "draft"}
        assert row.new_values == {"status": "submitted", "ratedQuestionCount": 2}
        assert "Private words." not in str(row)
        assert hidden_from(db, row.id) == [review.reviewee.id]

    def test_a_refused_submit_logs_nothing(self, db, make_review):
        review = make_review()

        with pytest.raises(Exception, match="REVIEW_INCOMPLETE|rating"):
            reviews.submit(db, review.reviewer, review.id)

        assert rows(db) == []
        status = db.scalar(select(Assignment.status).where(Assignment.id == review.id))
        assert status != AssignmentStatus.submitted


class TestReadingWhatWasWritten:
    def test_the_log_endpoint_shows_a_department_change(
        self, db, client, admin, make_department
    ):
        department = make_department("Sales")
        departments.update_department(db, admin.id, department.id, name="Revenue")

        response = client.get(
            f"/api/audit-log/departments/{department.id}", headers=bearer(admin)
        )

        assert response.status_code == 200
        item = response.json()["items"][0]
        assert item["action"] == "rename"
        assert item["oldValues"] == {"name": "Sales"}
        assert item["newValues"] == {"name": "Revenue"}
        assert item["actor"]["id"] == admin.id
