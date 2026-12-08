"""Filter before ranking: jobs a learner's answers rule out altogether.

Language level, place and kind of work are conditions, not preferences. A job
that fails one of them is not a weak match, it is not a match, however well the
rest of it scores. Something never asked rules nothing out.

This decides what is *recommended*. The full catalogue still lists every job.
"""

from __future__ import annotations

from collections import Counter

from django.db.models import Count, Q
from django.utils import timezone

from apps.common.enums import ModerationStatus, RequirementLevel
from apps.common.spoken_languages import (
    LANGUAGE_LEVEL_SCORES,
    LANGUAGE_SKILL_SLUGS,
    meets_languages,
)

from .languages import spoken_levels

TASHKENT = "TAS"

#: The intake's kinds of work, as the vacancy column's. Freelance and contract
#: are nobody's answer, so each goes with the one it is closest to.
EMPLOYMENT_TYPES = {
    "part_time": ("PART_TIME", "FREELANCE"),
    "full_time": ("FULL_TIME", "CONTRACT"),
    "internship": ("INTERNSHIP",),
}


def _language_shortfall(student) -> Q:
    """VacancySkill rows asking for a language this learner falls short on."""
    levels = spoken_levels(student)
    if levels is None:
        return Q(pk__in=[])
    short = Q(skill__slug__in=set(LANGUAGE_SKILL_SLUGS.values()) - set(levels))
    for slug, score in levels.items():
        short |= Q(skill__slug=slug, min_knowledge_score__gt=score)
    return Q(requirement=RequirementLevel.REQUIRED) & short


def _within_reach(profile) -> Q | None:
    """Vacancies in a place and of a kind they can take. None if never asked."""
    intake = getattr(profile, "intake", None) or {}
    work_types = intake.get("work_types")
    if not work_types:
        return None

    kind = Q(
        employment_type__in=[
            value for code in work_types for value in EMPLOYMENT_TYPES.get(code, ())
        ]
    )
    if "remote" in work_types:
        kind |= Q(work_mode="REMOTE")

    place = Q(work_mode="REMOTE") | Q(region__isnull=True)
    if profile.region_id is None:
        return kind
    place |= Q(region_id=profile.region_id)
    if intake.get("can_commute_tashkent") == "yes":
        place |= Q(region__code=TASHKENT)
    return kind & place


def ruled_out_vacancies(student):
    """Ids of vacancies not to recommend to this learner.

    Asked of the live tables rather than of stored matches, so changing an
    answer takes effect at once and not after the next recompute.
    """
    from apps.jobs.models import Vacancy, VacancySkill

    out = Q(
        id__in=VacancySkill.objects.filter(_language_shortfall(student)).values(
            "vacancy_id"
        )
    )
    reach = _within_reach(getattr(student, "student_profile", None))
    if reach is not None:
        out |= ~Q(id__in=Vacancy.objects.filter(reach).values("id"))
    return Vacancy.objects.filter(out).values("id")


def recommendable_matches(student):
    """The learner's matches, minus the jobs their answers rule out."""
    from .models import MatchResult

    return MatchResult.objects.filter(student=student).exclude(
        vacancy_id__in=ruled_out_vacancies(student)
    )


# ---------------------------------------------------------------------------
# Listings from other boards
# ---------------------------------------------------------------------------
def external_in_reach(vacancy, profile) -> bool:
    """The same place and kind-of-work conditions for an outside listing.

    A board's listing names a city in words, and every one collected so far
    that names a place names Tashkent. One that does not say is let through.
    """
    intake = getattr(profile, "intake", None) or {}
    wanted = set(intake.get("work_types") or [])
    if not wanted:
        return True
    if vacancy.work_types and not wanted & set(vacancy.work_types):
        return False
    if "remote" in vacancy.work_types or not vacancy.city or not profile.region_id:
        return True
    return (
        profile.region.code == TASHKENT
        or intake.get("can_commute_tashkent") == "yes"
    )


def external_fits(vacancy, profile) -> bool:
    return (
        not vacancy.restricts_person
        and meets_languages(vacancy.languages, getattr(profile, "languages", None))
        is not False
        and external_in_reach(vacancy, profile)
    )


# ---------------------------------------------------------------------------
# What is open, for a profession
# ---------------------------------------------------------------------------
def _open_vacancies():
    from apps.jobs.models import Vacancy

    return Vacancy.objects.filter(
        Q(deadline__isnull=True) | Q(deadline__gte=timezone.localdate()),
        status=ModerationStatus.PUBLISHED,
        profession__isnull=False,
    )


def _external_vacancies():
    from apps.jobs.models import ExternalVacancy

    return ExternalVacancy.objects.filter(is_active=True, profession__isnull=False)


def openings_by_profession(student) -> dict:
    """Profession id → jobs open now that this learner could take."""
    profile = getattr(student, "student_profile", None)
    counts = Counter(
        dict(
            _open_vacancies()
            .exclude(id__in=ruled_out_vacancies(student))
            .order_by()
            .values_list("profession_id")
            .annotate(total=Count("id"))
        )
    )
    counts.update(
        row.profession_id for row in _external_vacancies() if external_fits(row, profile)
    )
    return dict(counts)


def suitable_openings(student, *, limit: int = 4) -> list[dict]:
    """Open jobs in the learner's profession that pass every condition."""
    profile = getattr(student, "student_profile", None)
    if profile is None or not profile.target_profession_id:
        return []

    own = (
        _open_vacancies()
        .filter(profession_id=profile.target_profession_id)
        .exclude(id__in=ruled_out_vacancies(student))
        .exclude(applications__student=student)
        .select_related("employer", "region")[:limit]
    )
    rows = [
        {
            "id": str(vacancy.id),
            "title": vacancy.title,
            "company": vacancy.employer.display_name,
            "place": vacancy.city or (vacancy.region.name if vacancy.region else ""),
            "external_url": "",
        }
        for vacancy in own
    ]
    for vacancy in _external_vacancies().filter(
        profession_id=profile.target_profession_id
    ):
        if len(rows) >= limit:
            break
        if external_fits(vacancy, profile):
            rows.append(
                {
                    "id": str(vacancy.id),
                    "title": vacancy.title,
                    "company": vacancy.company,
                    "place": vacancy.city,
                    "external_url": vacancy.external_url,
                }
            )
    return rows


def language_gap(student, profession) -> str | None:
    """The language that stands between them and most jobs in a profession.

    Only jobs that fit in every other way: a course is worth a place in the
    plan if finishing it opens something.
    """
    levels = spoken_levels(student)
    if levels is None or profession is None:
        return None
    codes = {slug: code for code, slug in LANGUAGE_SKILL_SLUGS.items()}
    profile = student.student_profile
    missing: Counter = Counter()

    own = _open_vacancies().filter(profession=profession)
    reach = _within_reach(profile)
    if reach is not None:
        own = own.filter(reach)
    from apps.jobs.models import VacancySkill

    for slug in VacancySkill.objects.filter(
        _language_shortfall(student), vacancy__in=own
    ).values_list("skill__slug", flat=True):
        missing[codes[slug]] += 1

    for vacancy in _external_vacancies().filter(profession=profession):
        if vacancy.restricts_person or not external_in_reach(vacancy, profile):
            continue
        for entry in vacancy.languages:
            needed = LANGUAGE_LEVEL_SCORES.get(entry.get("level"), 0)
            if levels.get(LANGUAGE_SKILL_SLUGS[entry["code"]], -1) < needed:
                missing[entry["code"]] += 1

    return missing.most_common(1)[0][0] if missing else None
