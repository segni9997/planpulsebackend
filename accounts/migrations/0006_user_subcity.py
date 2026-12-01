"""Pin a user to one sub-city container (null = tenant-wide)."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("organization", "0002_subcity"),
        ("accounts", "0005_uistring"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="subcity",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="users",
                to="organization.subcity",
            ),
        ),
    ]
