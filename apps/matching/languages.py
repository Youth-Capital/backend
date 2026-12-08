"""Which vacancies a learner's languages rule out, and which they open."""

from __future__ import annotations

from apps.common.enums import RequirementLevel
from apps.common.spoken_languages import LANGUAGE_SKILL_SLUGS, declared_codes


def spoken_slugs(student) -> set[str] | None:
    """Language skills this learner has, or None if they were never asked.

    None and an empty set are different answers. Everybody who signed up
    before the question existed has an empty list, and reading that as "speaks
    nothing" would take away every vacancy that names a language.
    """
    from apps.profiles.models import UserSkill

    profile = getattr(student, "student_profile", None)
    codes = declared_codes(getattr(profile, "languages", None))
    if not codes:
        return None
    # A language proved by a test or added on the skills page counts too, even
    # if it was left out of the interview's list.
    return {LANGUAGE_SKILL_SLUGS[code] for code in codes} | set(
        UserSkill.objects.filter(
            user=student,
            proficiency__gt=0,
            skill__slug__in=LANGUAGE_SKILL_SLUGS.values(),
        ).values_list("skill__slug", flat=True)
    )


def vacancies_needing_other_languages(student):
    """Ids of vacancies that *require* a language this learner does not speak.

    Asked of the live tables rather than of stored matches, so changing the
    answer takes effect at once and not after the next recompute.
    """
    from apps.jobs.models import VacancySkill

    spoken = spoken_slugs(student)
    if spoken is None:
        return VacancySkill.objects.none().values("vacancy_id")
    return VacancySkill.objects.filter(
        requirement=RequirementLevel.REQUIRED,
        skill__slug__in=set(LANGUAGE_SKILL_SLUGS.values()) - spoken,
    ).values("vacancy_id")


def recommendable_matches(student):
    """The learner's matches, minus jobs in a language they do not speak."""
    from .models import MatchResult

    return MatchResult.objects.filter(student=student).exclude(
        vacancy_id__in=vacancies_needing_other_languages(student)
    )
