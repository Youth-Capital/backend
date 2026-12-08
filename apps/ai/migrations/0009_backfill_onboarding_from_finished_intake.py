"""Mark onboarding as done for everyone who already finished the interview.

Completing the interview never set `onboarding_completed_at`, so the sign-in
redirect kept sending finished learners back to it — and because a completed
session is no longer "in progress", each visit started a new interview at
question one. The code now sets it; this is for the people it already
happened to, who would otherwise have to sit through the whole thing again to
reach their own dashboard.

The timestamp taken is the one the interview actually finished at, not now:
the column is read as "when were they asked", and the analytics count it.
"""

from django.db import migrations


def mark_finished_interviews_as_onboarded(apps, schema_editor):
    IntakeSession = apps.get_model("ai", "IntakeSession")
    StudentProfile = apps.get_model("profiles", "StudentProfile")

    finished = (
        IntakeSession.objects.filter(status="COMPLETED", completed_at__isnull=False)
        .order_by("completed_at")
        .values_list("user_id", "completed_at")
    )

    # Oldest first, and only where the column is still empty, so somebody who
    # ran the interview twice is stamped with the first time they finished it.
    for user_id, completed_at in finished.iterator():
        StudentProfile.objects.filter(
            user_id=user_id, onboarding_completed_at__isnull=True
        ).update(onboarding_completed_at=completed_at)


class Migration(migrations.Migration):
    dependencies = [
        ("ai", "0008_alter_airecommendation_type"),
        ("profiles", "0008_alter_education_language"),
    ]

    operations = [
        # Irreversible by intent rather than by omission: undoing it would mean
        # clearing a column that other things also set, and there is no record
        # of which rows this filled.
        migrations.RunPython(
            mark_finished_interviews_as_onboarded,
            migrations.RunPython.noop,
        ),
    ]
