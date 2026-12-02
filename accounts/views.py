"""Authentication, session bootstrap and role administration endpoints."""

import math
import os
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import authenticate
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from config.pagination import slice_page
from organization.models import Office, SubCity, Woreda
from planning.models import MeasurementUnit
from planning.services import current_quarter, week_state

from .audit import changed, record
from .i18n import default_language, interface_copy, language_payload, save_translation, translations_by_language
from .models import (
    AuditLog,
    Language,
    PermissionRule,
    Role,
    RoleAssignment,
    Translation,
    UiString,
    User,
    UserSession,
)
from .scoping import (
    GLOBAL_SCOPES,
    best_scope,
    capability_scopes,
    capabilities,
    has_capability,
    office_scope,
    role_manage_block,
    scope_clusters,
    scope_offices,
    scope_subcities,
    user_subcity_id,
    visible_roles,
)
from .serializers import permission_catalog, user_payload


def _minutes_left(when) -> int:
    """Whole minutes until `when`, rounded up so a caller never reads zero."""

    if when is None:
        return 0
    return max(1, math.ceil((when - timezone.now()).total_seconds() / 60))


class LoginView(APIView):
    """Sign in, counting the rejected passwords.

    Every wrong password counts against the account. At the limit the account
    locks for a while, and no password opens it until the wait runs out or an
    administrator holding ROLE_PERMISSION.UNLOCK clears it. The response says
    which of the two happened, and how many attempts are left, so the sign-in
    screen can tell the truth instead of repeating "check the credentials".
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        username = str(request.data.get("username", "")).strip()
        password = str(request.data.get("password", ""))
        known = User.objects.filter(username__iexact=username).first() if username else None

        # A running lock rejects every password, the right one included: the
        # whole point of the wait is that guessing stops working.
        if known is not None and known.is_locked:
            retry_after = _minutes_left(known.locked_until)
            record(
                tenant_id=known.tenant_id,
                resource="SESSION",
                action="LOGIN_LOCKED",
                request=request,
                username=username,
                retry_after=retry_after,
            )
            return Response(
                {
                    "detail": "Too many wrong passwords. This account is locked; an administrator has to unlock it.",
                    "locked": True,
                    "retry_after": retry_after,
                },
                status=status.HTTP_423_LOCKED,
            )

        # A lock that has run out leaves its counter behind: the next round of
        # attempts starts from zero, so one slip does not re-lock the account.
        if known is not None and known.locked_until is not None:
            known.failed_attempts = 0
            known.locked_until = None
            known.save(update_fields=["failed_attempts", "locked_until"])

        user = authenticate(request, username=username, password=password)
        if user is None or not user.is_active:
            attempts_left = None
            locked = False
            # A disabled account cannot sign in anyway, so it is never counted
            # into a lock that would need clearing before the account is useful.
            if known is not None and known.is_active:
                limit = max(1, int(settings.LOGIN_MAX_ATTEMPTS))
                known.failed_attempts += 1
                if known.failed_attempts >= limit:
                    known.locked_until = timezone.now() + timedelta(minutes=int(settings.LOGIN_LOCK_MINUTES))
                    locked = True
                known.save(update_fields=["failed_attempts", "locked_until"])
                attempts_left = max(0, limit - known.failed_attempts)

            record(
                tenant_id=known.tenant_id if known else None,
                resource="SESSION",
                action="LOGIN_FAILED",
                request=request,
                username=username,
                attempts_left=attempts_left,
                locked=locked,
            )

            if locked:
                return Response(
                    {
                        "detail": "Too many wrong passwords. This account is locked; an administrator has to unlock it.",
                        "locked": True,
                        "retry_after": int(settings.LOGIN_LOCK_MINUTES),
                    },
                    status=status.HTTP_423_LOCKED,
                )

            detail = "Check the username and password and try again."
            if attempts_left is not None:
                detail = f"{detail} {attempts_left} attempt{'' if attempts_left == 1 else 's'} left before the account locks."
            return Response(
                {"detail": detail, "locked": False, "attempts_left": attempts_left},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if user.failed_attempts or user.locked_until is not None:
            user.failed_attempts = 0
            user.locked_until = None
            user.save(update_fields=["failed_attempts", "locked_until"])

        # Three-layer authentication session:
        # Layer 1: Short-lived access token (15 minutes)
        # Layer 2: Inactivity timeout (15 min for admin/role-management, 30 min standard)
        # Layer 3: Absolute workday timeout (8-12 hours, default 10 hours)
        is_admin = (
            user.is_superuser
            or has_capability(user, "ROLE_PERMISSION", "VIEW", "UPDATE", "CREATE")
            or has_capability(user, "SUBCITY", "VIEW", "UPDATE", "CREATE")
            or has_capability(user, "ORG_STRUCTURE", "VIEW", "UPDATE", "CREATE")
        )
        idle_timeout_minutes = 15 if is_admin else 30
        workday_hours = max(8, min(12, int(os.getenv("SESSION_WORKDAY_HOURS", "10"))))

        now = timezone.now()
        access_token = secrets.token_urlsafe(48)
        refresh_token = secrets.token_urlsafe(48)
        access_expires_at = now + timedelta(minutes=15)
        session_expires_at = now + timedelta(hours=workday_hours)

        session = UserSession.objects.create(
            user=user,
            access_token=access_token,
            access_token_expires_at=access_expires_at,
            refresh_token=refresh_token,
            refresh_token_expires_at=session_expires_at,
            session_expires_at=session_expires_at,
            idle_timeout_minutes=idle_timeout_minutes,
            last_activity_at=now,
            ip_address=request.META.get("REMOTE_ADDR"),
            user_agent=str(request.META.get("HTTP_USER_AGENT", ""))[:255],
        )

        record(user=user, resource="SESSION", action="LOGIN", request=request, username=user.username)

        response = Response({
            "token": access_token,
            "access_token": access_token,
            "expires_in": 15 * 60,
            "idle_timeout_minutes": idle_timeout_minutes,
            "session_expires_at": session_expires_at.isoformat(),
            "user": user_payload(user),
        })

        # Set HttpOnly refresh cookie for silent token renewal
        response.set_cookie(
            key="planpulse_refresh",
            value=refresh_token,
            max_age=workday_hours * 3600,
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
            path="/api/auth/",
        )
        return response


class RefreshTokenView(APIView):
    """Silent access token renewal via HttpOnly refresh cookie with absolute workday timeout enforcement."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        refresh_token = (
            request.COOKIES.get("planpulse_refresh")
            or request.COOKIES.get("refresh_token")
            or request.data.get("refresh_token")
        )
        if not refresh_token:
            return Response(
                {"detail": "No refresh token provided. Sign in again.", "code": "NO_REFRESH_TOKEN"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        session = (
            UserSession.objects.filter(refresh_token=refresh_token, is_revoked=False)
            .select_related("user")
            .first()
        )
        if session is None:
            response = Response(
                {"detail": "Session not found or has been revoked. Sign in again.", "code": "SESSION_REVOKED"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            response.delete_cookie("planpulse_refresh", path="/api/auth/")
            return response

        # Layer 3: Enforce absolute workday timeout. Even if user stays active, reject once passed.
        if session.is_workday_expired or timezone.now() >= session.refresh_token_expires_at:
            session.is_revoked = True
            session.save(update_fields=["is_revoked"])
            record(user=session.user, resource="SESSION", action="WORKDAY_EXPIRED", request=request)
            response = Response(
                {
                    "detail": "Absolute workday session expired (limit reached). Please sign in again.",
                    "code": "WORKDAY_TIMEOUT_EXPIRED",
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )
            response.delete_cookie("planpulse_refresh", path="/api/auth/")
            return response

        if session.is_idle_expired:
            session.is_revoked = True
            session.save(update_fields=["is_revoked"])
            response = Response(
                {"detail": "Your session expired after inactivity. Please sign in again.", "code": "IDLE_TIMEOUT_EXPIRED"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            response.delete_cookie("planpulse_refresh", path="/api/auth/")
            return response

        if not session.user.is_active:
            session.is_revoked = True
            session.save(update_fields=["is_revoked"])
            response = Response(
                {"detail": "User account is disabled.", "code": "USER_DISABLED"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
            response.delete_cookie("planpulse_refresh", path="/api/auth/")
            return response

        # Issue new short-lived access token (15 min)
        session.rotate_access_token(lifetime_minutes=15)
        session.save(update_fields=["access_token", "access_token_expires_at"])

        record(user=session.user, resource="SESSION", action="TOKEN_REFRESH", request=request)

        response = Response({
            "token": session.access_token,
            "access_token": session.access_token,
            "expires_in": 15 * 60,
            "idle_timeout_minutes": session.idle_timeout_minutes,
            "session_expires_at": session.session_expires_at.isoformat(),
            "user": user_payload(session.user),
        })
        return response


class LogoutView(APIView):
    """Revoke session, clear refresh cookie, and clean up server-side auth records."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        refresh_token = (
            request.COOKIES.get("planpulse_refresh")
            or request.COOKIES.get("refresh_token")
            or request.data.get("refresh_token")
        )

        if refresh_token:
            session = UserSession.objects.filter(refresh_token=refresh_token).select_related("user").first()
            if session:
                record(user=session.user, resource="SESSION", action="LOGOUT", request=request)
                session.is_revoked = True
                session.save(update_fields=["is_revoked"])
                Token.objects.filter(user=session.user).delete()

        response = Response({"detail": "Signed out."})
        response.delete_cookie("planpulse_refresh", path="/api/auth/")
        response.delete_cookie("refresh_token", path="/api/auth/")
        return response


class ActivityView(APIView):
    """Record user-driven activity; API requests and refreshes do not count."""

    def post(self, request):
        session = request.auth
        if not isinstance(session, UserSession):
            return Response(
                {"detail": "A session access token is required.", "code": "SESSION_REQUIRED"},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        session.last_activity_at = timezone.now()
        session.save(update_fields=["last_activity_at"])
        return Response({"detail": "Activity recorded."})


class MeView(APIView):
    def get(self, request):
        return Response(user_payload(request.user))


class BootstrapView(APIView):
    """Everything the workspace shell needs in one round trip."""

    def get(self, request):
        user = request.user
        quarter = current_quarter(user.tenant_id)
        if quarter is None:
            return Response({"detail": "No active quarter for this tenant."}, status=404)

        weeks = list(quarter.weeks.select_related("month").order_by("sequence"))
        offices = list(scope_offices(user).select_related("cluster"))
        clusters = list(scope_clusters(user).select_related("subcity").order_by("sort_order", "name"))
        subcities = list(scope_subcities(user).order_by("sort_order", "name"))

        # The super-administrator role is not part of anybody else's picture, so
        # it never travels in the shell either.
        roles = visible_roles(user)
        if not has_capability(user, "ROLE_PERMISSION", "VIEW"):
            roles = roles.filter(assignments__user=user).distinct()

        # Data translations ship with the shell so a language switch never waits
        # on another round trip.
        cluster_copy = translations_by_language("cluster")
        subcity_copy = translations_by_language("subcity")
        office_copy = translations_by_language("office")
        role_copy = translations_by_language("role")
        month_copy = translations_by_language("month")
        unit_copy = translations_by_language("unit")

        return Response(
            {
                "tenant": {
                    "id": user.tenant_id,
                    "name": user.tenant.name if user.tenant else "",
                    "locale": user.tenant.locale if user.tenant else "en",
                    "timezone": user.tenant.timezone if user.tenant else "Africa/Addis_Ababa",
                },
                "user": user_payload(user),
                "capabilities": capability_scopes(user),
                "read_scope": capabilities(user),
                "fiscal_year": {
                    "id": quarter.fiscal_year_id,
                    "label": quarter.fiscal_year.label,
                    "year": quarter.fiscal_year.year,
                    "start_date": quarter.fiscal_year.start_date.isoformat(),
                    "end_date": quarter.fiscal_year.end_date.isoformat(),
                },
                "quarter": {
                    "id": quarter.id,
                    "label": quarter.label,
                    "cycle_label": quarter.cycle_label,
                    "sequence": quarter.sequence,
                    "start_date": quarter.start_date.isoformat(),
                    "end_date": quarter.end_date.isoformat(),
                    "weeks": len(weeks),
                },
                "months": [
                    {
                        "id": month.id,
                        "name": month.name,
                        "name_am": month.name_am,
                        "sequence": month.sequence,
                        "translations": month_copy.get(month.id, {}),
                    }
                    for month in quarter.months.order_by("sequence")
                ],
                "weeks": [
                    {
                        "id": week.id,
                        "sequence": week.sequence,
                        "month_id": week.month_id,
                        "month": week.month.name,
                        "month_am": week.month.name_am,
                        "month_translations": month_copy.get(week.month_id, {}),
                        "month_week": week.month_week,
                        "starts_on": week.starts_on.isoformat(),
                        "ends_on": week.ends_on.isoformat(),
                        "deadline": week.deadline.isoformat() if week.deadline else None,
                        "state": week_state(week),
                        "is_closed": week_state(week) != "open",
                        "is_locked": week.is_locked,
                    }
                    for week in weeks
                ],
                "clusters": [
                    {
                        "id": cluster.id,
                        "name": cluster.name,
                        "name_am": cluster.name_am,
                        "color": cluster.color,
                        "subcity_id": cluster.subcity_id,
                        "subcity": cluster.subcity.name,
                        "translations": cluster_copy.get(cluster.id, {}),
                    }
                    for cluster in clusters
                ],
                "subcities": [
                    {
                        "id": subcity.id,
                        "name": subcity.name,
                        "name_am": subcity.name_am,
                        "code": subcity.code,
                        "color": subcity.color,
                        "is_active": subcity.is_active,
                        "cluster_count": sum(1 for cluster in clusters if cluster.subcity_id == subcity.id),
                        "translations": subcity_copy.get(subcity.id, {}),
                    }
                    for subcity in subcities
                ],
                "offices": [
                    {
                        "id": office.id,
                        "name": office.name,
                        "name_am": office.name_am,
                        "code": office.code,
                        "cluster_id": office.cluster_id,
                        "subcity_id": office.cluster.subcity_id,
                        "translations": office_copy.get(office.id, {}),
                    }
                    for office in offices
                ],
                "woredas": [
                    {
                        "id": woreda.id,
                        "name": woreda.name,
                        "name_am": woreda.name_am,
                        "code": woreda.code,
                        "office_id": woreda.office_id,
                        "office": woreda.office.name,
                        "cluster_id": woreda.office.cluster_id,
                    }
                    for woreda in Woreda.objects.filter(
                        tenant_id=user.tenant_id,
                        is_active=True,
                        office__in=offices,
                    ).select_related("office")
                ],
                "units": [
                    {
                        "id": unit.id,
                        "code": unit.code,
                        "label": unit.label,
                        "symbol": unit.symbol,
                        "aggregation": unit.aggregation,
                        "translations": unit_copy.get(unit.id, {}),
                    }
                    for unit in MeasurementUnit.objects.all()
                ],
                "roles": [
                    {
                        "id": role.id,
                        "name": role.name,
                        "name_am": role.name_am,
                        "initials": role.initials,
                        "member_count": role.assignments.count(),
                        "is_superuser_role": role.is_superuser_role,
                        "translations": role_copy.get(role.id, {}),
                    }
                    for role in roles
                ],
                "permission_catalog": permission_catalog(),
                "languages": language_payload(),
                "default_language": default_language(),
                "ui": interface_copy(),
                "server_time": timezone.now().isoformat(),
            }
        )


def serialize_role(role, role_copy=None, viewer=None) -> dict:
    block = role_manage_block(viewer, role) if viewer is not None else None
    translations = (role_copy if role_copy is not None else translations_by_language("role")).get(role.id, {})
    return {
        "id": role.id,
        "name": role.name,
        "name_am": role.name_am,
        "initials": role.initials,
        "description": role.description,
        "is_system": role.is_system,
        "is_superuser_role": role.is_superuser_role,
        "member_count": role.assignments.count(),
        "translations": translations,
        # Ownership travels with the role so the screen can lock what the server
        # would refuse: your own role, and the ones somebody else authored.
        "created_by": (
            {
                "id": role.created_by.id,
                "username": role.created_by.username,
                "label": role.created_by.label,
            }
            if role.created_by
            else None
        ),
        "may_manage": block is None,
        "manage_block": block,
        "rules": [
            {"resource": rule.resource, "action": rule.action, "scope": rule.scope}
            for rule in role.rules.all()
        ],
    }


def _role_denial(block: str | None) -> Response:
    """Turn a lock reason into the 403 the caller deserves."""

    if block == "SELF_ROLE":
        return Response(
            {"detail": "You cannot change the role assigned to you. Ask another administrator."},
            status=403,
        )
    return Response({"detail": "You can only change roles you created."}, status=403)


# ---------------------------------------------------------------------------
# Audit snapshots
#
# The trail has to answer “what exactly was different” without a join. These
# helpers turn a row into the same small map twice — once before an edit and
# once after — so the screen can print the fields that moved side by side.
# Names, not ids: an audit row read a year later must still make sense.
# ---------------------------------------------------------------------------


def _access_lines(user) -> list[str]:
    """`Role · office · clusters`, one readable line per assignment."""

    rows = (
        RoleAssignment.objects.filter(user=user)
        .select_related("role", "office")
        .prefetch_related("clusters")
        .order_by("id")
    )
    return sorted(
        f"{row.role.name} · {row.office.name if row.office_id else 'all offices'} · "
        f"{', '.join(cluster.name for cluster in row.clusters.all()) or 'all clusters'}"
        for row in rows
    )


def _user_snapshot(user) -> dict:
    """The fields an administrator can move on a people card."""

    office = ""
    if user.office_id:
        office = Office.objects.filter(pk=user.office_id).values_list("name", flat=True).first() or ""
    subcity = ""
    if user.subcity_id:
        subcity = SubCity.objects.filter(pk=user.subcity_id).values_list("name", flat=True).first() or ""
    return {
        "username": user.username,
        "name": user.display_name,
        "email": user.email,
        "active": user.is_active,
        "office": office,
        "subcity": subcity,
        "access": _access_lines(user),
    }


def _role_snapshot(role) -> dict:
    """A role's editable fields plus how many rules it carries."""

    return {
        "name": role.name,
        "name_am": role.name_am,
        "initials": role.initials,
        "description": role.description,
        "rules": role.rules.count(),
    }


def _language_snapshot(language) -> dict:
    return {
        "code": language.code,
        "name": language.name,
        "native_name": language.native_name,
        "active": language.is_active,
        "default": language.is_default,
        "sort_order": language.sort_order,
    }


def serialize_user(user, viewer=None) -> dict:
    # The top role is invisible to everybody who does not hold the superuser flag:
    # naming it in a people row would describe the hierarchy it protects.
    hides_top_role = viewer is not None and not viewer.is_superuser
    return {
        "id": user.id,
        "username": user.username,
        "name": user.label,
        "initials": user.badge,
        "email": user.email,
        "is_active": user.is_active,
        "is_superuser": user.is_superuser,
        "subcity_id": user.subcity_id,
        "subcity": user.subcity.name if user.subcity else None,
        "office_id": user.office_id,
        "office": user.office.name if user.office else None,
        "assignments": [
            {
                "role_id": assignment.role_id,
                "role": assignment.role.name,
                "office_id": assignment.office_id,
                "cluster_ids": list(assignment.clusters.values_list("id", flat=True)),
            }
            for assignment in user.role_assignments.all()
            if not (hides_top_role and assignment.role.is_superuser_role)
        ],
        "last_login": user.last_login.isoformat() if user.last_login else None,
        # The wrong-password guard travels with the row so the people table can
        # show a lock and offer to clear it without a second request.
        "failed_attempts": user.failed_attempts,
        "locked_until": user.locked_until.isoformat() if user.locked_until else None,
        "is_locked": user.is_locked,
    }


class RoleListView(APIView):
    def get(self, request):
        if not has_capability(request.user, "ROLE_PERMISSION", "VIEW"):
            return Response({"detail": "You cannot view roles."}, status=403)
        from .scoping import ensure_subcity_admin_role

        ensure_subcity_admin_role(getattr(request.user, "tenant", None))
        roles = (
            visible_roles(request.user)
            .select_related("created_by")
            .prefetch_related("rules", "assignments")
        )
        role_copy = translations_by_language("role")
        return Response([serialize_role(role, role_copy, request.user) for role in roles])

    def post(self, request):
        if not has_capability(request.user, "ROLE_PERMISSION", "CREATE", "UPDATE"):
            return Response({"detail": "You cannot create roles."}, status=403)
        name = str(request.data.get("name", "")).strip()
        if not name:
            return Response({"detail": "Role name is required."}, status=400)
        if Role.objects.filter(tenant_id=request.user.tenant_id, name__iexact=name).exists():
            return Response({"detail": f"A role named '{name}' already exists."}, status=400)

        name_am = str(request.data.get("name_am", "")).strip()
        initials = str(request.data.get("initials", "")).strip().upper()
        if not initials:
            words = name.split()
            initials = "".join(w[0] for w in words[:2]).upper() or name[:2].upper()
        initials = initials[:4]
        description = str(request.data.get("description", "")).strip()

        rules = request.data.get("rules", [])
        valid_scopes = dict(PermissionRule.SCOPES)
        valid_resources = dict(PermissionRule.RESOURCES)
        valid_actions = dict(PermissionRule.ACTIONS)
        cleaned_rules = []
        for rule in rules:
            if (
                rule.get("resource") in valid_resources
                and rule.get("action") in valid_actions
                and rule.get("scope") in valid_scopes
            ):
                cleaned_rules.append(rule)

        with transaction.atomic():
            role = Role.objects.create(
                tenant_id=request.user.tenant_id,
                name=name,
                name_am=name_am,
                initials=initials,
                description=description,
                is_system=False,
                created_by=request.user,
            )
            if cleaned_rules:
                PermissionRule.objects.bulk_create(
                    [
                        PermissionRule(
                            role=role,
                            resource=r["resource"],
                            action=r["action"],
                            scope=r["scope"],
                        )
                        for r in cleaned_rules
                    ],
                    ignore_conflicts=True,
                )

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="CREATE",
            entity_id=role.id,
            request=request,
            kind="role",
            role=role.name,
            after=_role_snapshot(role),
        )
        if role.name_am:
            save_translation(request.user.tenant_id, "role", role.id, "name", "am", role.name_am)
        return Response(serialize_role(role, None, request.user), status=201)


class RoleDetailView(APIView):
    def get(self, request, role_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "VIEW"):
            return Response({"detail": "You cannot view roles."}, status=403)
        try:
            role = visible_roles(request.user).select_related("created_by").prefetch_related(
                "rules", "assignments"
            ).get(pk=role_id)
        except Role.DoesNotExist:
            return Response({"detail": "Role not found."}, status=404)
        return Response(serialize_role(role, None, request.user))

    def patch(self, request, role_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "UPDATE"):
            return Response({"detail": "You cannot change roles."}, status=403)
        try:
            role = visible_roles(request.user).select_related("created_by").prefetch_related(
                "rules", "assignments"
            ).get(pk=role_id)
        except Role.DoesNotExist:
            return Response({"detail": "Role not found."}, status=404)
        block = role_manage_block(request.user, role)
        if block:
            return _role_denial(block)

        before = _role_snapshot(role)

        if "name" in request.data:
            name = str(request.data["name"]).strip()
            if not name:
                return Response({"detail": "Role name cannot be empty."}, status=400)
            if (
                Role.objects.filter(tenant_id=request.user.tenant_id, name__iexact=name)
                .exclude(pk=role.id)
                .exists()
            ):
                return Response({"detail": f"Another role named '{name}' already exists."}, status=400)
            role.name = name

        if "name_am" in request.data:
            role.name_am = str(request.data["name_am"]).strip()
        if "initials" in request.data:
            role.initials = str(request.data["initials"]).strip().upper()[:4]
        if "description" in request.data:
            role.description = str(request.data["description"]).strip()

        role.save()
        if role.name_am:
            save_translation(request.user.tenant_id, "role", role.id, "name", "am", role.name_am)

        after = _role_snapshot(role)
        if changed(before, after):
            record(
                user=request.user,
                resource="ROLE_PERMISSION",
                action="UPDATE",
                entity_id=role.id,
                request=request,
                kind="role",
                role=role.name,
                before=before,
                after=after,
            )
        return Response(serialize_role(role, None, request.user))

    def delete(self, request, role_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "DELETE", "UPDATE"):
            return Response({"detail": "You cannot delete roles."}, status=403)
        try:
            role = visible_roles(request.user).select_related("created_by").prefetch_related(
                "assignments"
            ).get(pk=role_id)
        except Role.DoesNotExist:
            return Response({"detail": "Role not found."}, status=404)
        block = role_manage_block(request.user, role)
        if block:
            return _role_denial(block)

        if role.is_system:
            return Response({"detail": "System roles cannot be deleted."}, status=400)
        member_count = role.assignments.count()
        if member_count > 0:
            return Response(
                {
                    "detail": f"Cannot delete role '{role.name}' because {member_count} user(s) are assigned to it. Reassign them first."
                },
                status=400,
            )

        role_name = role.name
        before = {**_role_snapshot(role), "members": member_count}
        with transaction.atomic():
            role.rules.all().delete()
            role.delete()

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="DELETE",
            entity_id=role_id,
            request=request,
            kind="role",
            role=role_name,
            before=before,
        )
        return Response({"deleted": True, "id": role_id})


class RolePermissionsView(APIView):
    """Replace the full rule set of a role.

    The payload is a list of {resource, action, scope}; anything omitted is
    revoked. This keeps client state and database state identical after save.
    """

    def put(self, request, role_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "UPDATE"):
            return Response({"detail": "You cannot change permissions."}, status=403)
        try:
            role = visible_roles(request.user).select_related("created_by").get(pk=role_id)
        except Role.DoesNotExist:
            return Response({"detail": "Role not found."}, status=404)
        block = role_manage_block(request.user, role)
        if block:
            return _role_denial(block)

        rules = request.data.get("rules", [])
        valid_scopes = dict(PermissionRule.SCOPES)
        valid_resources = dict(PermissionRule.RESOURCES)
        valid_actions = dict(PermissionRule.ACTIONS)
        cleaned = []
        for rule in rules:
            if (
                rule.get("resource") not in valid_resources
                or rule.get("action") not in valid_actions
                or rule.get("scope") not in valid_scopes
            ):
                return Response({"detail": f"Invalid rule: {rule}"}, status=400)
            cleaned.append(
                PermissionRule(
                    role=role,
                    resource=rule["resource"],
                    action=rule["action"],
                    scope=rule["scope"],
                )
            )

        before = sorted(f"{rule.resource}.{rule.action}@{rule.scope}" for rule in role.rules.all())
        after = sorted(f"{rule.resource}.{rule.action}@{rule.scope}" for rule in cleaned)
        with transaction.atomic():
            role.rules.all().delete()
            PermissionRule.objects.bulk_create(cleaned, ignore_conflicts=True)

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="PERMISSION",
            entity_id=role.id,
            request=request,
            role=role.name,
            granted=len(after),
            added=[item for item in after if item not in before][:12],
            revoked=[item for item in before if item not in after][:12],
        )
        return Response({"saved": len(cleaned)})


def _scoped_users_queryset(caller):
    """Users visible to `caller`: tenant + sub-city + cluster scope when OWN_CLUSTER."""
    users = User.objects.filter(tenant_id=caller.tenant_id)
    pinned = user_subcity_id(caller)
    if pinned:
        users = users.filter(subcity_id=pinned)
    if not caller.is_superuser:
        role_scope = best_scope(caller, "ROLE_PERMISSION", "VIEW", "UPDATE", "ASSIGN", "CREATE", "DELETE", "UNLOCK")
        if role_scope not in GLOBAL_SCOPES:
            allowed_offices = scope_offices(caller)
            allowed_clusters = scope_clusters(caller)
            users = users.filter(
                Q(office__in=allowed_offices) | Q(role_assignments__clusters__in=allowed_clusters)
            ).filter(is_superuser=False)
    return users


class UserListView(APIView):
    """People in the workspace and the roles they hold (admin screen).

    The list is filtered and paged on the server so a tenant with hundreds of
    accounts never ships them all to the browser. The response carries
    ``count``/``limit``/``offset`` next to ``results``.
    """

    def get(self, request):
        if not has_capability(request.user, "ROLE_PERMISSION", "VIEW"):
            return Response({"detail": "You cannot view users."}, status=403)
        users = (
            _scoped_users_queryset(request.user)
            .select_related("office", "subcity")
            .prefetch_related("role_assignments__role", "role_assignments__clusters")
        )

        subcity = (request.query_params.get("subcity") or "").strip()
        if subcity.isdigit():
            users = users.filter(subcity_id=int(subcity))

        search = (request.query_params.get("search") or "").strip()
        if search:
            users = users.filter(
                Q(username__icontains=search)
                | Q(display_name__icontains=search)
                | Q(email__icontains=search)
                | Q(office__name__icontains=search)
                | Q(role_assignments__role__name__icontains=search)
            )

        role = (request.query_params.get("role") or "").strip()
        if role.isdigit():
            users = users.filter(role_assignments__role_id=int(role))

        office = (request.query_params.get("office") or "").strip()
        if office.isdigit():
            users = users.filter(office_id=int(office))

        state = (request.query_params.get("status") or "").upper()
        if state == "ACTIVE":
            users = users.filter(is_active=True)
        elif state == "INACTIVE":
            users = users.filter(is_active=False)

        users = users.order_by("display_name", "username").distinct()
        rows, total, limit, offset = slice_page(request, users, default_limit=None)
        return Response(
            {
                "count": total,
                "limit": limit,
                "offset": offset,
                "results": [serialize_user(user, request.user) for user in rows],
            }
        )

    def post(self, request):
        if not has_capability(request.user, "ROLE_PERMISSION", "CREATE", "ASSIGN", "UPDATE"):
            return Response({"detail": "You cannot create users."}, status=403)

        username = str(request.data.get("username", "")).strip().lower()
        if not username:
            return Response({"detail": "Username is required."}, status=400)
        if User.objects.filter(username=username).exists():
            return Response({"detail": f"Username '{username}' is already taken."}, status=400)

        password = str(request.data.get("password", "")).strip()
        if not password or len(password) < 4:
            return Response({"detail": "Password must be at least 4 characters long."}, status=400)

        display_name = str(request.data.get("name") or request.data.get("display_name") or username).strip()
        email = str(request.data.get("email", "")).strip()
        office_id = request.data.get("office_id")
        is_active = bool(request.data.get("is_active", True))

        if office_id is not None and office_id != "":
            office_id = int(office_id)
            if not scope_offices(request.user).filter(pk=office_id).exists():
                return Response({"detail": f"Office {office_id} is outside your scope."}, status=400)
        else:
            office_id = None
            if not request.user.is_superuser:
                role_scope = best_scope(request.user, "ROLE_PERMISSION", "CREATE", "ASSIGN", "UPDATE")
                if role_scope not in GLOBAL_SCOPES and not (request.data.get("cluster_ids") or []):
                    return Response(
                        {"detail": "Select an office or cluster within your scope.", "field": "office_id"},
                        status=400,
                    )

        # A pinned administrator seeds people into their own container only, so
        # a person can never be planted where the administrator cannot see them.
        caller_subcity = user_subcity_id(request.user)
        subcity_id = request.data.get("subcity_id")
        if caller_subcity:
            if subcity_id not in (None, "") and str(subcity_id) != str(caller_subcity):
                return Response(
                    {"detail": "You can only place people inside your own sub-city.", "field": "subcity_id"},
                    status=403,
                )
            subcity_id = caller_subcity
        elif subcity_id in (None, ""):
            if office_id:
                subcity_id = Office.objects.filter(pk=office_id).values_list("cluster__subcity_id", flat=True).first()
        elif not SubCity.objects.filter(pk=subcity_id, tenant_id=request.user.tenant_id).exists():
            return Response({"detail": f"Invalid sub-city: {subcity_id}."}, status=400)

        role_id = request.data.get("role_id")
        cluster_ids = request.data.get("cluster_ids") or []
        if role_id is not None and role_id != "":
            role_id = int(role_id)
            if not visible_roles(request.user).filter(pk=role_id).exists():
                return Response({"detail": f"Invalid role: {role_id}."}, status=400)
        else:
            role_id = None

        with transaction.atomic():
            user = User(
                username=username,
                email=email,
                display_name=display_name,
                tenant_id=request.user.tenant_id,
                subcity_id=subcity_id,
                office_id=office_id,
                is_active=is_active,
            )
            user.set_password(password)
            user.save()

            if role_id is not None:
                assignment = RoleAssignment.objects.create(
                    user=user,
                    role_id=role_id,
                    office_id=office_id,
                )
                if cluster_ids:
                    valid_cluster_ids = list(
                        scope_clusters(request.user).filter(id__in=cluster_ids).values_list("id", flat=True)
                    )
                    assignment.clusters.set(valid_cluster_ids)

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="CREATE",
            entity_id=user.id,
            request=request,
            kind="user",
            target=user.username,
            after=_user_snapshot(user),
        )
        return Response(serialize_user(user, request.user), status=201)


class UserDetailView(APIView):
    def get(self, request, user_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "VIEW"):
            return Response({"detail": "You cannot view users."}, status=403)
        try:
            user = (
                _scoped_users_queryset(request.user)
                .select_related("office")
                .prefetch_related("role_assignments__role", "role_assignments__clusters")
                .distinct()
                .get(pk=user_id)
            )
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=404)
        return Response(serialize_user(user, request.user))

    def patch(self, request, user_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "UPDATE", "ASSIGN"):
            return Response({"detail": "You cannot modify users."}, status=403)
        try:
            user = (
                _scoped_users_queryset(request.user)
                .select_related("office")
                .prefetch_related("role_assignments__role", "role_assignments__clusters")
                .distinct()
                .get(pk=user_id)
            )
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=404)

        if user.is_superuser and not request.user.is_superuser:
            return Response({"detail": "Only a super administrator can edit this account."}, status=403)
        if user.id == request.user.id and not request.user.is_superuser and "role_id" in request.data:
            return Response(
                {"detail": "You cannot change your own role and access. Ask another administrator."},
                status=403,
            )

        # Everything below mutates: keep the row as it was so the trail can show
        # exactly which fields moved instead of just “a user was updated”.
        before = _user_snapshot(user)

        if "name" in request.data or "display_name" in request.data:
            user.display_name = str(request.data.get("name") or request.data.get("display_name", "")).strip()

        if "email" in request.data:
            user.email = str(request.data["email"]).strip()

        if "is_active" in request.data:
            user.is_active = bool(request.data["is_active"])

        if "office_id" in request.data:
            off_id = request.data["office_id"]
            if off_id is None or off_id == "":
                user.office = None
            else:
                off_id = int(off_id)
                if not scope_offices(request.user).filter(pk=off_id).exists():
                    return Response({"detail": f"Office {off_id} is outside your scope."}, status=400)
                user.office_id = off_id

        if "subcity_id" in request.data:
            sub_id = request.data["subcity_id"]
            caller_subcity = user_subcity_id(request.user)
            if caller_subcity and (sub_id in (None, "") or str(sub_id) != str(caller_subcity)):
                return Response(
                    {"detail": "You can only place people inside your own sub-city.", "field": "subcity_id"},
                    status=403,
                )
            if sub_id is None or sub_id == "":
                user.subcity = None
            else:
                if not SubCity.objects.filter(pk=sub_id, tenant_id=request.user.tenant_id).exists():
                    return Response({"detail": f"Invalid sub-city: {sub_id}."}, status=400)
                user.subcity_id = int(sub_id)

        password = request.data.get("password")
        if password and str(password).strip():
            if len(str(password).strip()) < 4:
                return Response({"detail": "Password must be at least 4 characters long."}, status=400)
            user.set_password(str(password).strip())

        with transaction.atomic():
            user.save()

            if "role_id" in request.data:
                role_id = request.data["role_id"]
                cluster_ids = request.data.get("cluster_ids")
                if role_id is None or role_id == "":
                    RoleAssignment.objects.filter(user=user).delete()
                else:
                    role_id = int(role_id)
                    if not visible_roles(request.user).filter(pk=role_id).exists():
                        return Response({"detail": f"Invalid role: {role_id}."}, status=400)
                    RoleAssignment.objects.filter(user=user).delete()
                    assignment = RoleAssignment.objects.create(
                        user=user,
                        role_id=role_id,
                        office_id=user.office_id,
                    )
                    if cluster_ids is not None:
                        valid_cluster_ids = list(
                            scope_clusters(request.user).filter(id__in=cluster_ids).values_list("id", flat=True)
                        )
                        assignment.clusters.set(valid_cluster_ids)

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="UPDATE",
            entity_id=user.id,
            request=request,
            kind="user",
            target=user.username,
            # A new password is an event of its own, but the value never lands
            # in the trail: only the fact that it was replaced.
            password_changed=bool(password and str(password).strip()),
            before=before,
            after=_user_snapshot(user),
        )
        return Response(serialize_user(user, request.user))

    def delete(self, request, user_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "DELETE", "UPDATE"):
            return Response({"detail": "You cannot delete users."}, status=403)
        try:
            user = _scoped_users_queryset(request.user).distinct().get(pk=user_id)
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=404)

        if user.is_superuser:
            return Response({"detail": "Superuser accounts cannot be deleted."}, status=403)
        if user.id == request.user.id:
            return Response({"detail": "You cannot delete your own account."}, status=400)

        username = user.username
        before = _user_snapshot(user)
        user.delete()

        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="DELETE",
            entity_id=user_id,
            request=request,
            kind="user",
            target=username,
            before=before,
        )
        return Response({"deleted": True, "id": user_id})


