"""Organization structure endpoints: sub-cities, clusters and offices.

These back the inline "manage" mode of the weekly execution table, so every
write is capability-checked, validated and audited. The sub-city is the top
container of the SaaS layout: a tenant owns many, a cluster belongs to one.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Count, ProtectedError, Q
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.i18n import translations_by_language
from config.pagination import slice_page
from accounts.scoping import (
    can_touch_office,
    ensure_subcity_admin_role,
    has_capability,
    scope_clusters,
    scope_offices,
    scope_subcities,
    user_subcity_id,
)

from .models import Cluster, Office, SubCity, Woreda


def subcity_payload(subcity: SubCity, copy: dict | None = None) -> dict:
    return {
        "id": subcity.id,
        "name": subcity.name,
        "name_am": subcity.name_am,
        "code": subcity.code,
        "color": subcity.color,
        "sort_order": subcity.sort_order,
        "is_active": subcity.is_active,
        "cluster_count": getattr(subcity, "cluster_count", subcity.clusters.count()),
        "office_count": getattr(subcity, "office_count", 0),
        "translations": (copy or {}).get(subcity.id, {}),
    }


def cluster_payload(cluster: Cluster) -> dict:
    return {
        "id": cluster.id,
        "name": cluster.name,
        "name_am": cluster.name_am,
        "color": cluster.color,
        "sort_order": cluster.sort_order,
        "subcity_id": cluster.subcity_id,
        "subcity": cluster.subcity.name,
        "office_count": cluster.offices.count(),
    }


def office_payload(office: Office) -> dict:
    return {
        "id": office.id,
        "name": office.name,
        "name_am": office.name_am,
        "code": office.code,
        "cluster_id": office.cluster_id,
        "cluster": office.cluster.name,
        "cluster_color": office.cluster.color,
        "subcity_id": office.cluster.subcity_id,
        "subcity": office.cluster.subcity.name,
        "is_active": office.is_active,
    }


def _clean_name(raw) -> str:
    return str(raw or "").strip()[:120]


def _next_office_code(tenant_id: int) -> str:
    used = set(Office.objects.filter(tenant_id=tenant_id).values_list("code", flat=True))
    index = len(used) + 1
    while f"OFF{index:02d}" in used:
        index += 1
    return f"OFF{index:02d}"


def _clean_code(raw, fallback: str = "") -> str:
    code = "".join(ch for ch in str(raw or "").upper() if ch.isalnum())[:32]
    return code or fallback


def _next_subcity_code(tenant_id: int) -> str:
    used = set(SubCity.objects.filter(tenant_id=tenant_id).values_list("code", flat=True))
    index = len(used) + 1
    while f"SUB{index:02d}" in used:
        index += 1
    return f"SUB{index:02d}"


def _deny(message: str = "You cannot change the organization structure.") -> Response:
    return Response({"detail": message}, status=403)


def _manages_all_subcities(user) -> bool:
    """True for a super administrator or a role holding SUBCITY.MANAGE_ALL."""

    return bool(user.is_superuser or has_capability(user, "SUBCITY", "MANAGE_ALL"))


def _may_edit_subcity(request, subcity: SubCity) -> bool:
    """Renaming your own container is an everyday admin task; reaching into
    another one needs the tenant-wide SUBCITY.MANAGE_ALL capability."""

    if _manages_all_subcities(request.user):
        return True
    if not has_capability(request.user, "ROLE_PERMISSION", "CREATE", "UPDATE", "DELETE"):
        return False
    return user_subcity_id(request.user) == subcity.id


class SubCityListView(APIView):
    """List the sub-city containers, or onboard a new one.

    Onboarding is a tenant-wide act: it needs SUBCITY.MANAGE_ALL (or a super
    administrator), because a sub-city is the paid unit, not an everyday edit.
    """

    def get(self, request):
        rows = (
            scope_subcities(request.user)
            .annotate(
                cluster_count=Count("clusters", distinct=True),
                office_count=Count("clusters__offices", distinct=True),
            )
            .order_by("sort_order", "name")
        )
        copy = translations_by_language("subcity")
        return Response({"count": rows.count(), "results": [subcity_payload(row, copy) for row in rows]})

    def post(self, request):
        if not _manages_all_subcities(request.user):
            return _deny("Creating a sub-city needs the 'Manage all sub-cities' permission.")
        name = _clean_name(request.data.get("name"))
        if not name:
            return Response({"detail": "A sub-city name is required.", "field": "name"}, status=400)
        if SubCity.objects.filter(tenant_id=request.user.tenant_id, name__iexact=name).exists():
            return Response({"detail": "A sub-city with that name already exists.", "field": "name"}, status=400)
        code = _clean_code(request.data.get("code"), _next_subcity_code(request.user.tenant_id))
        if SubCity.objects.filter(tenant_id=request.user.tenant_id, code=code).exists():
            return Response({"detail": f"Sub-city code {code} is already used.", "field": "code"}, status=400)
        color = str(request.data.get("color") or "blue")
        if color not in dict(SubCity.COLORS):
            color = "blue"
        last = SubCity.objects.filter(tenant_id=request.user.tenant_id).order_by("-sort_order").first()
        subcity = SubCity.objects.create(
            tenant=request.user.tenant,
            name=name,
            name_am=_clean_name(request.data.get("name_am")),
            code=code,
            color=color,
            sort_order=(last.sort_order + 1) if last else 0,
        )
        ensure_subcity_admin_role(request.user.tenant)
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="CREATE",
            entity_id=subcity.id,
            request=request,
            kind="subcity",
            after={"name": subcity.name, "code": subcity.code},
        )
        return Response(subcity_payload(subcity), status=201)


class SubCityDetailView(APIView):
    """Rename, recolor, reorder, activate or remove one sub-city."""

    def _get(self, request, subcity_id: int) -> SubCity | None:
        return SubCity.objects.filter(pk=subcity_id, tenant_id=request.user.tenant_id).first()

    def patch(self, request, subcity_id: int):
        subcity = self._get(request, subcity_id)
        if subcity is None:
            return Response({"detail": "Sub-city not found."}, status=404)
        if not _may_edit_subcity(request, subcity):
            return _deny("You can only change your own sub-city. Ask for the 'Manage all sub-cities' permission.")

        before = {"name": subcity.name, "name_am": subcity.name_am, "is_active": subcity.is_active}
        if "name" in request.data:
            name = _clean_name(request.data.get("name"))
            if not name:
                return Response({"detail": "A sub-city name is required.", "field": "name"}, status=400)
            clash = (
                SubCity.objects.filter(tenant_id=request.user.tenant_id, name__iexact=name)
                .exclude(pk=subcity.id)
                .exists()
            )
            if clash:
                return Response({"detail": "A sub-city with that name already exists.", "field": "name"}, status=400)
            subcity.name = name
        if "name_am" in request.data:
            subcity.name_am = _clean_name(request.data.get("name_am"))
        if "code" in request.data:
            code = _clean_code(request.data.get("code"))
            if not code:
                return Response({"detail": "A sub-city code is required.", "field": "code"}, status=400)
            clash = (
                SubCity.objects.filter(tenant_id=request.user.tenant_id, code=code).exclude(pk=subcity.id).exists()
            )
            if clash:
                return Response({"detail": f"Sub-city code {code} is already used.", "field": "code"}, status=400)
            subcity.code = code
        if "color" in request.data and request.data.get("color") in dict(SubCity.COLORS):
            subcity.color = request.data["color"]
        if "sort_order" in request.data:
            try:
                subcity.sort_order = max(0, int(request.data["sort_order"]))
            except (TypeError, ValueError):
                pass
        if "is_active" in request.data:
            subcity.is_active = bool(request.data.get("is_active"))
        subcity.save()

        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="UPDATE",
            entity_id=subcity.id,
            request=request,
            kind="subcity",
            before=before,
            after={"name": subcity.name, "name_am": subcity.name_am, "is_active": subcity.is_active},
        )
        return Response(subcity_payload(subcity))

    def delete(self, request, subcity_id: int):
        if not _manages_all_subcities(request.user):
            return _deny("Only a 'Manage all sub-cities' holder can remove a sub-city.")
        subcity = self._get(request, subcity_id)
        if subcity is None:
            return Response({"detail": "Sub-city not found."}, status=404)
        clusters = list(subcity.clusters.values_list("name", flat=True)[:5])
        if clusters:
            return Response(
                {"detail": "Move or remove its clusters first.", "clusters": clusters},
                status=400,
            )
        name = subcity.name
        try:
            with transaction.atomic():
                subcity.delete()
        except ProtectedError:
            return Response({"detail": "People still belong to this sub-city. Reassign them first."}, status=400)
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="DELETE",
            entity_id=subcity_id,
            request=request,
            kind="subcity",
            before={"name": name},
        )
        return Response({"deleted": subcity_id})


class ClusterListView(APIView):
    """List or create clusters inside the caller's tenant."""

    def get(self, request):
        if not (
            has_capability(request.user, "ORG_STRUCTURE", "VIEW", "CREATE", "UPDATE")
            or has_capability(request.user, "PLAN", "VIEW", "CREATE", "UPDATE")
            or has_capability(request.user, "WEEKLY_ACTUAL", "VIEW", "CREATE", "UPDATE")
        ):
            return _deny("You cannot see the organization structure.")
        clusters = scope_clusters(request.user).select_related("subcity").order_by("sort_order", "name")
        subcity_id = request.query_params.get("subcity")
        if subcity_id:
            clusters = clusters.filter(subcity_id=subcity_id)
        return Response({"count": clusters.count(), "results": [cluster_payload(item) for item in clusters]})

    def post(self, request):
        if not has_capability(request.user, "ORG_STRUCTURE", "CREATE"):
            return _deny()
        name = _clean_name(request.data.get("name"))
        if not name:
            return Response({"detail": "A cluster name is required.", "field": "name"}, status=400)

        # A cluster always lives inside one sub-city container. An account pinned
        # to a container may only plant clusters inside it, whatever id it sends;
        # a tenant-wide account picks the container, and falls back to the first
        # active one so the very first cluster of a fresh tenant has a home.
        pinned = user_subcity_id(request.user)
        subcity = None
        raw_subcity = request.data.get("subcity_id")
        if raw_subcity not in (None, ""):
            subcity = SubCity.objects.filter(pk=raw_subcity, tenant_id=request.user.tenant_id).first()
            if subcity is None:
                return Response({"detail": "That sub-city does not exist.", "field": "subcity_id"}, status=400)
            if pinned and subcity.id != pinned:
                return Response(
                    {"detail": "Your account works inside one sub-city; add its clusters there.", "field": "subcity_id"},
                    status=403,
                )
        if subcity is None and pinned:
            subcity = SubCity.objects.filter(pk=pinned, tenant_id=request.user.tenant_id).first()
        if subcity is None:
            subcity = (
                SubCity.objects.filter(tenant_id=request.user.tenant_id, is_active=True)
                .order_by("sort_order", "name")
                .first()
            )
        if subcity is None:
            return Response(
                {"detail": "Create a sub-city before adding clusters.", "field": "subcity_id"},
                status=400,
            )

        if Cluster.objects.filter(subcity=subcity, name__iexact=name).exists():
            return Response({"detail": "A cluster with that name already exists in this sub-city.", "field": "name"}, status=400)
        color = str(request.data.get("color") or "teal")
        if color not in dict(Cluster.COLORS):
            color = "teal"
        last = Cluster.objects.filter(subcity=subcity).order_by("-sort_order").first()
        cluster = Cluster.objects.create(
            tenant=request.user.tenant,
            subcity=subcity,
            name=name,
            name_am=_clean_name(request.data.get("name_am")),
            color=color,
            sort_order=(last.sort_order + 1) if last else 0,
        )
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="CREATE",
            entity_id=cluster.id,
            request=request,
            kind="cluster",
            after={"name": cluster.name, "color": cluster.color, "subcity": subcity.name},
        )
        return Response(cluster_payload(cluster), status=201)


