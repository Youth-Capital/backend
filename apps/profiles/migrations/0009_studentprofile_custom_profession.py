from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("profiles", "0008_alter_education_language"),
    ]

    operations = [
        migrations.AddField(
            model_name="studentprofile",
            name="custom_profession",
            field=models.CharField(blank=True, max_length=120),
        ),
    ]