class UserUnlockView(APIView):
    """Clear a wrong-password lock so the account can sign in again.

    The waiting period is the default way out, not the only one: whoever holds
    the UNLOCK action lifts the lock at once, which is what a planner locked
    out by a few slips at the door actually needs.
    """

    def post(self, request, user_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "UNLOCK"):
            return Response({"detail": "You cannot unlock accounts."}, status=403)
        try:
            user = (
                User.objects.select_related("office")
                .prefetch_related("role_assignments__role", "role_assignments__clusters")
                .get(pk=user_id, tenant_id=request.user.tenant_id)
            )
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=404)
        if user.is_superuser and not request.user.is_superuser:
            return Response(
                {"detail": "Only a super administrator can unlock this account."}, status=403
            )
        if not user.failed_attempts and user.locked_until is None:
            return Response({"detail": "This account is not locked."}, status=400)

        user.failed_attempts = 0
        user.locked_until = None
        user.save(update_fields=["failed_attempts", "locked_until"])
        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="UNLOCK",
            entity_id=user.id,
            request=request,
            target=user.username,
        )
        return Response(serialize_user(user, request.user))


class UserAssignmentsView(APIView):
    """Replace every role assignment of one user.

    Payload: {"assignments": [{"role_id": 1, "office_id": 2, "cluster_ids": [3]}]}.
    An empty list removes the user's roles, which is how access is revoked.
    """

    def put(self, request, user_id: int):
        if not has_capability(request.user, "ROLE_PERMISSION", "ASSIGN", "UPDATE"):
            return Response({"detail": "You cannot change assignments."}, status=403)
        try:
            user = _scoped_users_queryset(request.user).distinct().get(pk=user_id)
        except User.DoesNotExist:
            return Response({"detail": "User not found."}, status=404)
        if user.is_superuser and not request.user.is_superuser:
            return Response({"detail": "Only a super administrator can edit this account."}, status=403)
        # Access is never a self-service: widening your own scope is reserved for
        # a super administrator, who holds everything anyway.
        if user.id == request.user.id and not request.user.is_superuser:
            return Response(
                {"detail": "You cannot change your own role and access. Ask another administrator."},
                status=403,
            )

        # Only the roles the caller can see may be handed out: the
        # super-administrator role is not his to give.
        tenant_roles = set(visible_roles(request.user).values_list("id", flat=True))
        tenant_offices = {office.id for office in scope_offices(request.user)}
        # Clusters follow the caller's container and office scope: an assignment
        # can only hand out clusters the caller could open himself.
        tenant_clusters = set(scope_clusters(request.user).values_list("id", flat=True))

        cleaned = []
        for raw in request.data.get("assignments", []):
            role_id = raw.get("role_id")
            office_id = raw.get("office_id")
            cluster_ids = raw.get("cluster_ids") or []
            if role_id not in tenant_roles:
                return Response({"detail": f"Unknown role: {role_id}"}, status=400)
            if office_id is not None and office_id not in tenant_offices:
                return Response({"detail": f"Office {office_id} is outside your scope."}, status=400)
            if any(cluster_id not in tenant_clusters for cluster_id in cluster_ids):
                return Response({"detail": "Unknown cluster, or one outside your sub-city."}, status=400)
            cleaned.append((role_id, office_id, cluster_ids))

        before = _access_lines(user)
        with transaction.atomic():
            RoleAssignment.objects.filter(user=user).delete()
            for role_id, office_id, cluster_ids in cleaned:
                assignment = RoleAssignment.objects.create(
                    user=user, role_id=role_id, office_id=office_id
                )
                if cluster_ids:
                    assignment.clusters.set(cluster_ids)

        after = _access_lines(user)
        # Re-saving the same rows is not a change: the trail only keeps the
        # assignments that actually moved.
        if changed({"access": before}, {"access": after}):
            record(
                user=request.user,
                resource="ROLE_PERMISSION",
                action="ASSIGN",
                entity_id=user.id,
                request=request,
                kind="user",
                target=user.label,
                before={"access": before},
                after={"access": after},
            )
        return Response({"saved": len(cleaned)})


