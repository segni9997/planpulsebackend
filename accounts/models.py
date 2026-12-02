import secrets
import uuid
from datetime import timedelta
from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils import timezone

from organization.models import Cluster, Office, Tenant


class User(AbstractUser):
    """Workspace user. Roles are attached through RoleAssignment."""

    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, null=True, blank=True, related_name="users")
    # Null means "not tied to one sub-city": super administrators and tenant-wide
    # roles see every container. A set value narrows every read/write to that
    # sub-city, which is the whole tenancy boundary in the SaaS layout.
    subcity = models.ForeignKey(
        "organization.SubCity", on_delete=models.PROTECT, null=True, blank=True, related_name="users"
    )
    office = models.ForeignKey(Office, on_delete=models.PROTECT, null=True, blank=True, related_name="users")
    display_name = models.CharField(max_length=120, blank=True)
    initials = models.CharField(max_length=4, blank=True)
    language = models.CharField(max_length=8, default="en")
    # Brute-force guard: every rejected password counts, and once the count
    # reaches the workspace limit the account stops accepting logins. The
    # timestamp is that temporary ban; an administrator holding UNLOCK clears
    # both fields, which is also how a legitimate lock is lifted early.
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)

    @property
    def is_locked(self) -> bool:
        """True while a wrong-password lock is still running."""

        return self.locked_until is not None and self.locked_until > timezone.now()

    @property
    def label(self) -> str:
        return self.display_name or self.get_full_name() or self.username

    @property
    def badge(self) -> str:
        if self.initials:
            return self.initials
        parts = self.label.split()
        return "".join(part[0] for part in parts[:2]).upper() or self.username[:2].upper()

    def __str__(self) -> str:
        return self.label


class UserSession(models.Model):
    """Authenticated session record tracking short-lived access tokens,
    refresh credentials, idle activity, and the absolute workday limit.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="auth_sessions")
    access_token = models.CharField(max_length=128, unique=True, db_index=True)
    access_token_expires_at = models.DateTimeField(db_index=True)
    refresh_token = models.CharField(max_length=128, unique=True, db_index=True)
    refresh_token_expires_at = models.DateTimeField(db_index=True)
    session_expires_at = models.DateTimeField(db_index=True)  # Workday absolute timeout (8-12 hours)
    idle_timeout_minutes = models.PositiveSmallIntegerField(default=30)  # 30 standard, 15 admin
    last_activity_at = models.DateTimeField(default=timezone.now)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=255, blank=True)
    is_revoked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "is_revoked"]),
            models.Index(fields=["access_token", "is_revoked"]),
            models.Index(fields=["refresh_token", "is_revoked"]),
        ]

    def __str__(self) -> str:
        return f"Session({self.user.username}, active={not self.is_revoked})"

    @property
    def is_access_token_expired(self) -> bool:
        return timezone.now() >= self.access_token_expires_at

    @property
    def is_workday_expired(self) -> bool:
        return timezone.now() >= self.session_expires_at

    @property
    def is_idle_expired(self) -> bool:
        idle_limit = timedelta(minutes=self.idle_timeout_minutes)
        return (timezone.now() - self.last_activity_at) >= idle_limit

    def rotate_access_token(self, lifetime_minutes: int = 15):
        self.access_token = secrets.token_urlsafe(48)
        self.access_token_expires_at = timezone.now() + timedelta(minutes=lifetime_minutes)



class Role(models.Model):
    """A named bundle of permission rules, scoped per tenant.

    `created_by` is the ownership column the access screen uses: a role is only
    editable by the account that wrote it, so one administrator cannot rewrite
    another one's rules behind their back. Seeded rows leave it empty and are
    therefore system-owned, reachable by a super administrator only.

    `is_superuser_role` keeps the top role off every other screen: the role that
    grants the whole product is not something a coordinator should see, filter
    by, or hand out. It stays visible to a super administrator alone.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="roles")
    name = models.CharField(max_length=80)
    name_am = models.CharField(max_length=80, blank=True)
    initials = models.CharField(max_length=4, blank=True)
    description = models.CharField(max_length=240, blank=True)
    is_system = models.BooleanField(default=False)
    is_superuser_role = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_roles"
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="unique_role_name_per_tenant"),
        ]

    def __str__(self) -> str:
        return self.name


