"""A plan is as long as the learner's week allows.

Every plan was nine skill tasks plus a closing project — about thirty-two
hours of work — whoever it was for and however long it ran. The interview had
already asked how much time the person has, under a subtitle promising the
plan would be built around the answer, and then dropped it.
"""

import pytest

from apps.common.enums import Role
from apps.idp.models import TaskType
from apps.idp.services import create_plan_from_gap
from apps.profiles.models import StudentProfile
from apps.taxonomy.models import Profession, Skill, SkillCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def learner(django_user_model):
    user = django_user_model.objects.create_user(
        email="plan-size@example.com", password="Str0ng!passw0rd", role=Role.STUDENT
    )
    StudentProfile.objects.create(
        user=user, youth_id="YK-SIZE-1", profile_completion=90
    )
    return user


@pytest.fixture
def profession():
    """Ten missing skills, so the budget is what limits the plan."""
    category = SkillCategory.objects.create(name_uz="Texnologiya", slug="tech")
    profession = Profession.objects.create(name_uz="Dasturçi", slug="dev")
    for index in range(10):
        skill = Skill.objects.create(
            name_uz=f"Skill {index}", slug=f"skill-{index}", category=category
        )
        profession.skill_links.create(
            skill=skill, min_proficiency=60, requirement="REQUIRED"
        )
    return profession


def _skill_tasks(plan) -> int:
    return plan.tasks.filter(type__in=[TaskType.COURSE, TaskType.CUSTOM]).count()


def _set_hours(learner, band: str) -> None:
    """Answer the time question, through the object the generator will read.

    It takes `user.student_profile`, so a separately fetched copy would leave
    that cached instance — and the plan — looking at the old answer.
    """
    learner.student_profile.weekly_hours = band
    learner.student_profile.save(update_fields=["weekly_hours"])


def test_without_an_answer_the_plan_keeps_its_old_length(learner, profession):
    """Nobody's plan shrinks because they were never asked."""
    plan = create_plan_from_gap(user=learner, profession=profession, period_days=30)

    assert _skill_tasks(plan) == 9


def test_two_hours_a_week_gets_the_shortest_plan(learner, profession):
    _set_hours(learner, "LT_3")

    plan = create_plan_from_gap(user=learner, profession=profession, period_days=30)

    # The floor: below three it is a list, not a plan.
    assert _skill_tasks(plan) == 3


def test_a_middling_week_gets_a_middling_plan(learner, profession):
    _set_hours(learner, "3_7")

    plan = create_plan_from_gap(user=learner, profession=profession, period_days=30)

    assert _skill_tasks(plan) == 5


def test_a_longer_plan_makes_room_for_the_same_short_week(learner, profession):
    """Two hours a week for ninety days is more time than for thirty."""
    _set_hours(learner, "LT_3")

    short = create_plan_from_gap(user=learner, profession=profession, period_days=30)
    long = create_plan_from_gap(user=learner, profession=profession, period_days=90)

    assert _skill_tasks(long) > _skill_tasks(short)


def test_plenty_of_time_is_still_capped_by_the_gap(learner, profession):
    _set_hours(learner, "GT_15")

    plan = create_plan_from_gap(user=learner, profession=profession, period_days=90)

    # Ten skills are missing; nine is the most a plan carries either way.
    assert _skill_tasks(plan) == 9
