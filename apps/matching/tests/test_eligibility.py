"""Language level, place and kind of work rule a job out before any ranking."""

import datetime

import pytest

from apps.common.enums import ModerationStatus, RequirementLevel
from apps.idp.services import create_plan_from_gap
from apps.jobs.models import ExternalVacancy, Vacancy, VacancySkill
from apps.learning.models import Course, CourseSkill
from apps.matching.eligibility import (
    external_fits,
    language_gap,
    openings_by_profession,
    ruled_out_vacancies,
    suitable_openings,
)
from apps.taxonomy.models import Region, Skill, SkillCategory

pytestmark = pytest.mark.django_db


@pytest.fixture
def regions(taxonomy):
    return {
        code: Region.objects.get_or_create(code=code, defaults={"name_uz": code})[0]
        for code in ("TAS", "SAM", "BUX")
    }


@pytest.fixture
def english():
    category = SkillCategory.objects.create(slug="languages", name_uz="Tillar")
    return Skill.objects.create(slug="english", name_uz="Ingliz", category=category)


@pytest.fixture
def profile(student, taxonomy):
    profile = student.student_profile
    profile.target_profession = taxonomy["profession"]
    profile.save()
    return profile


def says(profile, region=None, commute=None, types=("part_time",), languages=None):
    profile.region = region
    profile.intake = {"primary_goal": "job", "work_types": list(types)}
    if commute:
        profile.intake["can_commute_tashkent"] = commute
    if languages is not None:
        profile.languages = [
            {"code": code, "level": level} for code, level in languages.items()
        ]
    profile.save()


@pytest.fixture
def job(employer, taxonomy):
    def make(title, **fields):
        return Vacancy.objects.create(
            employer=employer.employer_profile,
            title=title,
            description="…",
            status=ModerationStatus.PUBLISHED,
            profession=taxonomy["profession"],
            **{"employment_type": "PART_TIME", "work_mode": "ONSITE", **fields},
        )

    return make


@pytest.fixture
def listing(taxonomy):
    def make(title, **fields):
        return ExternalVacancy.objects.create(
            title=title,
            external_url=f"https://t.me/jobs/{ExternalVacancy.objects.count()}",
            collected_on=datetime.date(2026, 12, 1),
            profession=taxonomy["profession"],
            **fields,
        )

    return make


def left(student):
    out = ruled_out_vacancies(student)
    return set(Vacancy.objects.exclude(id__in=out).values_list("title", flat=True))


def test_place(student, profile, regions, job):
    job("Samarqand", region=regions["SAM"])
    job("Toshkent", region=regions["TAS"])
    job("Buxoro", region=regions["BUX"])
    job("Nowhere")

    says(profile, regions["SAM"], "no")
    assert left(student) == {"Samarqand", "Nowhere"}
    says(profile, regions["SAM"], "yes")
    assert left(student) == {"Samarqand", "Toshkent", "Nowhere"}


def test_kind_of_work(student, profile, regions, job):
    job("Part")
    job("Full", employment_type="FULL_TIME")
    job("Remote full", employment_type="FULL_TIME", work_mode="REMOTE")

    says(profile, regions["TAS"])
    assert left(student) == {"Part"}
    says(profile, regions["TAS"], types=["remote"])
    assert left(student) == {"Remote full"}


def test_never_asked_rules_nothing_out(student, profile, regions, job):
    job("Full", employment_type="FULL_TIME", region=regions["BUX"])
    assert left(student) == {"Full"}


@pytest.mark.parametrize(
    ("level", "open_to_them"),
    [("basic", False), ("conversational", True), ("fluent", True)],
)
def test_the_level_of_a_language_counts(student, profile, english, job, level, open_to_them):
    VacancySkill.objects.create(
        vacancy=job("Guide"),
        skill=english,
        requirement=RequirementLevel.REQUIRED,
        min_knowledge_score=50,
    )
    says(profile, languages={"en": level})
    assert (left(student) == {"Guide"}) is open_to_them


def test_listings_from_other_boards(student, profile, regions, listing):
    part = listing("Part", city="Toshkent", work_types=["part_time"])
    full = listing("Full", city="Toshkent", work_types=["full_time"])
    unknown = listing("Unknown", work_types=[])
    english = listing(
        "English", work_types=["part_time"], languages=[{"code": "en", "level": "B2"}]
    )

    says(profile, regions["SAM"], "no", languages={"uz": "fluent"})
    assert [external_fits(v, profile) for v in (part, full, unknown, english)] == [
        False,
        False,
        True,
        False,
    ]
    says(profile, regions["TAS"], languages={"uz": "fluent", "en": "fluent"})
    assert [external_fits(v, profile) for v in (part, full, unknown, english)] == [
        True,
        False,
        True,
        True,
    ]


def test_openings_count_both_sources(student, profile, taxonomy, regions, job, listing):
    job("Ours")
    job("Closed", deadline=datetime.date(2020, 1, 1))
    listing("Theirs", work_types=["part_time"])
    listing("Too long a day", work_types=["full_time"])
    says(profile, regions["TAS"])

    assert openings_by_profession(student) == {taxonomy["profession"].id: 2}
    assert [row["title"] for row in suitable_openings(student)] == ["Ours", "Theirs"]


def test_a_language_gap_becomes_a_step_in_the_plan(
    student, profile, taxonomy, regions, english, listing
):
    listing("Guide", work_types=["part_time"], languages=[{"code": "en", "level": "B1"}])
    for title, is_free in (("Paid", None), ("Free", True)):
        course = Course.objects.create(
            title=title,
            slug=title.lower(),
            status=ModerationStatus.PUBLISHED,
            category=english.category,
            is_free=is_free,
        )
        CourseSkill.objects.create(course=course, skill=english)

    says(profile, regions["TAS"], languages={"uz": "fluent", "en": "basic"})
    assert language_gap(student, taxonomy["profession"]) == "en"
    plan = create_plan_from_gap(user=student, profession=taxonomy["profession"])
    step = plan.tasks.get(description__startswith="plan.desc.language_for_jobs")
    assert step.title == "Free"

    says(profile, regions["TAS"], languages={"uz": "fluent", "en": "fluent"})
    assert language_gap(student, taxonomy["profession"]) is None
