"""The plan for a profession the learner wrote in."""

import pytest

from apps.common.enums import ModerationStatus, Role
from apps.common.exceptions import DomainError
from apps.idp.custom_plan import as_argument
from apps.idp.services import create_plan_from_gap
from apps.jobs.models import Vacancy
from apps.learning.models import Course, Enrollment, EnrollmentStatus
from apps.profiles.models import EmployerProfile, StudentProfile, UserSkill
from apps.taxonomy.models import Skill, SkillCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def learner(django_user_model):
    user = django_user_model.objects.create_user(
        email="own@example.com", password="Str0ng!passw0rd", role=Role.STUDENT
    )
    StudentProfile.objects.create(
        user=user, youth_id="YK-OWN-1", custom_profession="Врач-терапевт"
    )
    return user


@pytest.fixture
def skills():
    category = SkillCategory.objects.create(name_uz="Umumiy", slug="general-x")
    return {
        slug: Skill.objects.create(name_uz=slug, slug=slug, category=category)
        for slug in ("first-aid", "communication", "english")
    }


@pytest.fixture
def vacancy(django_user_model, skills):
    owner = django_user_model.objects.create_user(
        email="clinic@example.com", password="Str0ng!passw0rd", role=Role.EMPLOYER
    )
    employer = EmployerProfile.objects.create(owner=owner, legal_name="Clinic", slug="clinic")
    vacancy = Vacancy.objects.create(
        employer=employer, title="Врач терапевт",
        status=ModerationStatus.PUBLISHED,
    )
    vacancy.skill_links.create(skill=skills["first-aid"], min_knowledge_score=60)
    return vacancy


def titles(plan):
    return [task.title for task in plan.tasks.order_by("order")]


@pytest.mark.parametrize("days", [14, 15, 30, 90])
def test_a_plan_is_built_with_nothing_in_the_catalogue(learner, days):
    plan = create_plan_from_gap(user=learner, period_days=days)

    assert plan.title == f"plan.generated.title::days={days}::profession=Врач-терапевт"
    assert "plan.task.study_profession::profession=Врач-терапевт" in titles(plan)
    for milestone in plan.milestones.all():
        assert milestone.tasks.exists()
        assert all(task.due_date <= milestone.due_date for task in milestone.tasks.all())
    assert all(task.due_date > plan.start_date for task in plan.tasks.all())


def test_skills_come_from_vacancies_before_common_ones(learner, skills, vacancy):
    tasks = titles(create_plan_from_gap(user=learner, period_days=30))
    assert tasks.index("plan.task.learn_skill::first-aid") < tasks.index(
        "plan.task.learn_skill::communication"
    )


def test_the_last_step_points_at_a_matching_vacancy(learner, vacancy):
    plan = create_plan_from_gap(user=learner)
    task = plan.tasks.get(type="APPLICATION")
    assert (task.ref_type, task.ref_id) == ("Vacancy", vacancy.id)


def test_known_skills_and_finished_courses_are_left_out(learner, skills):
    UserSkill.objects.create(user=learner, skill=skills["communication"], proficiency=70)
    done, fresh = (
        Course.objects.create(slug=slug, title=title, status=ModerationStatus.PUBLISHED)
        for slug, title in (("a", "Терапевт и врач: начало"), ("b", "Врач терапевт: практика"))
    )
    Enrollment.objects.create(user=learner, course=done, status=EnrollmentStatus.COMPLETED)

    tasks = titles(create_plan_from_gap(user=learner))
    assert fresh.title in tasks
    assert done.title not in tasks
    assert "plan.task.learn_skill::communication" not in tasks
    assert "plan.task.learn_skill::english" in tasks


def test_a_common_skill_does_not_bring_a_course_from_another_field(learner, skills):
    other = SkillCategory.objects.create(name_uz="Dasturlash", slug="code-x")
    for slug, category in (("python", other), ("talking", skills["english"].category)):
        course = Course.objects.create(
            slug=slug, title=slug, category=category, status=ModerationStatus.PUBLISHED
        )
        course.skill_links.create(
            skill=skills["communication" if slug == "python" else "english"]
        )

    tasks = titles(create_plan_from_gap(user=learner))
    assert "python" not in tasks
    assert "talking" in tasks


def test_no_profession_at_all_is_still_refused(learner):
    StudentProfile.objects.filter(user=learner).update(custom_profession="")
    learner = type(learner).objects.get(pk=learner.pk)
    with pytest.raises(DomainError) as error:
        create_plan_from_gap(user=learner)
    assert error.value.code == "no_target_profession"


def test_a_name_cannot_break_the_stored_key():
    assert as_argument("a::b:::c:") == "a:b:c"
