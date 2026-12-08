"""Move the answers that were already given into the columns that now hold them.

Three interview questions — what they came for, what experience they have, how
much time they have a week — were asked of every learner since the interview
existed and read by nothing. The answers were not lost: they sit in the
session's `answers`. This copies them onto the profile, so nobody has to be
asked a second time for something they have already said.

Only empty columns are filled. The migration is about the past; anything set
since is a later and better answer.
"""

from django.db import migrations

WEEKLY_HOURS = {"LT_3", "3_7", "8_15", "GT_15"}

GOALS = {
    "CHOOSE_CAREER",
    "LEARN_NEW",
    "IMPROVE",
    "INTERNSHIP",
    "FIND_JOB",
    "CHANGE_CAREER",
    "BUILD_CV",
    "EXPERIENCE",
}

#: The interview's names for kinds of experience, as the experience table's
#: own. Spelled out here rather than imported: a migration has to keep working
#: when the code it was written beside has moved on. "None" maps to nothing.
EXPERIENCE_KINDS = {
    "JOB": "WORK",
    "INTERNSHIP": "INTERNSHIP",
    "PROJECT": "PROJECT",
    "FREELANCE": "FREELANCE",
    "VOLUNTEER": "VOLUNTEER",
    "HACKATHON": "HACKATHON",
    "COMPETITION": "COMPETITION",
    "CERTIFICATE": "ACHIEVEMENT",
}


def _codes(value, allowed):
    """The recognised codes in a stored answer, in the order they were given.

    `allowed` is either a set of codes kept as they are, or a mapping onto the
    names another table uses.
    """
    if not isinstance(value, list):
        return []
    found = [item for item in value if isinstance(item, str) and item in allowed]
    if isinstance(allowed, dict):
        return [allowed[item] for item in found]
    return found


def copy_answers_onto_profiles(apps, schema_editor):
    IntakeSession = apps.get_model("ai", "IntakeSession")
    StudentProfile = apps.get_model("profiles", "StudentProfile")

    sessions = (
        IntakeSession.objects.filter(status="COMPLETED")
        .order_by("completed_at")
        .values_list("user_id", "answers")
    )

    # Oldest first and empty-only below, so a learner who ran the interview
    # twice keeps what they said the first time rather than the last.
    for user_id, answers in sessions.iterator():
        answers = answers or {}
        profile = StudentProfile.objects.filter(user_id=user_id).first()
        if profile is None:
            continue

        changed = []
        hours = answers.get("hours_per_week")
        if not profile.weekly_hours and hours in WEEKLY_HOURS:
            profile.weekly_hours = hours
            changed.append("weekly_hours")

        goals = _codes(answers.get("goals"), GOALS)
        if not profile.goals and goals:
            profile.goals = goals
            changed.append("goals")

        experience = _codes(answers.get("experience_kinds"), EXPERIENCE_KINDS)
        if not profile.declared_experience and experience:
            profile.declared_experience = experience
            changed.append("declared_experience")

        if changed:
            profile.save(update_fields=changed)


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0009_backfill_onboarding_from_finished_intake"),
        ("profiles", "0009_learner_time_goals_and_declared_experience"),
    ]

    operations = [
        # Irreversible by intent: undoing it would clear columns that other
        # things also write, and there is no record of which rows this filled.
        migrations.RunPython(copy_answers_onto_profiles, migrations.RunPython.noop),
    ]
