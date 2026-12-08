"""The three options the intake ends on, and the courses that follow a goal.

Only from what was picked: a suggestion outside the chosen tasks or goal is
what made the old dashboard offer UX design to somebody who wanted sales.
"""

from __future__ import annotations

from django.db.models import Q
from django.utils.translation import get_language

from apps.common.enums import ModerationStatus
from apps.common.spoken_languages import LANGUAGE_SKILL_SLUGS
from apps.taxonomy.models import DemandLevel, Profession

from .intake import GOAL_JOB, GOAL_LANGUAGE, GOAL_SKILL

OPTIONS = 3

#: What each task card means in professions, closest first. The second and
#: third are jobs where the same task is a real part of the day, so that one
#: picked card still gives three options.
TASK_PROFESSIONS: dict[str, tuple[str, ...]] = {
    "support": ("customer-support-specialist", "office-administrator", "sales-manager"),
    "sales": ("sales-manager", "customer-support-specialist", "entrepreneur"),
    "smm": ("smm-specialist", "digital-marketer", "ux-ui-designer"),
    "numbers": ("accountant", "data-analyst", "office-administrator"),
    "admin": ("office-administrator", "customer-support-specialist", "accountant"),
    "it": ("frontend-developer", "software-developer", "cybersecurity-specialist"),
    "design": ("ux-ui-designer", "smm-specialist", "frontend-developer"),
    "teaching": ("teacher", "translator", "customer-support-specialist"),
    "translation": ("translator", "teacher", "customer-support-specialist"),
}

TASK_CATEGORIES: dict[str, tuple[str, ...]] = {
    "support": ("business",),
    "sales": ("business",),
    "smm": ("marketing",),
    "numbers": ("finance", "data"),
    "admin": ("business",),
    "it": ("programming", "technology"),
    "design": ("design",),
    "teaching": (),
    "translation": ("languages",),
}

#: Skill area → the course categories it covers, or the skills where a
#: category is too wide: "business" holds supply chains as well as selling.
AREA_CATEGORIES: dict[str, tuple[str, ...]] = {
    "programming": ("programming",),
    "design": ("design",),
    "marketing_smm": ("marketing",),
    "finance_accounting": ("finance",),
}
AREA_SKILLS: dict[str, tuple[str, ...]] = {
    "office_tools": ("excel", "power-bi"),
    "sales_communication": ("sales", "communication"),
}
AREA_INTERESTS: dict[str, tuple[str, ...]] = {
    **AREA_CATEGORIES,
    "office_tools": ("data",),
    "sales_communication": ("business",),
}


def interest_slugs(intake: dict) -> list[str]:
    """The answers as the skill categories the recommender reads."""
    goal = intake.get("primary_goal")
    if goal == GOAL_LANGUAGE:
        return ["languages"]
    if goal == GOAL_SKILL:
        return list(AREA_INTERESTS.get(intake.get("skill_area"), ()))
    return list(
        dict.fromkeys(
            slug
            for task in intake.get("task_preferences") or []
            for slug in TASK_CATEGORIES[task]
        )
    )


def build_options(user) -> list[dict]:
    """Up to three ways to start, each with the reasons it is here."""
    profile = user.student_profile
    if (profile.intake or {}).get("primary_goal") in {GOAL_LANGUAGE, GOAL_SKILL}:
        return [
            _course_option(course, profile.intake)
            for course in goal_courses(profile)[:OPTIONS]
        ]
    return _profession_options(user, profile)


# ---------------------------------------------------------------------------
# Professions
# ---------------------------------------------------------------------------
def task_weights(tasks) -> dict[str, int]:
    """Profession slug → how strongly the picked tasks point at it."""
    weights: dict[str, int] = {}
    for task in tasks or []:
        for position, slug in enumerate(TASK_PROFESSIONS[task]):
            weights[slug] = weights.get(slug, 0) + 3 - position
    return weights


def recommended_profession_slugs(profile) -> set[str] | None:
    """Professions the goal allows suggesting. None means it does not say."""
    intake = profile.intake or {}
    if intake.get("primary_goal") in {GOAL_LANGUAGE, GOAL_SKILL}:
        return set()
    return set(task_weights(intake.get("task_preferences"))) or None