class ClusterDetailView(APIView):
    """Rename, recolor, reorder or delete one cluster."""

    def _get(self, request, cluster_id: int) -> Cluster | None:
        cluster = (
            Cluster.objects.select_related("subcity")
            .filter(pk=cluster_id, tenant_id=request.user.tenant_id)
            .first()
        )
        if cluster is None:
            return None
        pinned = user_subcity_id(request.user)
        if pinned and cluster.subcity_id != pinned:
            return None
        return cluster

    def patch(self, request, cluster_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "UPDATE"):
            return _deny()
        cluster = self._get(request, cluster_id)
        if cluster is None:
            return Response({"detail": "Cluster not found."}, status=404)

        before = {"name": cluster.name, "name_am": cluster.name_am, "color": cluster.color, "subcity": cluster.subcity.name}
        target_subcity = cluster.subcity
        if "subcity_id" in request.data:
            target_subcity = SubCity.objects.filter(
                pk=request.data.get("subcity_id"), tenant_id=request.user.tenant_id
            ).first()
            if target_subcity is None:
                return Response({"detail": "That sub-city does not exist.", "field": "subcity_id"}, status=400)
            pinned = user_subcity_id(request.user)
            if pinned and target_subcity.id != pinned:
                return Response(
                    {"detail": "A cluster cannot leave your sub-city.", "field": "subcity_id"},
                    status=403,
                )
        if "name" in request.data:
            name = _clean_name(request.data.get("name"))
            if not name:
                return Response({"detail": "A cluster name is required.", "field": "name"}, status=400)
            clash = (
                Cluster.objects.filter(subcity=target_subcity, name__iexact=name)
                .exclude(pk=cluster.id)
                .exists()
            )
            if clash:
                return Response({"detail": "A cluster with that name already exists in this sub-city.", "field": "name"}, status=400)
            cluster.name = name
        cluster.subcity = target_subcity
        if "name_am" in request.data:
            cluster.name_am = _clean_name(request.data.get("name_am"))
        if "color" in request.data and request.data.get("color") in dict(Cluster.COLORS):
            cluster.color = request.data["color"]
        if "sort_order" in request.data:
            try:
                cluster.sort_order = max(0, int(request.data["sort_order"]))
            except (TypeError, ValueError):
                pass
        cluster.save()

        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="UPDATE",
            entity_id=cluster.id,
            request=request,
            kind="cluster",
            before=before,
            after={"name": cluster.name, "name_am": cluster.name_am, "color": cluster.color, "subcity": cluster.subcity.name},
        )
        return Response(cluster_payload(cluster))

    def delete(self, request, cluster_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "DELETE"):
            return _deny()
        cluster = self._get(request, cluster_id)
        if cluster is None:
            return Response({"detail": "Cluster not found."}, status=404)
        offices = list(cluster.offices.values_list("name", flat=True)[:5])
        if offices:
            return Response(
                {
                    "detail": "Move or remove its offices first.",
                    "offices": offices,
                },
                status=400,
            )
        name = cluster.name
        try:
            with transaction.atomic():
                cluster.delete()
        except ProtectedError:
            return Response({"detail": "Something still references this cluster."}, status=400)
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="DELETE",
            entity_id=cluster_id,
            request=request,
            kind="cluster",
            before={"name": name},
        )
        return Response({"deleted": cluster_id})


