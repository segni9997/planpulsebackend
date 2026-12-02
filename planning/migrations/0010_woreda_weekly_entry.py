"""Add WoredaWeeklyEntry for per-Woreda plan & actual roll-up under ActionItem."""

from decimal import Decimal
from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("organization", "0003_woreda"),
        ("planning", "0009_actionitem_woreda"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="WoredaWeeklyEntry",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("planned_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=14)),
                ("actual_value", models.DecimalField(decimal_places=2, default=Decimal("0"), max_digits=14)),
                ("variance_remark", models.CharField(blank=True, default="", max_length=500)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "action",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="woreda_entries",
                        to="planning.actionitem",
                    ),
                ),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "week",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="woreda_entries",
                        to="planning.week",
                    ),
                ),
                (
                    "woreda",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="weekly_entries",
                        to="organization.woreda",
                    ),
                ),
            ],
            options={
                "ordering": ["action_id", "woreda__name", "week__sequence"],
            },
        ),
        migrations.AddConstraint(
            model_name="woredaweeklyentry",
            constraint=models.UniqueConstraint(fields=("action", "woreda", "week"), name="unique_woreda_entry_action_week"),
        ),
        migrations.AddIndex(
            model_name="woredaweeklyentry",
            index=models.Index(fields=["action", "week"], name="planning_wo_action__e10d91_idx"),
        ),
        migrations.AddIndex(
            model_name="woredaweeklyentry",
            index=models.Index(fields=["woreda", "week"], name="planning_wo_woreda__9d79fa_idx"),
        ),
    ]
