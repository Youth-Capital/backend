"""Why a profession is suggested.

The product had one thing to say — "0 of 5 required skills met" — which is a
score rather than a reason, and reads as a verdict on the person reading it.
These tests pin the order it now tries: what they already have, then what
they said interested them, and the tally only when neither is true.
"""

import pytest

from apps.ai.services import _profession_recommendation
from apps.common.enums import EvidenceSource
from apps.matching.services import compute_profession_match

pytestmark = pytest.mark.django_db


def test_a_skill_they_have_is_the_reason(student, taxonomy, give_skill):
    give_skill(student, taxonomy["sql"], 80, EvidenceSource.TEST)

    recommendation = _profession_recommendation(
        compute_profession_match(student, taxonomy["profession"]), set()
    )

    assert recommendation.reason_code == "profession_skills_met"
    assert recommendation.reason_data["skills"] == ["SQL"]


def test_a_skill_they_have_partly_is_the_reason_when_none_are_met(
    student, taxonomy, give_skill
):
    give_skill(student, taxonomy["sql"], 40, EvidenceSource.SELF)

    recommendation = _profession_recommendation(
        compute_profession_match(student, taxonomy["profession"]), set()
    )

    assert recommendation.reason_code == "profession_skills_partial"
    assert recommendation.reason_data["skills"] == ["SQL"]


def test_a_partly_held_skill_is_not_reported_as_missing(student, taxonomy, give_skill):
    """It was. Partial and absent skills are stored in one list on the match,
    so a skill somebody had declared came back to them as one they lacked."""
    give_skill(student, taxonomy["sql"], 40, EvidenceSource.SELF)

    recommendation = _profession_recommendation(
        compute_profession_match(student, taxonomy["profession"]), set()
    )

    assert "SQL" not in recommendation.reason_data["missing"]
    assert "Power BI" in recommendation.reason_data["missing"]


def test_a_declared_interest_is_the_reason_when_there_are_no_skills(student, taxonomy):
    profession = taxonomy["profession"]
    profession.category = taxonomy["sql"].category
    profession.save(update_fields=["category"])

    recommendation = _profession_recommendation(
        compute_profession_match(student, profession),
        {taxonomy["sql"].category_id},
    )

    assert recommendation.reason_code == "profession_interest"
    assert recommendation.reason_data["category"] == taxonomy["sql"].category.name


def test_the_tally_is_what_is_left_when_nothing_else_is_true(student, taxonomy):
    recommendation = _profession_recommendation(
        compute_profession_match(student, taxonomy["profession"]), set()
    )

    assert recommendation.reason_code == "profession_readiness"
    assert recommendation.reason_data["required_total"] == 2
    assert recommendation.reason_data["required_met"] == 0
