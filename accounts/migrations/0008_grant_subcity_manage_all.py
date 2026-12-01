"""Hand the new tenant-wide sub-city permission to the existing administrators.

Before this release the sub-city endpoints were gated on ROLE_PERMISSION write,
which also let a coordinator pinned to one container rename or onboard any
other. SUBCITY.MANAGE_ALL now means exactly "every sub-city", so it goes to the
roles that already administer the whole organization structure: they hold both
ORG_STRUCTURE.DELETE and ROLE_PERMISSION.UPDATE. A coordinator that only
reviews plans is left pinned, which is the point of the split.

Fresh databases get the rule from `seed_demo`, which enumerates every resource
and action for the "Super administrator" role.
"""

from django.db import migrations


def grant_manage_all(apps, schema_editor):
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    org_admins = PermissionRule.objects.filter(resource="ORG_STRUCTURE", action="DELETE").values_list(
        "role_id", flat=True
    )
    for role_id in set(org_admins):
        if not PermissionRule.objects.filter(role_id=role_id, resource="ROLE_PERMISSION", action="UPDATE").exists():
            continue
        PermissionRule.objects.get_or_create(
            role_id=role_id,
            resource="SUBCITY",
            action="MANAGE_ALL",
            defaults={"scope": "ALL_CLUSTERS"},
        )


def revoke_manage_all(apps, schema_editor):
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    PermissionRule.objects.filter(resource="SUBCITY", action="MANAGE_ALL").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0007_subcity_manage_all_permission"),
    ]

    operations = [
        migrations.RunPython(grant_manage_all, revoke_manage_all),
    ]
