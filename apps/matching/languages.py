"""How well a learner speaks the languages vacancies ask for."""

from __future__ import annotations

from apps.common.spoken_languages import (
    LANGUAGE_LEVEL_SCORES,
    LANGUAGE_SKILL_SLUGS,
    declared_codes,
)


def spoken_levels(student) -> dict[str, int] | None:
    """Language skill → level on the 0–100 scale, or None if never asked.

    None and an empty answer are different. Everybody who signed up before the
    question existed has an empty list, and reading that as "speaks nothing"
    would take away every vacancy that names a language.
    """
    from apps.profiles.models import SkillStatus, UserSkill

    profile = getattr(student, "student_profile", None)
    declared = getattr(profile, "languages", None)
    if not declared_codes(declared):
        return None

    levels = {
        LANGUAGE_SKILL_SLUGS[str(entry["code"]).lower()]: LANGUAGE_LEVEL_SCORES.get(
            entry.get("level"), 0
        )
        for entry in declared
        if declared_codes([entry])
    }
    # A language added on the skills page counts even if the answer left it
    # out, and a level proved by a test counts over the one declared.
    for slug, proficiency, status in UserSkill.objects.filter(
        user=student, proficiency__gt=0, skill__slug__in=LANGUAGE_SKILL_SLUGS.values()
    ).values_list("skill__slug", "proficiency", "status"):
        if slug not in levels or status == SkillStatus.VERIFIED:
            levels[slug] = max(levels.get(slug, 0), proficiency)
    return levels