class AuditLogView(APIView):
    """Read the audit trail, newest first, with filters and a summary."""

    def get(self, request):
        if not has_capability(request.user, "AUDIT_LOG", "VIEW"):
            return Response({"detail": "You cannot read the audit log."}, status=403)
        queryset = AuditLog.objects.filter(tenant_id=request.user.tenant_id).select_related("actor")

        action = (request.query_params.get("action") or "").upper()
        if action and action != "ALL":
            queryset = queryset.filter(action__in=[item for item in action.split(",") if item])

        resource = request.query_params.get("resource") or ""
        if resource and resource != "ALL":
            queryset = queryset.filter(resource=resource)

        actor = request.query_params.get("actor") or ""
        if actor == "me":
            queryset = queryset.filter(actor=request.user)
        elif actor.isdigit():
            queryset = queryset.filter(actor_id=int(actor))

        search = (request.query_params.get("search") or "").strip()
        if search:
            queryset = queryset.filter(
                Q(entity_id__icontains=search)
                | Q(actor__username__icontains=search)
                | Q(actor__display_name__icontains=search)
            )

        days = (request.query_params.get("days") or "").strip()
        if days.isdigit() and int(days) > 0:
            queryset = queryset.filter(created_at__gte=timezone.now() - timedelta(days=int(days)))

        total = queryset.count()
        summary = {
            "total": total,
            "today": queryset.filter(created_at__date=timezone.localdate()).count(),
            "by_action": [
                {"action": row["action"], "count": row["count"]}
                for row in queryset.values("action").annotate(count=Count("id")).order_by("-count")
            ],
            "by_resource": [
                {"resource": row["resource"], "count": row["count"]}
                for row in queryset.values("resource").annotate(count=Count("id")).order_by("-count")
            ],
            "actors": [
                {
                    "id": row["actor__id"],
                    "name": row["actor__display_name"] or row["actor__username"] or "System",
                    "count": row["count"],
                }
                for row in queryset.filter(actor__isnull=False)
                .values("actor__id", "actor__display_name", "actor__username")
                .annotate(count=Count("id"))
                .order_by("-count")[:8]
            ],
        }

        try:
            limit = min(max(int(request.query_params.get("limit", 40)), 1), 200)
        except ValueError:
            limit = 40
        try:
            offset = max(int(request.query_params.get("offset", 0)), 0)
        except ValueError:
            offset = 0

        page = queryset[offset : offset + limit]
        return Response(
            {
                "count": total,
                "offset": offset,
                "limit": limit,
                "summary": summary,
                "results": [
                    {
                        "id": log.id,
                        "action": log.action,
                        "resource": log.resource,
                        "entity_id": log.entity_id,
                        "created_at": log.created_at.isoformat(),
                        "actor": (
                            {"id": log.actor_id, "name": log.actor.label, "initials": log.actor.badge}
                            if log.actor
                            else None
                        ),
                        "payload": log.payload,
                    }
                    for log in page
                ],
            }
        )


