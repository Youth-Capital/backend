"""Readiness against a profession.

The number is read as "how far along am I", so it has to move when the person
moves. Counting only the bars already cleared left somebody two thirds of the
way to both required skills on zero — the same score as somebody who had never
declared anything. That is what "my skills are not counted" meant, and it is
why the only reason the product could give was "0 of 5 required skills met".

`required_met` stays strict on purpose: a claim half way to a bar has not
cleared it, and the two numbers answer two different questions.
"""

import pytest

from apps.common.enums import EvidenceSource
from apps.profiles.services import get_skill_gap

pytestmark = pytest.mark.django_db


def test_nothing_declared_is_zero(student, taxonomy):
    gap = get_skill_gap(student, taxonomy["profession"])

    assert gap["readiness"] == 0
    assert gap["required_met"] == 0


def test_a_skill_below_the_bar_still_moves_readiness(student, taxonomy, give_skill):
    # SQL is required at 60. Two thirds of the way, and the only one of two.
    give_skill(student, taxonomy["sql"], 40, EvidenceSource.SELF)

    gap = get_skill_gap(student, taxonomy["profession"])

    assert gap["readiness"] == 33
    assert gap["required_met"] == 0
    assert [entry["skill"] for entry in gap["partial_skills"]] == ["SQL"]


def test_being_far_above_the_bar_does_not_pay_for_a_missing_skill(
    student, taxonomy, give_skill
):
    give_skill(student, taxonomy["sql"], 100, EvidenceSource.TEST)

    gap = get_skill_gap(student, taxonomy["profession"])

    assert gap["readiness"] == 50
    assert gap["required_met"] == 1


def test_both_required_skills_met_is_full_readiness(student, taxonomy, give_skill):
    give_skill(student, taxonomy["sql"], 80, EvidenceSource.TEST)
    give_skill(student, taxonomy["power_bi"], 55, EvidenceSource.TEST)

    gap = get_skill_gap(student, taxonomy["profession"])

    assert gap["readiness"] == 100
    assert gap["required_met"] == 2


def test_a_preferred_skill_does_not_count_toward_readiness(
    student, taxonomy, give_skill
):
    """Readiness answers "can I do this job", which is what it requires."""
    give_skill(student, taxonomy["python"], 90, EvidenceSource.TEST)

    gap = get_skill_gap(student, taxonomy["profession"])

    assert gap["readiness"] == 0
    assert [entry["skill"] for entry in gap["matching_skills"]] == ["Python"]
