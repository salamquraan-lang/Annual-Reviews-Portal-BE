# ruff: noqa: F811
# The fixtures are imported by name, and each test takes them as arguments.
"""What the cycle endpoints do with templates and the question bank: T9, T7, CYC-8, C3, T6, QB-14.

test_templates.py tests the template service on its own. These tests go through the cycle API.
"""

from sqlalchemy import select

from app.models import CycleStatus, Template
from tests.bank_helpers import admin, auth, bank, make_cycle, order, template_ids  # noqa: F401

BASE = "/api/cycles"
REVIEW_TYPES = ("self", "manager", "peer", "upward")


def new_cycle(year: int = 2030) -> dict:
    return {
        "name": f"Annual {year}",
        "type": "annual",
        "year": year,
        "startDate": f"{year}-01-01",
        "endDate": f"{year}-12-31",
    }


def create(client, auth, year: int = 2030) -> int:
    res = client.post(BASE, json=new_cycle(year), headers=auth)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def templates_of(client, auth, cycle_id: int) -> list[dict]:
    res = client.get(f"{BASE}/{cycle_id}/templates", headers=auth)
    assert res.status_code == 200, res.text
    return res.json()


class TestNewCycle:
    def test_a_new_cycle_has_four_empty_templates(self, client, auth):
        cycle_id = create(client, auth)

        rows = templates_of(client, auth, cycle_id)

        assert [(row["reviewType"], row["questionCount"]) for row in rows] == [(t, 0) for t in REVIEW_TYPES]


class TestCopiedCycle:
    def test_a_copied_cycle_has_the_same_questions_in_the_same_order_with_the_same_weights(self, client, auth, bank):
        source = create(client, auth, year=2029)
        communication, teamwork = bank.criterion("Communication"), bank.criterion("Teamwork")
        c1, c2 = bank.question(communication, "C1."), bank.question(communication, "C2.")
        t1 = bank.question(teamwork, "T1.")
        manager = bank.template(_Cycle(source), "manager")
        for question_id, weight in ((c1, 2), (c2, 3), (t1, 5)):
            assert bank.add(manager, question_id, weight).status_code == 201
        expected = bank.get_template(manager)

        res = client.post(f"{BASE}/{source}/copy", json=new_cycle(2030), headers=auth)

        assert res.status_code == 201, res.text
        copy = bank.get_template(bank.template(_Cycle(res.json()["id"]), "manager"))
        assert order(copy) == order(expected) == [c1, c2, t1]
        assert _weights(copy) == _weights(expected) == [2, 3, 5]
        # The other three templates were copied too, and they are still empty.
        assert [row["questionCount"] for row in templates_of(client, auth, res.json()["id"])] == [0, 3, 0, 0]


class TestDeleteDraft:
    def test_deleting_a_draft_cycle_deletes_its_templates(self, client, db, auth, bank):
        cycle_id = create(client, auth)
        question = bank.question(bank.criterion())
        bank.add(bank.template(_Cycle(cycle_id), "peer"), question)
        assert db.scalars(select(Template).where(Template.cycle_id == cycle_id)).all()

        assert client.delete(f"{BASE}/{cycle_id}", headers=auth).status_code == 204

        assert db.scalars(select(Template).where(Template.cycle_id == cycle_id)).all() == []
        # The question stays in the bank.
        assert client.get(f"/api/questions/{question}", headers=auth).status_code == 200


class TestOpenNeedsGoodTemplates:
    """C3, T6: a cycle opens only when each of its four templates has a rating question."""

    @staticmethod
    def fill_all(bank, cycle, question: int) -> None:
        for review_type in REVIEW_TYPES:
            bank.use_in(cycle, question, review_type=review_type)

    def open_and_read_problems(self, client, auth, cycle) -> list[str]:
        res = client.post(f"{BASE}/{cycle.id}/open", headers=auth)
        assert res.status_code == 409, res.text
        assert res.json()["error"]["code"] == "CYCLE_NOT_READY"
        return [problem["code"] for problem in res.json()["error"]["details"]]

    def test_refuses_to_open_when_a_template_is_missing(
        self, client, db, auth, bank, make_cycle, give_everyone_a_department
    ):
        cycle = make_cycle()
        self.fill_all(bank, cycle, bank.question(bank.criterion()))
        db.delete(db.get(Template, template_ids(db, cycle)["upward"]))
        db.commit()
        give_everyone_a_department()

        assert self.open_and_read_problems(client, auth, cycle) == ["TEMPLATE_MISSING"]

    def test_refuses_to_open_when_a_template_has_no_questions(
        self, client, auth, bank, make_cycle, give_everyone_a_department
    ):
        cycle = make_cycle()
        for review_type in ("self", "manager", "peer"):
            bank.use_in(cycle, bank.question(bank.criterion(f"C {review_type}")), review_type=review_type)
        give_everyone_a_department()

        assert self.open_and_read_problems(client, auth, cycle) == ["TEMPLATE_EMPTY"]

    def test_refuses_to_open_when_a_template_has_only_text_questions(
        self, client, auth, bank, make_cycle, give_everyone_a_department
    ):
        cycle = make_cycle()
        criterion = bank.criterion()
        for review_type in ("self", "manager", "peer"):
            bank.use_in(cycle, bank.question(criterion, f"Rated {review_type}."), review_type=review_type)
        bank.use_in(cycle, bank.question(criterion, "Free text.", kind="text"), review_type="upward")
        give_everyone_a_department()

        assert self.open_and_read_problems(client, auth, cycle) == ["TEMPLATE_NO_RATING_QUESTION"]

    def test_opens_when_every_template_has_a_rating_question(
        self, client, auth, bank, make_cycle, give_everyone_a_department
    ):
        cycle = make_cycle()
        self.fill_all(bank, cycle, bank.question(bank.criterion()))
        give_everyone_a_department()

        res = client.post(f"{BASE}/{cycle.id}/open", headers=auth)

        assert res.status_code == 200, res.text
        assert res.json()["status"] == "open"


class TestOpenArchivesUnusedQuestions:
    def test_opening_archives_a_question_that_the_last_3_opened_cycles_do_not_use(
        self, client, db, auth, bank, make_cycle, give_everyone_a_department
    ):
        criterion = bank.criterion()
        old, current = bank.question(criterion, "Old."), bank.question(criterion, "Current.")
        # An old cycle used both questions. The 2 cycles after it, and the one that opens, use only "current".
        first = make_cycle()
        bank.use_in(first, old, current)
        bank.set_status(first, CycleStatus.finalized)
        for _ in range(2):
            cycle = make_cycle()
            bank.use_in(cycle, current)
            bank.set_status(cycle, CycleStatus.finalized)
        opening = make_cycle()
        for review_type in REVIEW_TYPES:
            bank.use_in(opening, current, review_type=review_type)
        give_everyone_a_department()

        res = client.post(f"{BASE}/{opening.id}/open", headers=auth)

        assert res.status_code == 200, res.text
        assert _archived(client, auth, old) is True
        assert _archived(client, auth, current) is False


class _Cycle:
    """The helpers of Bank only need the id of a cycle."""

    def __init__(self, cycle_id: int) -> None:
        self.id = cycle_id


def _weights(template: dict) -> list[int | None]:
    return [question["weight"] for section in template["sections"] for question in section["questions"]]


def _archived(client, auth, question_id: int) -> bool:
    res = client.get(f"/api/questions/{question_id}", headers=auth)
    assert res.status_code == 200, res.text
    return res.json()["archivedAt"] is not None

