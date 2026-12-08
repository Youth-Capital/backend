from django.db import migrations


class Migration(migrations.Migration):
    """Joins two 0009s written side by side; neither touches the other's columns."""

    dependencies = [
        ("profiles", "0009_learner_time_goals_and_declared_experience"),
        ("profiles", "0009_studentprofile_custom_profession"),
    ]

    operations = []
