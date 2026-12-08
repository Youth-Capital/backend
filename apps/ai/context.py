"""What the assistant is told before it answers: the person, and the platform.

The chat used to hand the model only the rows behind the one intent a keyword
had matched. Ask "хватит ли мне моих навыков для вакансии?" and it was given
either the skills or the vacancy, never both, and answered from half a picture.
Here it gets the whole account, in short, with every question.

Two limits hold. Nothing here identifies the person — no name, contact, birth
date, school, employer or free-text biography — because this text leaves the
platform. And every number is read from the same service the screens use, so
an answer cannot disagree with the page it is about.
"""

from __future__ import annotations

import logging
import re

from django.utils.translation import get_language

from apps.common.enums import ModerationStatus, Role
from apps.common.uzbek import fold

logger = logging.getLogger(__name__)

#: Section names as the menu shows them, and what each is for. Kept with the
#: facts rather than the instructions: an answer is *meant* to repeat these.
STUDENT_SECTIONS = (
    ({"ru": "Дашборд", "uz": "Boşqaruv paneli", "en": "Dashboard"},
     "overview: progress, capital index, today's tasks"),
    ({"ru": "Карьера", "uz": "Karyera", "en": "Career"},
     "choose a target profession or write in your own; see required skills and readiness"),
    ({"ru": "Мой план", "uz": "Mening rejam", "en": "My plan"},
     "build a step-by-step plan towards the target profession and mark tasks done"),
    ({"ru": "Курсы", "uz": "Kurslar", "en": "Courses"},
     "the course catalogue and a personal selection; some courses open on partner sites"),
    ({"ru": "Тесты", "uz": "Testlar", "en": "Tests"},
     "tests that confirm a skill; a passed test counts far more than a self-rating"),
    ({"ru": "Вакансии", "uz": "Vakansiyalar", "en": "Jobs"},
     "vacancies with a match percentage, and listings from other job sites"),
    ({"ru": "Отклики", "uz": "Arizalar", "en": "Applications"},
     "status of the applications the learner has sent"),
    ({"ru": "Навыки", "uz": "Könikmalar", "en": "Skills"},
     "inside My profile: add skills and see what confirms each level"),
    ({"ru": "Опыт", "uz": "Tajriba", "en": "Experience"},
     "inside My profile: jobs, internships, projects, volunteering"),
    ({"ru": "CV и портфолио", "uz": "CV va portfolio", "en": "CV & Portfolio"},
     "inside My profile: build a CV from the profile and download it"),
)
EMPLOYER_SECTIONS = (
    ({"ru": "Компания", "uz": "Kompaniya", "en": "Company"}, "the company profile"),
    ({"ru": "Вакансии", "uz": "Vakansiyalar", "en": "Vacancies"},
     "create and publish vacancies; open one to see matched candidates"),
    ({"ru": "Отклики", "uz": "Arizalar", "en": "Applications"},
     "people who applied, and the stage each is at"),
    ({"ru": "Курсы", "uz": "Kurslar", "en": "Courses"}, "the company's own courses"),
    ({"ru": "Тесты", "uz": "Testlar", "en": "Tests"}, "the company's own tests"),
)

#: Enough for the whole catalogue today, and a ceiling on what each question
#: costs if it grows. Past it the model is told that the list is partial.
MAX_COURSE_TITLES = 250

#: A stored task title can be a translation key ("plan.task.learn::skill=SQL").
_KEYED = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+(?:::|$)")


def readable_title(title: str) -> str:
    """A task title in words, whether a person typed it or the plan built it."""
    if not _KEYED.match(title or ""):
        return title or ""
    key, *rest = title.split("::")
    words = key.rsplit(".", 1)[-1].replace("_", " ")
    values = ", ".join(part.split("=", 1)[-1] for part in rest)
    return f"{words}: {values}" if values else words


# ---------------------------------------------------------------------------
# Catalogue entries a question names
# ---------------------------------------------------------------------------
def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^\w+#]+", fold(text or "").lower()) if w]


def _word_matches(wanted: str, typed: str) -> bool:
    """One word of a name against one typed word, allowing for its ending.

    Short names are compared whole: "Go" or "SQL" must not be found inside
    another word. Longer ones lose two letters, which covers the cases of
    Russian and the suffixes of Uzbek without joining "аналитик" to "анализ".
    """
    if len(wanted) <= 3:
        return typed == wanted
    stem = wanted if len(wanted) <= 5 else wanted[:-2]
    return typed.startswith(stem)


def named_in(question: str, rows, *, aliases: bool = False) -> list:
    """The catalogue rows whose name, in any language, the question contains."""
    typed = _words(question)
    if not typed:
        return []
    found = []
    for row in rows:
        names = [row.name_uz, row.name_ru, row.name_en]
        if aliases:
            names += [a for a in (row.aliases or []) if isinstance(a, str)]
        best = 0
        for name in names:
            wanted = _words(name)
            # A one- or two-letter name ("C", "R", "Go") is an ordinary word
            # far more often than it is a question about the language.
            if not wanted or len("".join(wanted)) < 3:
                continue
            if all(any(_word_matches(w, t) for t in typed) for w in wanted):
                best = max(best, len("".join(wanted)))
        if best:
            found.append((best, row))
    # The longest name is the most specific: "Data Analyst" over "Data".
    found.sort(key=lambda pair: -pair[0])
    return [row for _, row in found]