class OfficeListView(APIView):
    """List the offices the caller can see, or create a new one."""

    def get(self, request):
        if not (
            has_capability(request.user, "ORG_STRUCTURE", "VIEW", "CREATE", "UPDATE")
            or has_capability(request.user, "PLAN", "VIEW", "CREATE", "UPDATE")
            or has_capability(request.user, "WEEKLY_ACTUAL", "VIEW", "CREATE", "UPDATE")
        ):
            return _deny("You cannot see the organization structure.")
        queryset = scope_offices(request.user).select_related("cluster")
        cluster_id = request.query_params.get("cluster")
        if cluster_id:
            queryset = queryset.filter(cluster_id=cluster_id)
        return Response(
            {
                "count": queryset.count(),
                "results": [office_payload(office) for office in queryset.order_by("cluster__sort_order", "name")],
            }
        )

    def post(self, request):
        if not has_capability(request.user, "ORG_STRUCTURE", "CREATE"):
            return _deny()
        name = _clean_name(request.data.get("name"))
        if not name:
            return Response({"detail": "An office name is required.", "field": "name"}, status=400)
        cluster = Cluster.objects.filter(
            pk=request.data.get("cluster_id"), tenant_id=request.user.tenant_id
        ).first()
        if cluster is None:
            return Response({"detail": "Pick the cluster this office belongs to.", "field": "cluster_id"}, status=400)
        pinned = user_subcity_id(request.user)
        if pinned and cluster.subcity_id != pinned:
            return Response(
                {"detail": "That cluster belongs to another sub-city.", "field": "cluster_id"},
                status=403,
            )
        code = str(request.data.get("code") or "").strip().upper()[:32] or _next_office_code(request.user.tenant_id)
        if Office.objects.filter(tenant_id=request.user.tenant_id, code=code).exists():
            return Response({"detail": f"Office code {code} is already used.", "field": "code"}, status=400)
        office = Office.objects.create(
            tenant=request.user.tenant,
            cluster=cluster,
            code=code,
            name=name,
            name_am=_clean_name(request.data.get("name_am")),
        )

        # Auto-map existing distinct Woredas (or fixed Woreda 01..14 if none exist yet) to the new Office
        woreda_qs = Woreda.objects.filter(tenant_id=request.user.tenant_id, is_active=True)
        if cluster.subcity_id:
            woreda_qs = woreda_qs.filter(office__cluster__subcity_id=cluster.subcity_id)
        seen_names: set[str] = set()
        auto_woredas: list[Woreda] = []
        for template in woreda_qs.order_by("id"):
            key = (template.name or "").strip().lower()
            if not key or key in seen_names:
                continue
            seen_names.add(key)
            auto_woredas.append(
                Woreda(
                    tenant_id=request.user.tenant_id,
                    office=office,
                    name=template.name,
                    name_am=template.name_am,
                    code=template.code,
                    is_active=True,
                )
            )
        if not auto_woredas:
            auto_woredas = [
                Woreda(
                    tenant_id=request.user.tenant_id,
                    office=office,
                    name=f"Woreda {i:02d}",
                    name_am=f"ወረዳ {i:02d}",
                    code=f"W{i:02d}",
                    is_active=True,
                )
                for i in range(1, 15)
            ]
        if auto_woredas:
            Woreda.objects.bulk_create(auto_woredas)

        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="CREATE",
            entity_id=office.id,
            request=request,
            kind="office",
            after={
                "name": office.name,
                "code": office.code,
                "cluster": cluster.name,
                "auto_mapped_woredas": len(auto_woredas),
            },
        )
        return Response(office_payload(office), status=201)