class OrgStructureView(APIView):
    def get(self, request):
        offices = scope_offices(request.user).select_related("cluster", "cluster__subcity")
        clusters = scope_clusters(request.user).select_related("subcity")
        subcity_copy = translations_by_language("subcity")
        return Response(
            {
                "subcities": [
                    {
                        "id": subcity.id,
                        "name": subcity.name,
                        "name_am": subcity.name_am,
                        "code": subcity.code,
                        "color": subcity.color,
                        "is_active": subcity.is_active,
                        "translations": subcity_copy.get(subcity.id, {}),
                    }
                    for subcity in scope_subcities(request.user).order_by("sort_order", "name")
                ],
                "clusters": [
                    {
                        "id": cluster.id,
                        "name": cluster.name,
                        "name_am": cluster.name_am,
                        "color": cluster.color,
                        "subcity_id": cluster.subcity_id,
                        "subcity": cluster.subcity.name,
                    }
                    for cluster in clusters
                ],
                "offices": [
                    {
                        "id": office.id,
                        "name": office.name,
                        "name_am": office.name_am,
                        "cluster_id": office.cluster_id,
                        "subcity_id": office.cluster.subcity_id,
                    }
                    for office in offices
                ],
            }
        )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def assignments_view(request):
    """Role assignments for the signed-in user, used by the access screen."""

    assignments = RoleAssignment.objects.filter(user=request.user).select_related("role", "office")
    return Response(
        [
            {
                "role": assignment.role.name,
                "office": assignment.office.name if assignment.office else None,
                "clusters": [cluster.name for cluster in assignment.clusters.all()],
            }
            for assignment in assignments
        ]
    )


