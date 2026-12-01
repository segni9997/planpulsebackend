"""Add the sub-city container above clusters.

Existing deployments hold exactly one sub-city worth of data, so the backfill
folds every cluster of a tenant into a placeholder container. That keeps the
upgrade lossless: nothing moves, the new layer simply appears on top.
"""

import django.db.models.deletion
from django.db import migrations, models


def fold_into_container(apps, schema_editor):
    Tenant = apps.get_model("organization", "Tenant")
    SubCity = apps.get_model("organization", "SubCity")
    Cluster = apps.get_model("organization", "Cluster")
    for tenant in Tenant.objects.all():
        subcity, _created = SubCity.objects.get_or_create(
            tenant=tenant,
            code="BOLE",
            defaults={"name": "Bole Sub-City", "name_am": "ቦሌ ክፍለ ከተማ", "color": "blue"},
        )
        Cluster.objects.filter(tenant=tenant, subcity__isnull=True).update(subcity=subcity)


class Migration(migrations.Migration):
    dependencies = [("organization", "0001_initial")]

    operations = [
        migrations.CreateModel(
            name="SubCity",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=120)),
                ("name_am", models.CharField(blank=True, max_length=120)),
                ("code", models.CharField(max_length=32)),
                (
                    "color",
                    models.CharField(
                        choices=[
                            ("blue", "Blue"),
                            ("teal", "Teal"),
                            ("amber", "Amber"),
                            ("violet", "Violet"),
                            ("rose", "Rose"),
                        ],
                        default="blue",
                        max_length=12,
                    ),
                ),
                ("sort_order", models.PositiveSmallIntegerField(default=0)),
                ("is_active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="subcities",
                        to="organization.tenant",
                    ),
                ),
            ],
            options={
                "verbose_name_plural": "sub-cities",
                "ordering": ["sort_order", "name"],
                "constraints": [
                    models.UniqueConstraint(fields=("tenant", "name"), name="unique_subcity_name_per_tenant"),
                    models.UniqueConstraint(fields=("tenant", "code"), name="unique_subcity_code_per_tenant"),
                ],
            },
        ),
        migrations.AddField(
            model_name="cluster",
            name="subcity",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="clusters",
                to="organization.subcity",
            ),
        ),
        migrations.RunPython(fold_into_container, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="cluster",
            name="subcity",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="clusters",
                to="organization.subcity",
            ),
        ),
        migrations.RemoveConstraint(model_name="cluster", name="unique_cluster_name_per_tenant"),
        migrations.AddConstraint(
            model_name="cluster",
            constraint=models.UniqueConstraint(fields=("subcity", "name"), name="unique_cluster_name_per_subcity"),
        ),
    ]
