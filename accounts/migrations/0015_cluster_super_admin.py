"""Add the Cluster super admin role (OWN_CLUSTER full admin) to every tenant."""

from django.db import migrations


CLUSTER_SUPER_ADMIN_RULES = {
    "PLAN": ["VIEW", "CREATE", "UPDATE", "DELETE", "SUBMIT"],
    "WEEKLY_ACTUAL": ["VIEW", "CREATE", "UPDATE", "DELETE", "SUBMIT", "LOCK", "EDIT_PAST"],
    "APPROVAL": ["VIEW_QUEUE", "APPROVE", "REJECT"],
    "SUMMARY_REPORT": ["VIEW", "EXPORT"],
    "DETAILED_RECORD": ["VIEW", "EXPORT"],
    "ROLE_PERMISSION": ["VIEW", "CREATE", "UPDATE", "DELETE", "ASSIGN", "UNLOCK"],
    "ORG_STRUCTURE": ["VIEW", "CREATE", "UPDATE", "DELETE"],
    "AUDIT_LOG": ["VIEW", "EXPORT"],
    "PLANNING_CALENDAR": ["VIEW"],
}


def add_cluster_super_admin(apps, schema_editor):
    Tenant = apps.get_model("organization", "Tenant")
    Role = apps.get_model("accounts", "Role")
    PermissionRule = apps.get_model("accounts", "PermissionRule")

    for tenant in Tenant.objects.all():
        role, _ = Role.objects.get_or_create(
            tenant=tenant,
            name="Cluster super admin",
            defaults={
                "description": "Full administrative and operational control within assigned cluster(s).",
                "is_system": True,
                "is_superuser_role": False,
            },
        )
        for resource, actions in CLUSTER_SUPER_ADMIN_RULES.items():
            for action in actions:
                PermissionRule.objects.get_or_create(
                    role=role,
                    resource=resource,
                    action=action,
                    defaults={"scope": "OWN_CLUSTER"},
                )


def remove_cluster_super_admin(apps, schema_editor):
    Role = apps.get_model("accounts", "Role")
    Role.objects.filter(name="Cluster super admin").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0014_usersession"),
        ("organization", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(add_cluster_super_admin, remove_cluster_super_admin),
    ]