class LanguageView(APIView):
    """The languages the workspace can be displayed in.

    Adding a language is a row in the `Language` table; the switcher and the
    per-table translations pick it up without a deploy.
    """

    def get(self, request):
        include_inactive = request.query_params.get("all") in {"1", "true", "yes"}
        return Response(
            {
                "default": default_language(),
                "results": language_payload(include_inactive=include_inactive),
            }
        )

    def _denied(self, request) -> bool:
        return not (
            request.user.is_superuser
            or has_capability(request.user, "ROLE_PERMISSION", "CREATE", "UPDATE")
        )

    def post(self, request):
        if self._denied(request):
            return Response({"detail": "You cannot manage languages."}, status=403)
        code = str(request.data.get("code") or "").strip().lower()
        name = str(request.data.get("name") or "").strip()
        native = str(request.data.get("native") or "").strip() or name
        if not code or len(code) > 8 or not code.replace("-", "").isalpha():
            return Response(
                {"detail": "Use a short letter code such as 'ti' or 'so'.", "field": "code"},
                status=400,
            )
        if not name:
            return Response({"detail": "Name the language.", "field": "name"}, status=400)
        # `update_or_create` hides whether the row moved, so the old state is
        # read first: the trail can then show what the language used to be.
        existing = Language.objects.filter(code=code).first()
        before = _language_snapshot(existing) if existing else None
        language, created = Language.objects.update_or_create(
            code=code,
            defaults={
                "name": name[:64],
                "native_name": native[:64],
                "is_active": bool(request.data.get("is_active", True)),
                "sort_order": int(request.data.get("sort_order") or Language.objects.count() + 1),
            },
        )
        after = _language_snapshot(language)
        if created or changed(before, after):
            record(
                user=request.user,
                resource="ROLE_PERMISSION",
                action="CREATE" if created else "UPDATE",
                entity_id=f"language:{language.code}",
                request=request,
                kind="language",
                code=language.code,
                before=before,
                after=after,
            )
        return Response(
            {
                "created": created,
                "results": language_payload(include_inactive=True),
            },
            status=201 if created else 200,
        )

    def patch(self, request):
        if self._denied(request):
            return Response({"detail": "You cannot manage languages."}, status=403)
        code = str(request.data.get("code") or "").strip().lower()
        language = Language.objects.filter(code=code).first()
        if language is None:
            return Response({"detail": "Unknown language.", "field": "code"}, status=404)
        before = _language_snapshot(language)
        if "name" in request.data:
            language.name = str(request.data.get("name") or language.name).strip()[:64]
        if "native" in request.data:
            language.native_name = str(request.data.get("native") or language.native_name).strip()[:64]
        if "is_active" in request.data:
            if language.is_default and not request.data.get("is_active"):
                return Response({"detail": "The default language cannot be switched off."}, status=400)
            language.is_active = bool(request.data.get("is_active"))
        if request.data.get("is_default"):
            Language.objects.exclude(pk=language.pk).update(is_default=False)
            language.is_default = True
            language.is_active = True
        language.save()
        record(
            user=request.user,
            resource="ROLE_PERMISSION",
            action="UPDATE",
            entity_id=f"language:{language.code}",
            request=request,
            kind="language",
            code=language.code,
            before=before,
            after=_language_snapshot(language),
        )
        return Response({"results": language_payload(include_inactive=True)})


