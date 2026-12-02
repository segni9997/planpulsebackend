"""Add execution_level and woreda to ActionItem."""

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("organization", "0003_woreda"),
        ("planning", "0008_periodallocation_tags"),
    ]

    operations = [
        migrations.AddField(
            model_name="actionitem",
            name="execution_level",
            field=models.CharField(
                choices=[("OFFICE", "Office"), ("WOREDA", "Woreda")],
                default="OFFICE",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="actionitem",
            name="woreda",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="actions",
                to="organization.woreda",
            ),
        ),
    ]