def _profession_options(user, profile) -> list[dict]:
    from apps.matching.eligibility import openings_by_profession

    intake = profile.intake or {}
    wants_job = intake.get("primary_goal") == GOAL_JOB
    tasks = intake.get("task_preferences") or []
    professions = list(Profession.objects.filter(is_active=True))
    openings = openings_by_profession(user)

    role = next((p for p in professions if str(p.id) == intake.get("target_role")), None)
    if role:
        # They named a profession instead of tasks, so the tasks it is made of
        # say what is close to it.
        weights = task_weights(
            task for task, slugs in TASK_PROFESSIONS.items() if slugs[0] == role.slug
        )
    else:
        weights = task_weights(tasks)

    def rank(profession):
        count = openings.get(profession.id, 0)
        return (
            profession != role,
            # An opening settles near-ties for somebody after a job. It does
            # not put work they did not ask for above work they did.
            -(weights.get(profession.slug, 0) + (0.5 if wants_job and count else 0)),
            -count,
            profession.demand_level != DemandLevel.HIGH,
            profession.name,
        )

    if weights:
        # An edited catalogue may have none of them; then all are offered.
        professions = [
            p for p in professions if p == role or p.slug in weights
        ] or professions

    options = []
    for profession in sorted(professions, key=rank)[:OPTIONS]:
        reasons: list[dict] = []
        matched = [t for t in tasks if profession.slug in TASK_PROFESSIONS[t]]
        if profession == role:
            reasons.append({"code": "your_choice"})
        elif role and profession.slug in weights:
            reasons.append({"code": "close_to", "name": role.name})
        elif matched:
            reasons.append({"code": "tasks", "tasks": matched})
        if openings.get(profession.id):
            reasons.append({"code": "openings", "count": openings[profession.id]})
        if not reasons:
            in_demand = profession.demand_level == DemandLevel.HIGH
            reasons.append({"code": "in_demand" if in_demand else "explore"})
        options.append(
            {
                "kind": "profession",
                "id": str(profession.id),
                "title": profession.name,
                "reasons": reasons,
            }
        )
    return options


# ---------------------------------------------------------------------------
# Courses
# ---------------------------------------------------------------------------
def goal_courses(profile) -> list:
    """Published courses for a language or skill goal, best first."""
    from apps.learning.models import Course

    intake = profile.intake or {}
    courses = Course.objects.filter(
        status=ModerationStatus.PUBLISHED
    ).prefetch_related("skill_links")
    if intake.get("primary_goal") == GOAL_LANGUAGE:
        language = intake.get("target_language")
        return language_courses(
            courses,
            language,
            level=intake.get("target_language_level"),
            purpose=intake.get("language_purpose"),
        )
    if intake.get("primary_goal") == GOAL_SKILL:
        return _ranked(
            _skill_courses(courses, intake),
            beginner=intake.get("skill_start_level") != "deeper",
        )
    return []


def language_courses(courses, language, *, level=None, purpose=None) -> list:
    """Courses in one language. `language` is a code, "other" or nothing."""
    found = courses.filter(category__slug="languages")
    if language in LANGUAGE_SKILL_SLUGS:
        found = found.filter(
            skill_links__skill__slug=LANGUAGE_SKILL_SLUGS[language]
        ).distinct()
    elif language:
        # A language the list does not name: the courses that teach many.
        slugs = set(LANGUAGE_SKILL_SLUGS.values())
        found = [
            course
            for course in found.prefetch_related("skill_links__skill")
            if len({link.skill.slug for link in course.skill_links.all()} & slugs) > 2
        ]
    return _ranked(
        found, beginner=level not in {"conversational", "fluent"}, purpose=purpose
    )


def _ranked(courses, *, beginner: bool, purpose: str | None = None) -> list:
    interface = (get_language() or "")[:2]

    def rank(course):
        return (
            bool(purpose) and purpose not in course.purposes,
            (course.level == "BEGINNER") != beginner,
            course.language != interface,
            course.is_free is not True,
            # One that teaches this before one that also teaches this.
            len(course.skill_links.all()),
            -course.rating_avg,
            course.title,
        )

    # Translations of one course are one option, in the reader's language.
    unique: dict = {}
    for course in sorted(courses, key=rank):
        unique.setdefault(course.translation_group or course.id, course)
    return list(unique.values())


def _skill_courses(courses, intake) -> list:
    area = intake.get("skill_area")
    if area in AREA_SKILLS:
        return list(
            courses.filter(skill_links__skill__slug__in=AREA_SKILLS[area])
            # A programming course that also trains communication is not one.
            .exclude(category__slug="programming")
            .distinct()
        )
    if area in AREA_CATEGORIES:
        return list(courses.filter(category__slug__in=AREA_CATEGORIES[area]))

    others = courses.exclude(category__slug="languages")
    words = [w for w in (intake.get("skill_area_other") or "").split() if len(w) > 2]
    query = Q()
    for word in words:
        query |= (
            Q(title__icontains=word)
            | Q(summary__icontains=word)
            | Q(skill_links__skill__name_uz__icontains=word)
            | Q(skill_links__skill__name_ru__icontains=word)
            | Q(skill_links__skill__name_en__icontains=word)
        )
    return (list(others.filter(query).distinct()) if words else []) or list(others)


def _course_option(course, intake: dict) -> dict:
    reasons: list[dict] = []
    if course.is_free:
        reasons.append({"code": "free"})
    reasons.append({"code": "taught_in", "language": course.language})
    purpose = intake.get("language_purpose")
    if purpose and purpose in course.purposes:
        reasons.append({"code": "purpose", "purpose": purpose})
    else:
        beginner = course.level == "BEGINNER"
        reasons.append({"code": "from_zero" if beginner else "goes_deeper"})
    return {
        "kind": "course",
        "id": str(course.id),
        "title": course.title,
        "reasons": reasons,
    }
