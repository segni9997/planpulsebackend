"""Flag the role that already stands for the super administrator.

Tenants seeded before `is_superuser_role` existed carry a "Super administrator"
role that would otherwise stay visible to every coordinator.
"""

from django.db import migrations

TOP_ROLE_NAMES = ("Super administrator", "Super admin", "Superuser")


def mark_superuser_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    for name in TOP_ROLE_NAMES:
        Role.objects.filter(name__iexact=name).update(is_superuser_role=True)


def unmark_superuser_roles(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    Role.objects.update(is_superuser_role=False)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0010_role_is_superuser_role"),
    ]

    operations = [
        migrations.RunPython(mark_superuser_roles, unmark_superuser_roles),
    ]