def professions_named(question: str) -> list:
    from apps.taxonomy.models import Profession

    return named_in(question, Profession.objects.filter(is_active=True))


def skills_named(question: str) -> list:
    from apps.taxonomy.models import Skill

    return named_in(question, Skill.objects.filter(is_active=True), aliases=True)


# ---------------------------------------------------------------------------
# Parts
# ---------------------------------------------------------------------------
def _gap(user, profession) -> dict:
    from apps.profiles.services import get_skill_gap

    gap = get_skill_gap(user, profession)

    def rows(entries):
        return [
            {
                "skill": e["skill"],
                "current_level": e["current_level"],
                "required_level": e["required_level"],
                "required": e["requirement"] == "REQUIRED",
                "confirmed": e["verified"],
            }
            for e in entries
        ]

    return {
        "profession": gap["profession"],
        "readiness_percent": gap["readiness"],
        "required_skills_met": f"{gap['required_met']} of {gap['required_total']}",
        "skills_met": rows(gap["matching_skills"]),
        "skills_below_required_level": rows(gap["partial_skills"]),
        "skills_missing": rows(gap["missing_skills"]),
    }


def _target(user) -> dict:
    profile = getattr(user, "student_profile", None)
    if profile is None:
        return {"chosen": False}
    if profile.target_profession_id:
        return {"chosen": True, **_gap(user, profile.target_profession)}
    if profile.custom_profession:
        return {
            "chosen": True,
            "profession": profile.custom_profession,
            "note": "Written in by the learner; not in the catalogue, so the "
                    "platform has no required skills or readiness for it.",
        }
    return {"chosen": False}


def _profile(user) -> dict:
    profile = getattr(user, "student_profile", None)
    if profile is None:
        return {}
    from .intake_service import intake_object

    return {
        "intake": intake_object(profile),
        "education_status": profile.education_status,
        "study_year": profile.study_year,
        "employment_status": profile.employment_status,
        "is_minor": profile.is_minor,
        "region": profile.region.name if profile.region_id else "",
        "interests": [c.name for c in profile.interests.all()[:8]],
        "languages": profile.languages,
        "profile_completion_percent": profile.profile_completion,
    }


def _skills(user) -> list[dict]:
    from apps.profiles.models import UserSkill

    return [
        {
            "skill": row.skill.name,
            "level": row.proficiency,
            "confirmed": row.is_verified,
            "strongest_evidence": row.best_source,
        }
        for row in UserSkill.objects.filter(user=user)
        .select_related("skill")
        .order_by("-proficiency")[:25]
    ]


def _experience(user) -> list[dict]:
    from apps.experience.models import Experience

    return [
        {"type": row.type, "title": row.title, "current": row.is_current}
        for row in Experience.objects.filter(user=user)[:8]
    ]


def _courses(user) -> dict:
    from apps.learning.models import Enrollment

    from .services import get_ai_service

    return {
        "enrolled": [
            {"title": e.course.title, "status": e.status, "progress_percent": e.progress}
            for e in Enrollment.objects.filter(user=user).select_related("course")[:12]
        ],
        "recommended_for_this_person": [
            {"title": r.title, **r.reason_data}
            for r in get_ai_service().recommend_courses(user, limit=6)
        ],
    }


def _tests(user) -> list[dict]:
    from apps.assessment.models import TestAttempt

    return [
        {
            "title": a.test.title,
            "result_percent": a.percentage,
            "passed": a.passed,
            "pass_mark_percent": a.test.passing_score,
            "attempt": a.attempt_no,
            "attempts_allowed": a.test.max_attempts,
        }
        for a in TestAttempt.objects.filter(user=user, submitted_at__isnull=False)
        .select_related("test")
        .order_by("-submitted_at")[:10]
    ]


def _matches(user) -> list[dict]:
    from apps.matching.models import MatchResult

    return [
        {
            "vacancy": m.vacancy.title,
            "match_percent": m.overall_score,
            "parts_percent": {
                "skill_coverage": m.coverage_score,
                "knowledge": m.knowledge_score,
                "confirmed_skills": m.verification_score,
                "experience": m.experience_score,
                "education": m.education_score,
                "location": m.location_score,
            },
            "missing_skills": [s.get("skill") for s in (m.missing_skills or [])[:5]],
        }
        for m in MatchResult.objects.filter(
            student=user, vacancy__status=ModerationStatus.PUBLISHED
        )
        .select_related("vacancy")
        .order_by("-overall_score")[:5]
    ]


def _applications(user) -> list[dict]:
    from apps.jobs.models import Application

    return [
        {
            "vacancy": a.vacancy.title,
            "status": a.status,
            "applied_on": a.applied_at.date().isoformat(),
        }
        for a in Application.objects.filter(student=user).select_related("vacancy")[:8]
    ]


