"""What the career page shows around a profession, catalogued or written in."""

import re

from django.db.models import Q

from apps.common.enums import ModerationStatus

from .models import Profession

#: Courses and vacancies shown beside a profession.
ROWS = 6


def find_profession(name: str) -> Profession | None:
    """The catalogue entry with this name in any of its languages.

    Compared in Python: SQLite folds case for ASCII only, so `iexact` would
    miss "бухгалтер" there, and the catalogue is a few dozen rows.
    """
    wanted = " ".join(name.split()).casefold()
    for profession in Profession.objects.filter(is_active=True):
        names = (profession.name_uz, profession.name_ru, profession.name_en)
        if wanted in {" ".join(n.split()).casefold() for n in names if n}:
            return profession
    return None


def _titled_like(name: str) -> Q | None:
    """Titles that carry every meaningful word of `name`.

    Every word, not any: "менеджер по продажам" must not bring back each
    vacancy for a manager. Endings are trimmed so that case and number do not
    matter ("продажам" finds "продаж").
    """
    words = [w for w in re.findall(r"[^\W_]+", name) if len(w) >= 3]
    if not words:
        return None
    query = Q()
    for word in words:
        stem = word[:-2] if len(word) >= 7 else word
        # iregex, not icontains: the latter is ASCII-only on SQLite.
        query &= Q(title__iregex=re.escape(stem))
    return query


def course_row(course) -> dict:
    from apps.learning.external import platform_name

    return {
        "id": str(course.id),
        "title": course.title,
        "level": course.level,
        "duration_minutes": course.duration_minutes,
        "rating": float(course.rating_avg),
        # A Coursera course opens on Coursera; the page needs the address and
        # whose site it is to say so.
        "external_url": course.external_url,
        # The platform ("Coursera"), whether a partner import or an employer
        # listed it.
        "provider_name": platform_name(course.external_url),
    }


def vacancy_row(vacancy) -> dict:
    return {
        "id": str(vacancy.id),
        "title": vacancy.title,
        "company": vacancy.employer.display_name,
        "employment_type": vacancy.employment_type,
    }


def written_in_path(name: str) -> dict:
    """Courses and vacancies for a profession the catalogue does not have.

    No skills and no readiness: nobody has said what the profession requires,
    and a number made up here would look exactly like a measured one.
    """
    from apps.jobs.models import Vacancy
    from apps.learning.models import Course

    query = _titled_like(name)
    courses, vacancies = [], []
    if query is not None:
        published = Q(status=ModerationStatus.PUBLISHED)
        courses = Course.objects.filter(published & query).order_by("-rating_avg")[:ROWS]
        vacancies = (
            Vacancy.objects.filter(published & query)
            .select_related("employer")
            .order_by("-published_at")[:ROWS]
        )
    return {
        "profession": name,
        "recommended_courses": [course_row(c) for c in courses],
        "related_vacancies": [vacancy_row(v) for v in vacancies],
    }