class OfficeDetailView(APIView):
    """Rename, move between clusters, deactivate or delete one office."""

    def _get(self, request, office_id: int) -> Office | None:
        office = (
            Office.objects.select_related("cluster")
            .filter(pk=office_id, tenant_id=request.user.tenant_id)
            .first()
        )
        if office is None:
            return None
        pinned = user_subcity_id(request.user)
        if pinned and office.cluster.subcity_id != pinned:
            return None
        if not (can_touch_office(request.user, office.id) or request.user.is_superuser):
            return None
        return office

    def patch(self, request, office_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "UPDATE"):
            return _deny()
        office = self._get(request, office_id)
        if office is None:
            return Response({"detail": "Office not found."}, status=404)

        before = {"name": office.name, "name_am": office.name_am, "code": office.code, "cluster": office.cluster.name}
        if "name" in request.data:
            name = _clean_name(request.data.get("name"))
            if not name:
                return Response({"detail": "An office name is required.", "field": "name"}, status=400)
            office.name = name
        if "name_am" in request.data:
            office.name_am = _clean_name(request.data.get("name_am"))
        if "code" in request.data:
            code = str(request.data.get("code") or "").strip().upper()[:32]
            if not code:
                return Response({"detail": "An office code is required.", "field": "code"}, status=400)
            clash = (
                Office.objects.filter(tenant_id=request.user.tenant_id, code=code)
                .exclude(pk=office.id)
                .exists()
            )
            if clash:
                return Response({"detail": f"Office code {code} is already used.", "field": "code"}, status=400)
            office.code = code
        if "cluster_id" in request.data:
            cluster = Cluster.objects.filter(
                pk=request.data.get("cluster_id"), tenant_id=request.user.tenant_id
            ).first()
            if cluster is None:
                return Response({"detail": "That cluster does not exist.", "field": "cluster_id"}, status=400)
            office.cluster = cluster
        if "is_active" in request.data:
            office.is_active = bool(request.data.get("is_active"))
        office.save()

        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="UPDATE",
            entity_id=office.id,
            request=request,
            kind="office",
            before=before,
            after={
                "name": office.name,
                "name_am": office.name_am,
                "code": office.code,
                "cluster": office.cluster.name,
                "is_active": office.is_active,
            },
        )
        return Response(office_payload(office))

    def delete(self, request, office_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "DELETE"):
            return _deny()
        office = self._get(request, office_id)
        if office is None:
            return Response({"detail": "Office not found."}, status=404)

        goals = office.goals.count()
        force = str(request.query_params.get("force", "")).lower() in {"1", "true", "yes"}
        if goals and not force:
            return Response(
                {"detail": f"{office.name} still has {goals} goal(s). Retire it instead, or delete with force."},
                status=400,
            )
        name = office.name
        try:
            with transaction.atomic():
                office.delete()
        except ProtectedError:
            return Response(
                {"detail": "People or assignments still point at this office. Move them first."},
                status=400,
            )
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="DELETE",
            entity_id=office_id,
            request=request,
            kind="office",
            before={"name": name, "goals": goals},
        )
        return Response({"deleted": office_id})