def _plan(user) -> dict:
    from apps.idp.models import DevelopmentPlan, PlanStatus
    from apps.idp.services import get_today_tasks

    plan = (
        DevelopmentPlan.objects.filter(user=user, status=PlanStatus.ACTIVE)
        .order_by("-created_at")
        .first()
    )
    return {
        "exists": plan is not None,
        "period_days": plan.period_days if plan else None,
        "progress_percent": plan.progress if plan else None,
        "next_tasks": [
            {
                "title": readable_title(task.title),
                "due": task.due_date.isoformat() if task.due_date else None,
            }
            for task in get_today_tasks(user, limit=5)
        ],
    }


def _capital(user) -> dict:
    from apps.capital.services import get_capital_overview

    overview = get_capital_overview(user)
    return {
        "overall": overview["overall"],
        "axes": [
            {"name": d["name"], "score": d["score"] if d["has_data"] else "not measured yet"}
            for d in overview["dimensions"]
        ],
    }


def _vacancies(user) -> list[dict]:
    from django.db.models import Count

    from apps.jobs.models import Vacancy

    return [
        {"title": v.title, "status": v.status, "applications": v.applied}
        for v in Vacancy.objects.filter(employer__owner=user)
        .annotate(applied=Count("applications"))
        .order_by("-created_at")[:12]
    ]


def _catalogue(question: str) -> dict:
    """What the platform holds on the things this question names."""
    from apps.assessment.models import Test
    from apps.learning.models import Course
    from apps.taxonomy.models import Profession

    out: dict = {
        "professions_available": [
            p.name for p in Profession.objects.filter(is_active=True)[:80]
        ]
    }

    # Every title, not a search: "есть ли курс по дизайну" has to find "Figma
    # for Beginners", and only a whole list lets "no" be said with certainty.
    titles = Course.objects.filter(status=ModerationStatus.PUBLISHED).order_by("title")
    total = titles.count()
    out["courses_available"] = {
        "list_is_complete": total <= MAX_COURSE_TITLES,
        "total": total,
        "titles": list(titles.values_list("title", flat=True)[:MAX_COURSE_TITLES]),
    }

    professions = professions_named(question)[:2]
    if professions:
        out["professions_in_question"] = [
            {
                "name": p.name,
                "description": p.description[:400],
                "demand": p.demand_level,
                "median_salary": f"{p.median_salary} {p.currency}" if p.median_salary else None,
                "skills": [
                    {
                        "skill": link.skill.name,
                        "level": link.min_proficiency,
                        "required": link.requirement == "REQUIRED",
                    }
                    for link in p.skill_links.select_related("skill")
                ],
            }
            for p in professions
        ]

    skills = skills_named(question)[:3]
    if skills:
        published = {"status": ModerationStatus.PUBLISHED, "skill_links__skill__in": skills}
        out["for_skills_in_question"] = {
            "skills": [s.name for s in skills],
            "courses": [
                {"title": c.title, "level": c.level, "language": c.language}
                for c in Course.objects.filter(**published).distinct()[:8]
            ],
            "tests": [
                {"title": t.title, "pass_mark_percent": t.passing_score}
                for t in Test.objects.filter(**published, is_public=True).distinct()[:5]
            ],
        }
    return out


def _scoring(user) -> dict:
    from apps.matching.models import MatchWeightProfile

    return {
        "match_percent_is_the_weighted_sum_of": MatchWeightProfile.active().normalised_weights(),
        "skill_evidence_weights": {
            "self_rating": 0.35,
            "course": 0.65,
            "work_experience": 0.70,
            "passed_test": 0.90,
            "employer_confirmation": 1.00,
        },
        "readiness_percent": "share of the profession's required skills held at the required level",
        "levels": "0 to 100",
    }


def account_context(user, question: str = "") -> dict:
    """Everything the model may know about this person, for one question.

    Each part is read on its own. One that fails is left out and logged: a
    broken plan must not cost somebody the answer to a question about SQL.
    """
    language = get_language() or "uz"
    if user.role == Role.EMPLOYER:
        sections = EMPLOYER_SECTIONS
        parts = {"vacancies": _vacancies, "how_scores_work": _scoring}
    else:
        sections = STUDENT_SECTIONS
        parts = {
            "profile": _profile,
            "target_profession": _target,
            "skills": _skills,
            "experience": _experience,
            "courses": _courses,
            "test_results": _tests,
            "vacancy_matches": _matches,
            "applications": _applications,
            "plan": _plan,
            "capital_index": _capital,
            "how_scores_work": _scoring,
        }
    parts["catalogue"] = lambda _user: _catalogue(question)

    out: dict = {
        "platform_sections": [
            {"name": names.get(language, names["uz"]), "purpose": purpose}
            for names, purpose in sections
        ]
    }
    for name, read in parts.items():
        try:
            out[name] = read(user)
        except Exception:
            logger.exception("Assistant context: could not read %s", name)
    return out
