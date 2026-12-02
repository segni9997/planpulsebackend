"""Add Woreda model under Office."""

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("organization", "0002_subcity"),
    ]

    operations = [
        migrations.CreateModel(
            name="Woreda",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("code", models.CharField(blank=True, default="", max_length=32)),
                ("name", models.CharField(max_length=120)),
                ("name_am", models.CharField(blank=True, default="", max_length=120)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "office",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="woredas",
                        to="organization.office",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="woredas",
                        to="organization.tenant",
                    ),
                ),
            ],
            options={
                "ordering": ["office__name", "name"],
            },
        ),
        migrations.AddConstraint(
            model_name="woreda",
            constraint=models.UniqueConstraint(fields=("office", "name"), name="unique_woreda_name_per_office"),
        ),
        migrations.AddIndex(
            model_name="woreda",
            index=models.Index(fields=["office"], name="org_woreda_office_idx"),
        ),
    ]