def woreda_payload(woreda: Woreda) -> dict:
    return {
        "id": woreda.id,
        "name": woreda.name,
        "name_am": woreda.name_am,
        "code": woreda.code,
        "office_id": woreda.office_id,
        "office": woreda.office.name,
        "office_am": woreda.office.name_am,
        "cluster_id": woreda.office.cluster_id,
        "cluster": woreda.office.cluster.name,
        "is_active": woreda.is_active,
        "action_count": getattr(woreda, "action_count", woreda.actions.count()),
        "created_at": woreda.created_at.isoformat() if woreda.created_at else None,
        "updated_at": woreda.updated_at.isoformat() if woreda.updated_at else None,
    }


class WoredaListView(APIView):
    """List (with search, office filter & pagination) or create Woredas under an Office."""

    def get(self, request):
        if not (has_capability(request.user, "WOREDA", "VIEW") or has_capability(request.user, "ORG_STRUCTURE", "VIEW")):
            return _deny("You cannot view Woredas.")
        allowed_offices = scope_offices(request.user)
        queryset = (
            Woreda.objects.filter(tenant_id=request.user.tenant_id, office__in=allowed_offices)
            .select_related("office", "office__cluster")
            .annotate(action_count=Count("actions"))
        )
        office_id = (request.query_params.get("office") or "").strip()
        if office_id.isdigit():
            queryset = queryset.filter(office_id=int(office_id))
        cluster_id = (request.query_params.get("cluster") or "").strip()
        if cluster_id.isdigit():
            queryset = queryset.filter(office__cluster_id=int(cluster_id))
        search = (request.query_params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(name__icontains=search)
                | Q(name_am__icontains=search)
                | Q(code__icontains=search)
                | Q(office__name__icontains=search)
            )
        queryset = queryset.order_by("office__name", "name")
        rows, total, limit, offset = slice_page(request, queryset, default_limit=20)
        return Response(
            {
                "count": total,
                "limit": limit,
                "offset": offset,
                "results": [woreda_payload(w) for w in rows],
            }
        )

    def post(self, request):
        if not (has_capability(request.user, "WOREDA", "CREATE") or has_capability(request.user, "ORG_STRUCTURE", "CREATE")):
            return _deny("You cannot create Woredas.")
        name = str(request.data.get("name") or "").strip()[:120]
        name_am = str(request.data.get("name_am") or "").strip()[:120]
        code = str(request.data.get("code") or "").strip().upper()[:32]
        office_id = request.data.get("office_id")
        if not name:
            return Response({"detail": "A Woreda needs a name.", "field": "name"}, status=400)
        allowed_offices = scope_offices(request.user).select_related("cluster")
        if office_id:
            office = allowed_offices.filter(pk=int(office_id)).first()
            if office is None:
                return Response({"detail": "Office not found or outside your scope.", "field": "office_id"}, status=404)
        else:
            office = allowed_offices.order_by("id").first()
            if office is None:
                return Response({"detail": "Create an Office before adding Woredas.", "field": "office_id"}, status=400)

        if Woreda.objects.filter(office=office, name__iexact=name).exists():
            return Response(
                {"detail": f"Woreda '{name}' already exists under {office.name}.", "field": "name"},
                status=400,
            )
        is_active = bool(request.data.get("is_active", True))
        propagate_all = (
            bool(request.data.get("propagate_all"))
            if "propagate_all" in request.data
            else (not bool(office_id))
        )
        woreda = Woreda.objects.create(
            tenant_id=request.user.tenant_id,
            office=office,
            name=name,
            name_am=name_am,
            code=code,
            is_active=is_active,
        )
        propagated_count = 0
        if propagate_all:
            sibling_offices = allowed_offices.exclude(pk=office.pk)
            if office.cluster.subcity_id:
                sibling_offices = sibling_offices.filter(cluster__subcity_id=office.cluster.subcity_id)
            existing_office_ids = set(
                Woreda.objects.filter(tenant_id=request.user.tenant_id, name__iexact=name).values_list("office_id", flat=True)
            )
            extra_woredas = [
                Woreda(
                    tenant_id=request.user.tenant_id,
                    office=sib,
                    name=name,
                    name_am=name_am,
                    code=code,
                    is_active=is_active,
                )
                for sib in sibling_offices
                if sib.id not in existing_office_ids
            ]
            if extra_woredas:
                Woreda.objects.bulk_create(extra_woredas)
                propagated_count = len(extra_woredas)

        record(
            user=request.user,
            resource="WOREDA",
            action="CREATE",
            entity_id=woreda.id,
            request=request,
            kind="woreda",
            after={**woreda_payload(woreda), "propagated_offices": propagated_count},
        )
        return Response(woreda_payload(woreda), status=201)


