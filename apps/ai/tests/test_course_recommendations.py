"""Which courses a learner is recommended, and that the catalogue hides none."""

import pytest

from apps.ai.models import AIRecommendation
from apps.ai.services import RuleBasedAIService
from apps.common.enums import EvidenceSource, ModerationStatus
from apps.learning.models import Course, CourseSkill, Enrollment
from apps.taxonomy.models import Skill, SkillCategory

pytestmark = pytest.mark.django_db

URL = "/api/v1/learning/courses/"


@pytest.fixture
def courses(taxonomy):
    health = SkillCategory.objects.create(slug="health", name_uz="Tibbiyot")
    first_aid = Skill.objects.create(slug="first-aid", name_uz="Birinchi yordam", category=health)

    def make(slug, skill, **extra):
        course = Course.objects.create(
            slug=slug, title=slug, category=skill.category,
            status=ModerationStatus.PUBLISHED, **extra,
        )
        CourseSkill.objects.create(course=course, skill=skill)
        return course

    return {
        "sql": make("sql", taxonomy["sql"]),
        "python": make("python", taxonomy["python"]),
        "medicine": make("medicine", first_aid),
        "health": health,
    }


def recommend(user):
    # Fresh from the database: the fixture's profile is cached on the user.
    user = type(user).objects.get(pk=user.pk)
    return {r.title: r for r in RuleBasedAIService().recommend_courses(user, limit=24)}


def test_the_catalogue_shows_courses_outside_the_learners_direction(auth, student, courses):
    titles = {c["title"] for c in auth(student).get(URL).json()["results"]}
    assert titles == {"sql", "python", "medicine"}


def test_recommendations_stay_in_the_learners_direction(student, courses):
    picks = recommend(student)
    assert set(picks) == {"sql", "python"}
    assert picks["sql"].reason_code == "closes_skill_gap"
    # SQL is required by the profession, Python only preferred.
    assert picks["sql"].score > picks["python"].score


def test_an_interest_is_enough_without_a_profession(other_student, courses):
    assert recommend(other_student) == {}
    other_student.student_profile.interests.add(courses["health"])

    picks = recommend(other_student)
    assert set(picks) == {"medicine"}
    assert picks["medicine"].reason_code == "matches_interest"


def test_existing_skills_are_the_last_resort(other_student, courses, taxonomy, give_skill):
    give_skill(other_student, taxonomy["power_bi"], 60, EvidenceSource.TEST)

    picks = recommend(other_student)
    assert set(picks) == {"sql"}
    assert picks["sql"].reason_code == "builds_on_skills"


def test_started_and_dismissed_courses_are_not_offered_again(student, courses):
    Enrollment.objects.create(user=student, course=courses["sql"])
    AIRecommendation.objects.create(
        user=student, type="COURSE", ref_id=courses["python"].id, status="DISMISSED"
    )
    assert recommend(student) == {}


def test_the_endpoint_follows_a_change_of_mind(auth, student, courses):
    client = auth(student)
    body = client.get(f"{URL}recommended/").json()
    assert [row["course"]["title"] for row in body] == ["sql", "python"]
    assert body[0]["reason_data"]["skills"] == ["SQL"]

    profile = student.student_profile
    profile.target_profession = None
    profile.save()
    profile.interests.set([courses["health"]])
    body = client.get(f"{URL}recommended/").json()
    assert [row["course"]["title"] for row in body] == ["medicine"]


def test_the_endpoint_is_for_learners(auth, employer):
    assert auth(employer).get(f"{URL}recommended/").status_code == 403
