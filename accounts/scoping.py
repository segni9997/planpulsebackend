"""Capability and data-scope resolution for the current user.

A user may hold several roles. Capabilities are the union of the assigned
roles' rules, and office visibility is the union of every rule's scope:

* ALL_CLUSTERS / ALL_OFFICES -> every office in the tenant
* OWN_CLUSTER -> offices of the assigned clusters (plus the user's office cluster)
* OWN_OFFICE -> the assigned office (or the user's own office)

A user pinned to one sub-city never reaches past its edge: the container
narrows every scope, including the "all" ones, unless the role holds
SUBCITY.MANAGE_ALL.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import QuerySet

from organization.models import Office

from .models import PermissionRule, RoleAssignment

SCOPE_RANK = {"OWN_OFFICE": 1, "OWN_CLUSTER": 2, "ALL_OFFICES": 3, "ALL_CLUSTERS": 4}
GLOBAL_SCOPES = {"ALL_CLUSTERS", "ALL_OFFICES"}


@dataclass
class OfficeScope:
    """Resolved office visibility for one user."""

    all_access: bool = False
    office_ids: set[int] = field(default_factory=set)

    def allows(self, office_id: int | None) -> bool:
        if self.all_access:
            return True
        return bool(office_id) and int(office_id) in self.office_ids


def rules_for(user) -> QuerySet[PermissionRule]:
    if not user or not user.is_authenticated:
        return PermissionRule.objects.none()
    if user.is_superuser:
        return PermissionRule.objects.all()
    return PermissionRule.objects.filter(role__assignments__user=user).distinct()


def capabilities(user) -> dict[str, str | None]:
    """Map resource -> best scope, for UI gating."""

    result: dict[str, str | None] = {}
    if user.is_superuser:
        for resource, _label in PermissionRule.RESOURCES:
            result[resource] = "ALL_CLUSTERS"
        return result
    for rule in rules_for(user):
        current = result.get(rule.resource)
        if current is None or SCOPE_RANK[rule.scope] > SCOPE_RANK[current]:
            result[rule.resource] = rule.scope
    return result


def capability_scopes(user) -> dict[str, dict[str, str]]:
    """Map resource -> {action -> best scope}.

    A super administrator holds every capability by definition, whatever the
    role rows say, so the interface never hides a page from them.
    """

    result: dict[str, dict[str, str]] = {}
    if user and user.is_superuser:
        return {
            resource: {action: "ALL_CLUSTERS" for action, _label in PermissionRule.ACTIONS}
            for resource, _label in PermissionRule.RESOURCES
        }
    for rule in rules_for(user):
        actions = result.setdefault(rule.resource, {})
        current = actions.get(rule.action)
        if current is None or SCOPE_RANK[rule.scope] > SCOPE_RANK[current]:
            actions[rule.action] = rule.scope
    return result


def has_capability(user, resource: str, *actions: str) -> bool:
    if not user or not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    granted = capability_scopes(user).get(resource, {})
    return any(action in granted for action in actions)


def best_scope(user, resource: str, *actions: str) -> str | None:
    if user.is_superuser:
        return "ALL_CLUSTERS"
    granted = capability_scopes(user).get(resource, {})
    scopes = [granted[action] for action in actions if action in granted]
    if not scopes:
        return None
    return max(scopes, key=lambda scope: SCOPE_RANK[scope])


def user_subcity_id(user) -> int | None:
    """The sub-city container a user is pinned to, or None for tenant-wide.

    A super administrator is tenant-wide by definition, whatever the column
    says, so the SaaS selector can never lock them out of a new sub-city.
    SUBCITY.MANAGE_ALL is the explicit way to give a role the same reach: it
    lifts the pin for every read and write, in one place.
    """

    if not user or not user.is_authenticated or user.is_superuser:
        return None
    if has_capability(user, "SUBCITY", "MANAGE_ALL"):
        return None
    return getattr(user, "subcity_id", None)


def office_scope(user) -> OfficeScope:
    """Resolve every office the user may read (union across roles)."""

    if not user or not user.is_authenticated:
        return OfficeScope()
    if user.is_superuser:
        return OfficeScope(all_access=True)

    tenant_offices = Office.objects.filter(tenant_id=user.tenant_id) if user.tenant_id else Office.objects.none()
    subcity_id = user_subcity_id(user)
    if subcity_id:
        tenant_offices = tenant_offices.filter(cluster__subcity_id=subcity_id)
    assignments = (
        RoleAssignment.objects.filter(user=user)
        .select_related("office", "office__cluster")
        .prefetch_related("clusters")
    )
    assignments = list(assignments)

    scopes = {rule.scope for rule in rules_for(user)}
    if not scopes:
        return OfficeScope()

    if scopes & GLOBAL_SCOPES:
        # "All" stops at the container edge for a pinned account. Returning a
        # bare all_access would let an office id from a neighbouring sub-city
        # pass `allows()`, which is exactly the leak the container prevents.
        if subcity_id:
            return OfficeScope(office_ids=set(tenant_offices.values_list("id", flat=True)))
        return OfficeScope(all_access=True)

    cluster_ids: set[int] = set()
    office_ids: set[int] = set()

    if "OWN_CLUSTER" in scopes:
        for assignment in assignments:
            cluster_ids.update(assignment.clusters.values_list("id", flat=True))
            if assignment.office_id and assignment.office:
                cluster_ids.add(assignment.office.cluster_id)
        if user.office_id and user.office:
            cluster_ids.add(user.office.cluster_id)

    if "OWN_OFFICE" in scopes:
        for assignment in assignments:
            if assignment.office_id:
                office_ids.add(assignment.office_id)
        if user.office_id:
            office_ids.add(user.office_id)

    if cluster_ids:
        office_ids.update(
            tenant_offices.filter(cluster_id__in=cluster_ids).values_list("id", flat=True)
        )

    return OfficeScope(all_access=False, office_ids=office_ids)


def scope_offices(user) -> QuerySet[Office]:
    """Offices visible to the user, as a queryset."""

    queryset = Office.objects.filter(is_active=True)
    if user.tenant_id:
        queryset = queryset.filter(tenant_id=user.tenant_id)
    subcity_id = user_subcity_id(user)
    if subcity_id:
        queryset = queryset.filter(cluster__subcity_id=subcity_id)
    scope = office_scope(user)
    if scope.all_access:
        return queryset
    return queryset.filter(id__in=scope.office_ids)


def scope_clusters(user):
    """Clusters visible to the user.

    Visibility cannot be derived from offices alone: a cluster is an empty shell
    until its first office is created, and it must still show up for whoever
    created it. A global scope therefore reaches every cluster inside the
    reachable containers, while an OWN_* scope keeps the clusters its offices
    unlock plus the ones a role assignment names explicitly.
    """

    from organization.models import Cluster

    queryset = Cluster.objects.all()
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.tenant_id:
        queryset = queryset.filter(tenant_id=user.tenant_id)
    subcity_id = user_subcity_id(user)
    if subcity_id:
        queryset = queryset.filter(subcity_id=subcity_id)
    scope = office_scope(user)
    if scope.all_access:
        return queryset
    if any(rule.scope in GLOBAL_SCOPES for rule in rules_for(user)):
        # The container is the boundary of a global scope, not the office list:
        # a cluster created a minute ago has no offices yet.
        return queryset
    named = set(
        RoleAssignment.objects.filter(user=user, clusters__isnull=False).values_list(
            "clusters__id", flat=True
        )
    )
    return (queryset.filter(offices__id__in=scope.office_ids) | queryset.filter(id__in=named)).distinct()


def scope_subcities(user):
    """Sub-city containers the user may see (all for a tenant-wide account)."""

    from organization.models import SubCity

    queryset = SubCity.objects.all()
    if user and user.tenant_id:
        queryset = queryset.filter(tenant_id=user.tenant_id)
    subcity_id = user_subcity_id(user)
    if subcity_id:
        queryset = queryset.filter(id=subcity_id)
    return queryset


def can_touch_office(user, office_id: int | None) -> bool:
    if not office_id:
        return False
    return office_scope(user).allows(office_id)


def role_manage_block(user, role) -> str | None:
    """None when the caller may change this role, else the reason it is locked.

    Two rules keep access from drifting: a role belongs to the account that
    created it, and it never belongs to an account that holds it. Together they
    stop an administrator from widening their own access in place, and stop one
    administrator from rewriting another one's rules.
    """

    if not user or not user.is_authenticated:
        return "NOT_AUTHENTICATED"
    if user.is_superuser:
        return None
    if role.assignments.filter(user_id=user.id).exists():
        return "SELF_ROLE"
    if role.created_by_id != user.id:
        return "NOT_OWNER"
    return None


def may_manage_role(user, role) -> bool:
    """True when the caller created the role and does not hold it himself."""

    return role_manage_block(user, role) is None


def visible_roles(user):
    """Roles the caller may see at all.

    The super-administrator role is left out for everybody else: its existence
    alone describes the top of the hierarchy, it must never appear in a role
    picker, and it must not be assignable by someone who cannot see it.
    """

    from .models import Role

    queryset = Role.objects.all()
    if not user or not user.is_authenticated:
        return queryset.none()
    if user.tenant_id:
        queryset = queryset.filter(tenant_id=user.tenant_id)
    if not user.is_superuser:
        queryset = queryset.filter(is_superuser_role=False)
    return queryset


SUBCITY_ADMIN_ROLE_NAME = "Sub-city administrator"


def ensure_subcity_admin_role(tenant):
    """Ensure the tenant has a dedicated Sub-city administrator role.

    Holds every capability inside the pinned sub-city (ALL_CLUSTERS) except
    SUBCITY.MANAGE_ALL so a sub-city administrator can set up clusters,
    offices, plans, and users for their own sub-city from scratch.
    """

    if tenant is None:
        return None
    from .models import PermissionRule, Role

    role, created = Role.objects.get_or_create(
        tenant=tenant,
        name=SUBCITY_ADMIN_ROLE_NAME,
        defaults={
            "name_am": "የክፍለ ከተማ አስተዳዳሪ",
            "initials": "SCA",
            "is_system": True,
            "is_superuser_role": False,
        },
    )
    if created or not role.rules.exists():
        rules = [
            PermissionRule(role=role, resource=resource, action=action, scope="ALL_CLUSTERS")
            for resource, _label in PermissionRule.RESOURCES
            for action, _action_label in PermissionRule.ACTIONS
            if not (resource == "SUBCITY" and action == "MANAGE_ALL")
        ]
        PermissionRule.objects.bulk_create(rules)
    return role