# Fields that may be translated, per table. Stops the endpoint from writing
# arbitrary keys into the shared translation table.
TRANSLATABLE_FIELDS = {
    "subcity": ("name",),
    "cluster": ("name",),
    "office": ("name",),
    "goal": ("title",),
    "action": ("title",),
    "role": ("name",),
    "unit": ("label",),
    "month": ("name",),
    "ui": ("text",),
}


class TranslationView(APIView):
    """Save one translated field of one row for one language."""

    def post(self, request):
        if not (
            request.user.is_superuser
            or has_capability(request.user, "ROLE_PERMISSION", "CREATE", "UPDATE")
        ):
            return Response({"detail": "You cannot edit translations."}, status=403)
        entity = str(request.data.get("entity") or "").strip()
        field = str(request.data.get("field") or "").strip()
        language = str(request.data.get("language") or "").strip().lower()
        text = str(request.data.get("text") or "").strip()[:255]
        if entity not in TRANSLATABLE_FIELDS:
            return Response({"detail": "Unknown entity.", "field": "entity"}, status=400)
        if field not in TRANSLATABLE_FIELDS[entity]:
            return Response({"detail": "Unknown field.", "field": "field"}, status=400)
        if not Language.objects.filter(code=language).exists():
            return Response({"detail": "Unknown language.", "field": "language"}, status=400)
        try:
            object_id = int(request.data.get("object_id"))
        except (TypeError, ValueError):
            return Response({"detail": "Unknown row.", "field": "object_id"}, status=400)
        previous = (
            Translation.objects.filter(
                entity=entity, object_id=object_id, field=field, language=language
            )
            .values_list("text", flat=True)
            .first()
            or ""
        )
        save_translation(request.user.tenant_id, entity, object_id, field, language, text)
        # Saving the same text again is not an event.
        if text != previous:
            record(
                user=request.user,
                resource="ROLE_PERMISSION",
                action="UPDATE",
                entity_id=f"{entity}:{object_id}/{field}@{language}",
                request=request,
                kind="translation",
                table=entity,
                column=field,
                language=language,
                before={"text": previous},
                after={"text": text},
            )
        return Response(
            {
                "entity": entity,
                "object_id": object_id,
                "field": field,
                "language": language,
                "text": text,
            }
        )


class UiStringView(APIView):
    """The interface key inventory, with every language's copy.

    The Languages tab lists these rows like any other table; saving goes
    through `/api/translations/` with `entity="ui"` and `field="text"`.
    Keys arrive from `manage.py sync_ui_strings` (see `src/i18n/ui-keys.json`).
    """

    def get(self, request):
        search = str(request.query_params.get("search") or "").strip()
        rows = UiString.objects.all()
        if search:
            rows = rows.filter(Q(key__icontains=search) | Q(context__icontains=search))
        copy = translations_by_language("ui")
        return Response(
            {
                "count": rows.count(),
                "results": [
                    {
                        "id": row.id,
                        "key": row.key,
                        "context": row.context,
                        "translations": copy.get(row.id, {}),
                    }
                    for row in rows
                ],
            }
        )
