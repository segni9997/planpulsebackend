"""Add the planning-calendar resource and hand it to the existing roles.

Years, quarters and the settings that shape them used to be reachable from the
management command only. They are now a screen of their own, so they need their
own capability: PLANNING_CALENDAR with VIEW, CREATE, UPDATE and ACTIVATE.

The grants follow the same logic as the rest of the workspace. A central
coordinator runs the calendar; a cluster coordinator and an office focal person
read it, because they need to know which quarter and week they are reporting
against but never decide it.

Fresh databases get the same rules from `seed_demo`.
"""

from django.db import migrations, models


GRANTS = {
    "Central coordinator": ["VIEW", "CREATE", "UPDATE", "ACTIVATE"],
    "Cluster coordinator": ["VIEW"],
    "Office focal person": ["VIEW"],
}


def grant_calendar(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    for role_name, actions in GRANTS.items():
        for role in Role.objects.filter(name=role_name):
            scope = (
                "OWN_OFFICE"
                if role_name == "Office focal person"
                else "OWN_CLUSTER"
                if role_name == "Cluster coordinator"
                else "ALL_CLUSTERS"
            )
            for action in actions:
                PermissionRule.objects.get_or_create(
                    role=role,
                    resource="PLANNING_CALENDAR",
                    action=action,
                    defaults={"scope": scope},
                )


def revoke_calendar(apps, schema_editor):
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    PermissionRule.objects.filter(resource="PLANNING_CALENDAR").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0011_mark_superuser_roles"),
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
                ],
                max_length=32,
            ),
        ),
        migrations.AlterField(
            model_name="permissionrule",
            name="action",
            field=models.CharField(
                choices=[
                    ("CREATE", "Create"),
                    ("UPDATE", "Update"),
                    ("DELETE", "Delete"),
                    ("LOCK", "Lock"),
                    ("SUBMIT", "Submit"),
                    ("VIEW_QUEUE", "View queue"),
                    ("APPROVE", "Approve"),
                    ("REJECT", "Reject"),
                    ("VIEW", "View"),
                    ("EXPORT", "Export"),
                    ("ASSIGN", "Assign"),
                    ("EDIT_PAST", "Edit past weeks"),
                    ("ACTIVATE", "Activate"),
                    ("MANAGE_ALL", "Manage all sub-cities"),
                ],
                max_length=16,
            ),
        ),
        migrations.RunPython(grant_calendar, revoke_calendar),
    ]