class WoredaDetailView(APIView):
    """Retrieve, update or delete a single Woreda."""

    def _get(self, request, woreda_id: int) -> Woreda | None:
        return (
            Woreda.objects.filter(
                pk=woreda_id,
                tenant_id=request.user.tenant_id,
                office__in=scope_offices(request.user),
            )
            .select_related("office", "office__cluster")
            .annotate(action_count=Count("actions"))
            .first()
        )

    def get(self, request, woreda_id: int):
        if not (has_capability(request.user, "WOREDA", "VIEW") or has_capability(request.user, "ORG_STRUCTURE", "VIEW")):
            return _deny("You cannot view Woredas.")
        woreda = self._get(request, woreda_id)
        if woreda is None:
            return Response({"detail": "Woreda not found."}, status=404)
        return Response(woreda_payload(woreda))

    def patch(self, request, woreda_id: int):
        if not (has_capability(request.user, "WOREDA", "UPDATE") or has_capability(request.user, "ORG_STRUCTURE", "UPDATE")):
            return _deny("You cannot update Woredas.")
        woreda = self._get(request, woreda_id)
        if woreda is None:
            return Response({"detail": "Woreda not found."}, status=404)
        before = woreda_payload(woreda)
        old_name = woreda.name
        old_code = woreda.code
        new_office = woreda.office
        if "office_id" in request.data and request.data.get("office_id"):
            candidate = scope_offices(request.user).filter(pk=int(request.data["office_id"])).select_related("cluster").first()
            if candidate is None:
                return Response({"detail": "Office not found or outside your scope.", "field": "office_id"}, status=404)
            new_office = candidate
        new_name = str(request.data.get("name", woreda.name) or "").strip()[:120]
        if not new_name:
            return Response({"detail": "A Woreda needs a name.", "field": "name"}, status=400)
        if Woreda.objects.filter(office=new_office, name__iexact=new_name).exclude(pk=woreda.pk).exists():
            return Response(
                {"detail": f"Woreda '{new_name}' already exists under {new_office.name}.", "field": "name"},
                status=400,
            )
        woreda.office = new_office
        woreda.name = new_name
        if "name_am" in request.data:
            woreda.name_am = str(request.data.get("name_am") or "").strip()[:120]
        if "code" in request.data:
            woreda.code = str(request.data.get("code") or "").strip().upper()[:32]
        if "is_active" in request.data:
            woreda.is_active = bool(request.data.get("is_active"))
        woreda.save()

        propagate_all = request.data.get("propagate_all", True)
        if propagate_all:
            sibling_qs = Woreda.objects.filter(
                tenant_id=request.user.tenant_id,
                office__in=scope_offices(request.user),
            ).exclude(pk=woreda.pk)
            if new_office.cluster.subcity_id:
                sibling_qs = sibling_qs.filter(office__cluster__subcity_id=new_office.cluster.subcity_id)
            match_q = Q(name__iexact=old_name)
            if old_code:
                match_q |= Q(code__iexact=old_code)
            for sib in sibling_qs.filter(match_q):
                if (
                    new_name.lower() != sib.name.lower()
                    and Woreda.objects.filter(office=sib.office, name__iexact=new_name).exclude(pk=sib.pk).exists()
                ):
                    continue
                sib.name = new_name
                if "name_am" in request.data:
                    sib.name_am = woreda.name_am
                if "code" in request.data:
                    sib.code = woreda.code
                if "is_active" in request.data:
                    sib.is_active = woreda.is_active
                sib.save()

        record(
            user=request.user,
            resource="WOREDA",
            action="UPDATE",
            entity_id=woreda.id,
            request=request,
            kind="woreda",
            before=before,
            after=woreda_payload(woreda),
        )
        return Response(woreda_payload(woreda))

    def delete(self, request, woreda_id: int):
        if not (has_capability(request.user, "WOREDA", "DELETE") or has_capability(request.user, "ORG_STRUCTURE", "DELETE")):
            return _deny("You cannot delete Woredas.")
        woreda = self._get(request, woreda_id)
        if woreda is None:
            return Response({"detail": "Woreda not found."}, status=404)
        linked = woreda.actions.count()
        if linked > 0:
            return Response(
                {"detail": f"{woreda.name} has {linked} linked plan/execution action(s) and cannot be deleted."},
                status=400,
            )
        before = woreda_payload(woreda)
        woreda.delete()
        record(
            user=request.user,
            resource="WOREDA",
            action="DELETE",
            entity_id=woreda_id,
            request=request,
            kind="woreda",
            before=before,
        )
        return Response({"deleted": woreda_id})