class PermissionRule(models.Model):
    """One capability, with the data scope it applies to."""

    RESOURCES = [
        ("PLAN", "Plan"),
        ("WEEKLY_ACTUAL", "Weekly actual"),
        ("APPROVAL", "Approval"),
        ("SUMMARY_REPORT", "Summary report"),
        ("DETAILED_RECORD", "Detailed record"),
        ("ROLE_PERMISSION", "Role & permission"),
        ("ORG_STRUCTURE", "Organization structure"),
        ("SUBCITY", "Sub-city"),
        ("AUDIT_LOG", "Audit log"),
        # Fiscal years, quarters and the rules a workspace uses to shape them.
        ("PLANNING_CALENDAR", "Planning calendar"),
        ("WOREDA", "Woreda"),
    ]
    ACTIONS = [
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
        # Opens a quarter for reporting: the dashboard, the weekly grid and every
        # entry point move to it, and the previous quarter stops accepting writes.
        ("ACTIVATE", "Activate"),
        # Special action, only used by the SUBCITY resource: it lifts the
        # sub-city pin, so the role reads and writes across every container.
        ("MANAGE_ALL", "Manage all sub-cities"),
        # Lifts a wrong-password lock so the account can sign in again before
        # the waiting period runs out.
        ("UNLOCK", "Unlock account"),
    ]
    SCOPES = [
        ("ALL_CLUSTERS", "All clusters"),
        ("ALL_OFFICES", "All offices"),
        ("OWN_CLUSTER", "Own cluster"),
        ("OWN_OFFICE", "Own office"),
    ]

    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="rules")
    resource = models.CharField(max_length=32, choices=RESOURCES)
    action = models.CharField(max_length=16, choices=ACTIONS)
    scope = models.CharField(max_length=16, choices=SCOPES)

    class Meta:
        ordering = ["resource", "action"]
        constraints = [
            models.UniqueConstraint(fields=["role", "resource", "action"], name="unique_rule_per_role_capability"),
        ]

    def __str__(self) -> str:
        return f"{self.role_id}:{self.resource}.{self.action}@{self.scope}"


class RoleAssignment(models.Model):
    """Binds a user to a role and the concrete org units the role may touch."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="role_assignments")
    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name="assignments")
    office = models.ForeignKey(Office, on_delete=models.SET_NULL, null=True, blank=True, related_name="role_assignments")
    clusters = models.ManyToManyField(Cluster, blank=True, related_name="role_assignments")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "role", "office"], name="unique_assignment"),
        ]

    def __str__(self) -> str:
        return f"{self.user_id} -> {self.role_id}"


class AuditLog(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="audit_logs")
    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="audit_logs")
    resource = models.CharField(max_length=32)
    action = models.CharField(max_length=16)
    entity_id = models.CharField(max_length=64, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.resource}.{self.action} {self.entity_id}"


class Language(models.Model):
    """A language the workspace can be displayed in.

    Rows are data, not code: adding Afaan Oromoo, Tigrinya or Arabic is an
    insert here, and the static dictionaries and `Translation` rows follow.
    """

    code = models.CharField(max_length=8, unique=True)
    name = models.CharField(max_length=64)
    native_name = models.CharField(max_length=64)
    is_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order", "code"]

    def __str__(self) -> str:
        return f"{self.code} ({self.native_name})"


class Translation(models.Model):
    """One text field of one row, in one language.

    Generic on purpose: every table with translatable text (clusters, offices,
    goals, actions, roles, units) stores its copy here instead of growing a new
    `_xx` column per language. `entity` + `object_id` point at the row without
    a cross-app foreign key, so a new table only adds a new `entity` value.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, null=True, blank=True, related_name="translations")
    entity = models.CharField(max_length=48)
    object_id = models.PositiveIntegerField()
    field = models.CharField(max_length=48)
    language = models.CharField(max_length=8)
    text = models.CharField(max_length=255)

    class Meta:
        ordering = ["entity", "object_id", "field", "language"]
        constraints = [
            models.UniqueConstraint(
                fields=["entity", "object_id", "field", "language"],
                name="unique_translation_per_field_language",
            ),
        ]
        indexes = [models.Index(fields=["entity", "language"])]

    def __str__(self) -> str:
        return f"{self.entity}:{self.object_id}.{self.field}@{self.language}"


class UiString(models.Model):
    """One interface label, addressed by its English source string.

    The React app writes `lab('Save', 'አስቀምጥ')`; the English argument is the
    key. Rows are seeded from the frontend key inventory by `sync_ui_strings`,
    and every language stores its copy in `Translation` with `entity="ui"`,
    `field="text"`, `object_id=<this row>` — so the interface behaves exactly
    like the data tables and a new language needs no code change.
    """

    key = models.CharField(max_length=255, unique=True)
    context = models.CharField(max_length=120, blank=True)

    class Meta:
        ordering = ["key"]

    def __str__(self) -> str:
        return self.key
