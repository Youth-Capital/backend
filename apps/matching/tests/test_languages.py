"""Recommending vacancies by the languages a learner said they speak."""

import pytest

from apps.ai.intake_service import complete, get_or_start
from apps.ai.services import get_ai_service
from apps.common.enums import EvidenceSource, ModerationStatus, RequirementLevel
from apps.matching import relevance
from apps.matching.models import MatchResult
from apps.matching.services import (
    candidate_pool_for_vacancy,
    recompute_matches_for_student,
    vacancy_pool_for_student,
)
from apps.profiles.services import record_skill_evidence

pytestmark = pytest.mark.django_db


@pytest.fixture
def world(taxonomy, employer, student):
    from apps.jobs.models import Vacancy, VacancySkill
    from apps.taxonomy.models import Skill, SkillCategory

    category = SkillCategory.objects.create(slug="languages", name_uz="Tillar")
    english = Skill.objects.create(slug="english", name_uz="Ingliz", category=category)

    def vacancy(title, requirement=None, skill=taxonomy["sql"]):
        row = Vacancy.objects.create(
            employer=employer.employer_profile,
            title=title,
            description="…",
            status=ModerationStatus.PUBLISHED,
        )
        VacancySkill.objects.create(vacancy=row, skill=skill)
        if requirement:
            VacancySkill.objects.create(
                vacancy=row, skill=english, requirement=requirement
            )
        return row

    record_skill_evidence(
        user=student, skill=taxonomy["sql"], source=EvidenceSource.SELF, score=70
    )
    student.student_profile.target_profession = taxonomy["profession"]
    student.student_profile.save()
    return {
        "english": english,
        "plain": vacancy("Plain"),
        "required": vacancy("Required", RequirementLevel.REQUIRED),
        "preferred": vacancy("Preferred", RequirementLevel.PREFERRED),
        "category": category,
        "vacancy": vacancy,
    }


def speaks(student, *codes):
    student.student_profile.languages = [{"code": c, "level": "B2"} for c in codes]
    student.student_profile.save()


def listed(api, student, **params):
    api.force_authenticate(user=student)
    response = api.get("/api/v1/jobs/vacancies/", params)
    assert response.status_code == 200
    return {row["title"] for row in response.json()["results"]}


def test_a_required_language_they_do_not_speak_rules_it_out(student, world):
    speaks(student, "uz")

    titles = {v.title for v in vacancy_pool_for_student(student)}

    assert titles == {"Plain", "Preferred"}
    assert student not in candidate_pool_for_vacancy(world["required"])


def test_never_asked_is_not_speaking_nothing(student, world):
    titles = {v.title for v in vacancy_pool_for_student(student)}

    assert titles == {"Plain", "Required", "Preferred"}


def test_a_language_proved_elsewhere_counts(student, world):
    speaks(student, "uz")
    record_skill_evidence(
        user=student, skill=world["english"], source=EvidenceSource.TEST, score=80
    )

    assert relevance.for_student(student, world["required"]).relevant


def test_a_spoken_language_lifts_a_relevant_vacancy(student, world, taxonomy):
    before = relevance.for_student(student, world["required"]).score
    speaks(student, "uz", "en")
    after = relevance.for_student(student, world["required"])

    assert after.score == before + relevance.LANGUAGE_BONUS
    assert "speaks_language" in {r["code"] for r in after.reasons}


def test_a_language_does_not_make_an_unwanted_job_relevant(student, world):
    from apps.taxonomy.models import Skill

    cooking = Skill.objects.create(
        slug="cooking", name_uz="Oshpazlik", category=world["category"]
    )
    speaks(student, "en")
    job = world["vacancy"]("Cook", RequirementLevel.REQUIRED, skill=cooking)

    assert not relevance.for_student(student, job).relevant


def test_changing_the_answer_takes_effect_without_a_recompute(student, world, api):
    """The match is already stored; the feeds must still drop it."""
    recompute_matches_for_student(student)
    assert MatchResult.objects.filter(vacancy=world["required"]).exists()
    speaks(student, "uz")

    assert listed(api, student, recommended="true") == {"Plain", "Preferred"}
    recommended = {r.title for r in get_ai_service().recommend_vacancies(student)}
    assert recommended == {"Plain", "Preferred"}
    # The catalogue is not a recommendation and hides nothing.
    assert "Required" in listed(api, student)


def test_finishing_the_interview_scores_the_vacancies_it_opened(student, world, taxonomy):
    session = get_or_start(student)
    session.answers = {
        "status": {"status": "graduate"},
        "primary_goal": {"primary_goal": "job"},
        "tasks": {"target_role": str(taxonomy["profession"].id)},
        "languages": {
            "languages": {"uz": "fluent", "ru": "none", "en": "fluent"}
        },
        "workplace": {},
    }
    session.save()

    complete(session, str(taxonomy["profession"].id))

    match = MatchResult.objects.get(student=student, vacancy=world["required"])
    assert "Ingliz" in str(match.matched_skills)