class WoredaBatchCreateView(APIView):
    """Create multiple Woredas under a single Office atomically."""

    def post(self, request):
        if not (has_capability(request.user, "WOREDA", "CREATE") or has_capability(request.user, "ORG_STRUCTURE", "CREATE")):
            return _deny("You cannot create Woredas.")
        office_id = request.data.get("office_id")
        if not office_id:
            return Response({"detail": "Select an office for these Woredas.", "field": "office_id"}, status=400)
        office = scope_offices(request.user).filter(pk=int(office_id)).select_related("cluster").first()
        if office is None:
            return Response({"detail": "Office not found or outside your scope.", "field": "office_id"}, status=404)

        raw_items = request.data.get("items")
        if not raw_items and request.data.get("names"):
            raw_items = [{"name": n} for n in (request.data.get("names") or [])]
        if not isinstance(raw_items, list) or not raw_items:
            return Response({"detail": "Provide at least one Woreda to create.", "field": "items"}, status=400)

        existing_names = {
            n.strip().lower()
            for n in Woreda.objects.filter(office=office).values_list("name", flat=True)
        }
        seen_batch: set[str] = set()
        to_create: list[Woreda] = []
        for idx, raw in enumerate(raw_items, start=1):
            if isinstance(raw, str):
                name, name_am, code = raw.strip()[:120], "", ""
            elif isinstance(raw, dict):
                name = str(raw.get("name") or "").strip()[:120]
                name_am = str(raw.get("name_am") or "").strip()[:120]
                code = str(raw.get("code") or "").strip().upper()[:32]
            else:
                continue
            if not name:
                return Response({"detail": f"Row {idx}: Woreda name is required."}, status=400)
            key = name.lower()
            if key in existing_names:
                return Response(
                    {"detail": f"Woreda '{name}' already exists under {office.name}.", "field": "items"},
                    status=400,
                )
            if key in seen_batch:
                return Response(
                    {"detail": f"Duplicate Woreda '{name}' in batch.", "field": "items"},
                    status=400,
                )
            seen_batch.add(key)
            to_create.append(
                Woreda(
                    tenant_id=request.user.tenant_id,
                    office=office,
                    name=name,
                    name_am=name_am,
                    code=code,
                    is_active=True,
                )
            )

        if not to_create:
            return Response({"detail": "No valid Woredas provided.", "field": "items"}, status=400)

        with transaction.atomic():
            created = Woreda.objects.bulk_create(to_create)
        record(
            user=request.user,
            resource="WOREDA",
            action="CREATE",
            entity_id=f"batch:{office.id}",
            request=request,
            kind="woreda_batch",
            after={"office": office.name, "count": len(created), "names": [w.name for w in created]},
        )
        return Response({"created": len(created), "results": [woreda_payload(w) for w in created]}, status=201)


