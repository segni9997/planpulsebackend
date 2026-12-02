"""Add the WOREDA resource and grant default permissions to existing roles."""

from django.db import migrations, models


GRANTS = {
    "Sub-city administrator": ("ALL_CLUSTERS", ["VIEW", "CREATE", "UPDATE", "DELETE"]),
    "Central coordinator": ("ALL_CLUSTERS", ["VIEW", "CREATE", "UPDATE"]),
    "Cluster coordinator": ("OWN_CLUSTER", ["VIEW"]),
    "Office focal person": ("OWN_OFFICE", ["VIEW"]),
}


def grant_woreda(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    for role_name, (scope, actions) in GRANTS.items():
        for role in Role.objects.filter(name=role_name):
            for action in actions:
                PermissionRule.objects.get_or_create(
                    role=role,
                    resource="WOREDA",
                    action=action,
                    defaults={"scope": scope},
                )


def revoke_woreda(apps, schema_editor):
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    PermissionRule.objects.filter(resource="WOREDA").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0015_cluster_super_admin"),
    ]

    operations = [
        migrations.AlterField(
            model_name="permissionrule",
            name="resource",
            field=models.CharField(
                choices=[
                    ("PLAN", "Plan"),
                    ("WEEKLY_ACTUAL", "Weekly actual"),
                    ("APPROVAL", "Approval"),
                    ("SUMMARY_REPORT", "Summary report"),
                    ("DETAILED_RECORD", "Detailed record"),
                    ("ROLE_PERMISSION", "Role & permission"),
                    ("ORG_STRUCTURE", "Organization structure"),
                    ("SUBCITY", "Sub-city"),
                    ("AUDIT_LOG", "Audit log"),
                    ("PLANNING_CALENDAR", "Planning calendar"),
                    ("WOREDA", "Woreda"),
                ],
                max_length=24,
            ),
        ),
        migrations.RunPython(grant_woreda, revoke_woreda),
    ]
