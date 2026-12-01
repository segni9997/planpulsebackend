"""Count wrong passwords, lock the account, and let a role lift the lock.

Two columns on the user keep the guard honest: how many passwords were rejected
in a row, and until when the account refuses logins. The new UNLOCK action on
ROLE_PERMISSION is how a person, not a clock, clears that lock.

The grant follows the shape of the workspace: the central team already manages
people, so it also lets them back in. A cluster coordinator and an office focal
person keep their narrower access and wait for it.

Fresh databases get the same rule from `seed_demo`.
"""

from django.db import migrations, models


def grant_unlock(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    for role in Role.objects.filter(name="Central coordinator"):
        PermissionRule.objects.get_or_create(
            role=role,
            resource="ROLE_PERMISSION",
            action="UNLOCK",
            defaults={"scope": "ALL_CLUSTERS"},
        )


def revoke_unlock(apps, schema_editor):
    PermissionRule = apps.get_model("accounts", "PermissionRule")
    PermissionRule.objects.filter(resource="ROLE_PERMISSION", action="UNLOCK").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0012_planning_calendar_permission"),
    ]

    operations = [
        migrations.AddField(
            model_name="user",
            name="failed_attempts",
            field=models.PositiveSmallIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="user",
            name="locked_until",
            field=models.DateTimeField(blank=True, null=True),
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
                    ("UNLOCK", "Unlock account"),
                ],
                max_length=16,
            ),
        ),
        migrations.RunPython(grant_unlock, revoke_unlock),
    ]
