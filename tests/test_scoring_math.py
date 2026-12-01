"""The scoring and band math (S1 to S7, RW1, RW2), on plain values."""

from decimal import Decimal
from fractions import Fraction

import pytest

from app.models import ReviewType, ScoreGroup
from app.services.rewards import GAP, NO_BANDS, OVERLAP, Range, band_for, band_problems_of
from app.services.scoring import (
    DEFAULT_WEIGHTS,
    WEIGHTS_SUM,
    WEIGHTS_UPWARD,
    final_score,
    round_score,
    type_scores,
    weight_problems_of,
    weighted_average,
)

SELF, MANAGER, PEER, UPWARD = ReviewType.self_, ReviewType.manager, ReviewType.peer, ReviewType.upward
WITHOUT = DEFAULT_WEIGHTS[ScoreGroup.without_reports]
MANAGERS = DEFAULT_WEIGHTS[ScoreGroup.managers]


def D(value: str) -> Decimal:
    return Decimal(value)


# ------------------------------------------------------------------ scores


def test_review_score_is_the_weighted_average_of_its_ratings():
    # S1: 4 counted once and 2 counted three times.
    assert weighted_average([(4, 1), (2, 3)]) == Fraction(10, 4)


def test_review_score_without_ratings_is_none():
    assert weighted_average([]) is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [(Fraction(25, 8), "3.13"), (Fraction(3124, 1000), "3.12"), (Fraction(22, 7), "3.14"), (Fraction(5), "5.00")],
)
def test_scores_round_half_up_to_two_decimals(value, expected):
    # S6.
    assert round_score(value) == D(expected)


def test_peer_and_upward_need_three_responses():
    # S2: two peer reviews give no peer score. Self and manager need one.
    types = {t.review_type: t for t in type_scores({SELF: [Fraction(4)], PEER: [Fraction(3), Fraction(5)]}, WITHOUT)}
    assert types[SELF].score == 4 and types[SELF].included
    assert types[PEER].score is None and types[PEER].responses == 2 and not types[PEER].included
    assert types[MANAGER].score is None and types[MANAGER].responses == 0


def test_type_score_is_the_plain_average_of_its_reviews():
    types = {t.review_type: t for t in type_scores({PEER: [Fraction(3), Fraction(4), Fraction(5)]}, WITHOUT)}
    assert types[PEER].score == 4 and types[PEER].responses == 3


def test_final_score_leaves_missing_types_out():
    # S3: self 4 (20) and manager 3 (50). The missing peer type is not counted as 0.
    types = type_scores({SELF: [Fraction(4)], MANAGER: [Fraction(3)]}, WITHOUT)
    assert final_score(types) == Fraction(4 * 20 + 3 * 50, 70)
    assert round_score(final_score(types)) == D("3.29")


def test_a_type_with_weight_zero_is_not_included():
    weights = {SELF: 0, MANAGER: 100, PEER: 0, UPWARD: 0}
    types = type_scores({SELF: [Fraction(1)], MANAGER: [Fraction(5)]}, weights)
    assert final_score(types) == 5
    assert [t.review_type for t in types if t.included] == [MANAGER]


def test_no_included_type_means_no_final_score():
    # S5.
    assert final_score(type_scores({}, MANAGERS)) is None
    assert final_score(type_scores({PEER: [Fraction(5), Fraction(5)]}, MANAGERS)) is None


# ----------------------------------------------------------------- weights


def test_default_weights_are_the_pdf_ones():
    # S8.
    assert WITHOUT == {MANAGER: 50, PEER: 30, SELF: 20, UPWARD: 0}
    assert MANAGERS == {MANAGER: 40, PEER: 25, UPWARD: 20, SELF: 15}
    assert weight_problems_of(DEFAULT_WEIGHTS) == []


def test_weights_must_add_up_to_100_and_upward_is_zero_without_reports():
    weights = {
        ScoreGroup.without_reports: {SELF: 20, MANAGER: 50, PEER: 20, UPWARD: 10},
        ScoreGroup.managers: {SELF: 15, MANAGER: 40, PEER: 25, UPWARD: 10},
    }
    codes = [code for code, _ in weight_problems_of(weights)]
    assert codes == [WEIGHTS_SUM, WEIGHTS_UPWARD]


# ------------------------------------------------------------------- bands


def bands(*pairs: tuple[str, str]) -> list[Range]:
    return [Range(D(low), D(high)) for low, high in pairs]


def test_no_bands_is_a_problem():
    assert [p.code for p in band_problems_of([])] == [NO_BANDS]


def test_bands_that_meet_exactly_cover_everything():
    # RW1: the maximum of one band is the minimum of the next.
    assert band_problems_of(bands(("3.00", "5.00"), ("1.00", "3.00"))) == []


@pytest.mark.parametrize(
    ("pairs", "codes", "text"),
    [
        ([("1.00", "2.50"), ("3.00", "5.00")], [GAP], "2.50 to 3.00"),
        ([("1.50", "5.00")], [GAP], "1.00 to 1.50"),
        ([("1.00", "4.00")], [GAP], "4.00 to 5.00"),
        ([("1.00", "3.50"), ("3.00", "5.00")], [OVERLAP], "3.00 to 3.50"),
        ([("1.00", "2.00"), ("2.50", "3.00"), ("2.80", "5.00")], [GAP, OVERLAP], "2.80 to 3.00"),
    ],
)
def test_gaps_and_overlaps_are_reported(pairs, codes, text):
    problems = band_problems_of(bands(*pairs))
    assert [p.code for p in problems] == codes
    assert text in problems[-1].message


@pytest.mark.parametrize(("score", "index"), [("1.00", 0), ("2.99", 0), ("3.00", 1), ("4.99", 1), ("5.00", 1)])
def test_band_for_a_score(score, index):
    # RW1: the minimum is included, the maximum is not, and the top band includes 5.00.
    ranges = bands(("1.00", "3.00"), ("3.00", "5.00"))
    assert band_for(ranges, D(score)) is ranges[index]


def test_a_score_in_a_gap_has_no_band():
    assert band_for(bands(("1.00", "2.00"), ("3.00", "5.00")), D("2.50")) is None