class WoredaMappingSyncView(APIView):
    """Map or unmap fixed/selected Woredas (e.g. W01..W14) to an Office."""

    def post(self, request):
        if not (has_capability(request.user, "WOREDA", "UPDATE") or has_capability(request.user, "ORG_STRUCTURE", "UPDATE")):
            return _deny("You cannot update Woreda mappings.")
        office_id = request.data.get("office_id")
        if not office_id:
            return Response({"detail": "Select an office.", "field": "office_id"}, status=400)
        office = scope_offices(request.user).filter(pk=int(office_id)).select_related("cluster").first()
        if office is None:
            return Response({"detail": "Office not found or outside your scope.", "field": "office_id"}, status=404)

        raw_codes = request.data.get("codes")
        if not isinstance(raw_codes, list):
            return Response({"detail": "Provide a list of Woreda codes.", "field": "codes"}, status=400)

        wanted_codes = {str(c).strip().upper()[:32] for c in raw_codes if str(c).strip()}
        with transaction.atomic():
            existing = list(Woreda.objects.filter(office=office, tenant_id=request.user.tenant_id))
            by_code = {(w.code or "").strip().upper(): w for w in existing if w.code}
            by_name = {(w.name or "").strip().lower(): w for w in existing}

            for w in existing:
                w_code = (w.code or "").strip().upper()
                should_be_active = w_code in wanted_codes
                if w.is_active != should_be_active:
                    w.is_active = should_be_active
                    w.save(update_fields=["is_active"])

            for code_str in sorted(wanted_codes):
                tmpl = (
                    Woreda.objects.filter(tenant_id=request.user.tenant_id, code__iexact=code_str)
                    .order_by("id")
                    .first()
                )
                num_part = "".join(ch for ch in code_str if ch.isdigit())
                idx_num = int(num_part) if num_part else None
                w_name = tmpl.name if tmpl else (f"Woreda {idx_num:02d}" if idx_num is not None else code_str)
                w_am = tmpl.name_am if tmpl else (f"ወረዳ {idx_num:02d}" if idx_num is not None else code_str)
                existing_obj = by_code.get(code_str) or by_name.get(w_name.lower())
                if existing_obj is None:
                    Woreda.objects.create(
                        tenant_id=request.user.tenant_id,
                        office=office,
                        name=w_name,
                        name_am=w_am,
                        code=code_str,
                        is_active=True,
                    )
                elif not existing_obj.is_active:
                    existing_obj.is_active = True
                    existing_obj.save(update_fields=["is_active"])

        active_woredas = list(
            Woreda.objects.filter(office=office, tenant_id=request.user.tenant_id, is_active=True)
            .select_related("office__cluster")
            .order_by("name")
        )
        return Response(
            {
                "office_id": office.id,
                "count": len(active_woredas),
                "results": [woreda_payload(w) for w in active_woredas],
            },
            status=200,
        )
