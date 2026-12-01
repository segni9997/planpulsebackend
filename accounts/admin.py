from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import AuditLog, PermissionRule, Role, RoleAssignment, User


@admin.register(User)
class WorkspaceUserAdmin(UserAdmin):
    list_display = ("username", "label", "tenant", "office", "is_staff")
    list_filter = ("tenant", "is_staff", "is_active")
    fieldsets = UserAdmin.fieldsets + (
        ("Workspace", {"fields": ("tenant", "office", "display_name", "initials", "language")}),
    )


class PermissionRuleInline(admin.TabularInline):
    model = PermissionRule
    extra = 1


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    list_display = ("name", "tenant", "initials", "is_system")
    list_filter = ("tenant", "is_system")
    inlines = [PermissionRuleInline]


@admin.register(RoleAssignment)
class RoleAssignmentAdmin(admin.ModelAdmin):
    list_display = ("user", "role", "office")
    list_filter = ("role",)
    filter_horizontal = ("clusters",)


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("resource", "action", "actor", "entity_id", "created_at")
    list_filter = ("resource", "action")
    readonly_fields = ("tenant", "actor", "resource", "action", "entity_id", "payload", "created_at")
