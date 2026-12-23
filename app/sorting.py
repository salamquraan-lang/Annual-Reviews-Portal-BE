"""Sorting for list endpoints: ?sortBy=<field>&sortDir=asc|desc."""

import enum
from typing import Any


class SortDir(enum.StrEnum):
    asc = "asc"
    desc = "desc"


class UserSort(enum.StrEnum):
    name = "name"
    email = "email"
    role = "role"
    department = "department"
    is_active = "isActive"


class QuestionSort(enum.StrEnum):
    text = "text"
    criterion = "criterion"
    kind = "kind"


class ResultSort(enum.StrEnum):
    name = "name"
    department = "department"
    manager = "manager"
    calculated_score = "calculatedScore"
    final_score = "finalScore"


class ProposalSort(enum.StrEnum):
    name = "name"
    department = "department"
    score = "score"
    raise_amount = "raise"
    bonus_amount = "bonus"
    status = "status"


def sort_clauses(column: Any, direction: SortDir, *tie_breakers: Any) -> list[Any]:
    """ORDER BY parts for one sort column.

    Empty values come last in both directions, so rows without a score never fill the first page.
    The tie breakers (an id) always run ascending, so equal values keep one fixed order and paging
    never repeats or skips a row.
    """
    ordered = column.desc() if direction is SortDir.desc else column.asc()
    return [column.is_(None), ordered, *(tie.asc() for tie in tie_breakers)]
