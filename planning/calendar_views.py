"""Fiscal calendar endpoints: the years, the quarters and how they are shaped.

Three questions, three resources:

* ``GET  /api/calendar/``          every fiscal year with its quarters, plus the
                                   shape the workspace would suggest next.
* ``POST /api/quarters/``          write the next quarter (months and weeks).
* ``POST /api/quarters/<id>/activate/``  open a quarter early, pinning the
                                   dashboard to it until the quarter ends.
* ``GET|PUT /api/settings/``       the rules themselves: when the year opens, how
                                   many quarters it holds, and the weekly deadline.

Which quarter is "current" is read from the dates, never from a flag: the one
covering today is the one the dashboard, the weekly grid and every entry form
follow. Reporting weeks follow the months — week 1 of every month opens on its
first day — so the number shown is the week whose dates hold today.

The calendar rolls over on its own the day a new quarter starts.

The settings are the single source of truth: the quarter writer reads them, so a
workspace that runs six quarters a year gets six without anybody editing code or
dates by hand.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db import transaction
from django.utils import timezone
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.scoping import has_capability

from .ethiopian import MONTHS, add_months
from .models import FiscalYear, PlanningSettings, Quarter
from .services import (
    SETTING_LIMITS,
    create_quarter_structure,
    current_quarter,
    ensure_fiscal_year,
    latest_fiscal_year,
    next_quarter_start,
    planning_settings,
    resolve_months,
    settings_defaults,
    suggest_quarter,
    week_of_quarter,
)

RESOURCE = "PLANNING_CALENDAR"


def _can(user, *actions) -> bool:
    return has_capability(user, RESOURCE, *actions)


def _parse_date(raw) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except (TypeError, ValueError):
        return None


def _quarter_state(quarter: Quarter, today: date) -> str:
    """Where a quarter sits relative to today, in one word."""

    if today > quarter.end_date:
        return "past"
    if today < quarter.start_date:
        return "upcoming"
    return "current"


def quarter_payload(quarter: Quarter, today: date | None = None, current: Quarter | None = None) -> dict:
    """One quarter, with the week the calendar is in and whether it is in use.

    `is_active` is resolved from the dates (`current`), not read off a stored
    flag: the quarter the dashboard is on is whichever one covers today.
    """

    today = today or timezone.localdate()
    weeks = list(quarter.weeks.order_by("sequence"))
    return {
        "id": quarter.id,
        "sequence": quarter.sequence,
        "label": quarter.label,
        "cycle_label": quarter.cycle_label,
        "start_date": quarter.start_date.isoformat(),
        "end_date": quarter.end_date.isoformat(),
        "weeks": len(weeks),
        "current_week": week_of_quarter(quarter, today),
        "is_active": current is not None and current.pk == quarter.pk,
        "is_pinned": quarter.is_active,
        "state": _quarter_state(quarter, today),
        "months": [
            {"id": month.id, "name": month.name, "name_am": month.name_am}
            for month in quarter.months.order_by("sequence")
        ],
    }


def year_payload(fiscal_year: FiscalYear, today: date | None = None, current: Quarter | None = None) -> dict:
    today = today or timezone.localdate()
    quarters = list(fiscal_year.quarters.order_by("sequence"))
    return {
        "id": fiscal_year.id,
        "year": fiscal_year.year,
        "label": fiscal_year.label,
        "start_date": fiscal_year.start_date.isoformat(),
        "end_date": fiscal_year.end_date.isoformat(),
        # The year in use is simply the year the current quarter belongs to.
        "is_active": current is not None and current.fiscal_year_id == fiscal_year.pk,
        "state": _quarter_state(fiscal_year, today),
        "quarters": [quarter_payload(quarter, today, current) for quarter in quarters],
    }


def calendar_payload(user) -> dict:
    tenant_id = user.tenant_id
    today = timezone.localdate()
    settings = planning_settings(tenant_id)
    years = FiscalYear.objects.filter(tenant_id=tenant_id).order_by("-year")
    current = current_quarter(tenant_id, today)
    return {
        "today": today.isoformat(),
        "settings": settings,
        "active_quarter_id": current.pk if current else None,
        "suggestion": suggest_quarter(tenant_id, settings),
        "can": {
            "view": _can(user, "VIEW", "CREATE", "UPDATE", "ACTIVATE"),
            "create": _can(user, "CREATE"),
            "update": _can(user, "UPDATE"),
            "activate": _can(user, "ACTIVATE"),
        },
        "years": [year_payload(fiscal_year, today, current) for fiscal_year in years],
    }


class CalendarView(APIView):
    """Every fiscal year with its quarters: what ran, what runs, what comes next."""

    def get(self, request):
        if not _can(request.user, "VIEW", "CREATE", "UPDATE", "ACTIVATE"):
            return Response({"detail": "You cannot see the planning calendar."}, status=403)
        return Response(calendar_payload(request.user))


class QuarterListCreateView(APIView):
    """Add a quarter with its months and weeks, derived from the saved settings."""

    def post(self, request):
        if not _can(request.user, "CREATE"):
            return Response({"detail": "You cannot add a quarter."}, status=403)

        tenant_id = request.user.tenant_id
        settings = planning_settings(tenant_id)
        suggestion = suggest_quarter(tenant_id, settings)

        year = request.data.get("year") or suggestion["year"]
        try:
            year = int(year)
        except (TypeError, ValueError):
            return Response({"detail": "The fiscal year must be a number.", "field": "year"}, status=400)

        fiscal_year = ensure_fiscal_year(tenant_id, year, settings)

        latest = fiscal_year.quarters.order_by("-sequence").first()
        sequence = request.data.get("sequence") or ((latest.sequence + 1) if latest else 1)
        try:
            sequence = int(sequence)
        except (TypeError, ValueError):
            return Response({"detail": "The quarter number must be a number.", "field": "sequence"}, status=400)
        if fiscal_year.quarters.filter(sequence=sequence).exists():
            return Response(
                {"detail": f"{fiscal_year.label} already has quarter {sequence}.", "field": "sequence"},
                status=400,
            )
        per_year = int(settings["quarters_per_year"])
        if not 1 <= sequence <= per_year:
            return Response(
                {
                    "detail": f"A year holds {per_year} quarters, so the number runs from 1 to {per_year}.",
                    "field": "sequence",
                },
                status=400,
            )

        start = _parse_date(request.data.get("start")) if request.data.get("start") else None
        if start is None:
            start = next_quarter_start(tenant_id)

        raw_months = request.data.get("months")
        if isinstance(raw_months, str):
            raw_months = [part.strip() for part in raw_months.split(",") if part.strip()]
        try:
            months = resolve_months(start, raw_months or None)
        except ValueError as exc:
            return Response({"detail": str(exc), "field": "months"}, status=400)

        # The quarter runs to the last day of its last month: weeks follow the
        # months, so the months decide where a quarter opens and closes.
        end = _parse_date(request.data.get("end")) if request.data.get("end") else None
        if end is None:
            end = add_months(start, len(months)) - timedelta(days=1)
        if end <= start:
            return Response(
                {"detail": "The closing date must come after the opening date.", "field": "end"}, status=400
            )

        activate = bool(request.data.get("activate"))
        if activate and not _can(request.user, "ACTIVATE"):
            return Response({"detail": "You cannot switch the workspace to a quarter."}, status=403)

        quarter = create_quarter_structure(
            fiscal_year=fiscal_year,
            sequence=sequence,
            start=start,
            end=end,
            months=months,
            label=str(request.data.get("label") or "").strip()[:64] or None,
            cycle_label=str(request.data.get("cycle_label") or "").strip()[:64] or None,
            activate=activate,
            settings=settings,
        )
        record(
            user=request.user,
            resource=RESOURCE,
            action="CREATE",
            entity_id=f"quarter:{quarter.id}",
            request=request,
            kind="quarter",
            after={
                "year": fiscal_year.year,
                "sequence": quarter.sequence,
                "label": quarter.label,
                "start_date": quarter.start_date.isoformat(),
                "end_date": quarter.end_date.isoformat(),
                "weeks": quarter.weeks.count(),
                "activated": quarter.is_active,
            },
        )
        return Response(
            {
                "quarter": quarter_payload(quarter, current=current_quarter(tenant_id)),
                **calendar_payload(request.user),
            },
            status=201,
        )


class QuarterActivateView(APIView):
    """Open a quarter for reporting ahead of its first week.

    The dashboard follows the dates by itself, so this only matters before a
    quarter starts (a plan that must report early) or to hold a quarter that is
    still running. The pin releases when that quarter ends.
    """

    def post(self, request, quarter_id: int):
        if not _can(request.user, "ACTIVATE"):
            return Response({"detail": "You cannot switch the workspace to a quarter."}, status=403)
        quarter = (
            Quarter.objects.select_related("fiscal_year")
            .filter(pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id)
            .first()
        )
        if quarter is None:
            return Response({"detail": "Quarter not found."}, status=404)
        if quarter.end_date < timezone.localdate():
            return Response(
                {
                    "detail": (
                        f"{quarter.label} has finished. The dashboard follows the calendar "
                        "now, so read that quarter from the weekly grid instead."
                    ),
                    "field": "quarter",
                },
                status=400,
            )

        # Idempotent on purpose: activating the quarter that already runs still
        # clears any stray flag left by an older calendar, so "the active quarter"
        # is always exactly one row.
        already_active = quarter.is_active and not Quarter.objects.filter(
            fiscal_year__tenant_id=request.user.tenant_id, is_active=True
        ).exclude(pk=quarter.pk).exists()
        with transaction.atomic():
            Quarter.objects.filter(fiscal_year__tenant_id=request.user.tenant_id).exclude(
                pk=quarter.pk
            ).update(is_active=False)
            FiscalYear.objects.filter(tenant_id=request.user.tenant_id).exclude(
                pk=quarter.fiscal_year_id
            ).update(is_active=False)
            quarter.is_active = True
            quarter.save(update_fields=["is_active"])
            quarter.fiscal_year.is_active = True
            quarter.fiscal_year.save(update_fields=["is_active"])

        if already_active:
            return Response(calendar_payload(request.user))

        record(
            user=request.user,
            resource=RESOURCE,
            action="ACTIVATE",
            entity_id=f"quarter:{quarter.id}",
            request=request,
            kind="quarter",
            after={
                "year": quarter.fiscal_year.year,
                "sequence": quarter.sequence,
                "label": quarter.label,
            },
        )
        return Response(calendar_payload(request.user))


class YearListCreateView(APIView):
    """Open an empty fiscal year, ready for its quarters."""

    def post(self, request):
        if not _can(request.user, "CREATE"):
            return Response({"detail": "You cannot add a fiscal year."}, status=403)
        settings = planning_settings(request.user.tenant_id)
        latest = latest_fiscal_year(request.user.tenant_id)
        try:
            year = int(request.data.get("year") or ((latest.year + 1) if latest else timezone.localdate().year))
        except (TypeError, ValueError):
            return Response({"detail": "The fiscal year must be a number.", "field": "year"}, status=400)
        if FiscalYear.objects.filter(tenant_id=request.user.tenant_id, year=year).exists():
            return Response({"detail": f"Fiscal year {year} already exists.", "field": "year"}, status=400)

        fiscal_year = ensure_fiscal_year(request.user.tenant_id, year, settings)
        record(
            user=request.user,
            resource=RESOURCE,
            action="CREATE",
            entity_id=f"year:{fiscal_year.id}",
            request=request,
            kind="year",
            after={
                "year": fiscal_year.year,
                "label": fiscal_year.label,
                "start_date": fiscal_year.start_date.isoformat(),
                "end_date": fiscal_year.end_date.isoformat(),
            },
        )
        return Response({"year": year_payload(fiscal_year), **calendar_payload(request.user)}, status=201)


class PlanningSettingsView(APIView):
    """The shape of a year, a quarter and a week."""

    FIELDS = tuple(SETTING_LIMITS)

    def _payload(self, user) -> dict:
        settings = planning_settings(user.tenant_id)
        return {
            "settings": settings,
            "defaults": settings_defaults(),
            "limits": {field: list(bounds) for field, bounds in SETTING_LIMITS.items()},
            # Pagume is five or six days long, so a year never opens in it: the
            # picker offers the twelve full months and the limit says 1-12.
            "months": [
                {"value": index + 1, "name": name, "name_am": name_am}
                for index, (name, name_am, _om) in enumerate(MONTHS[:12])
            ],
        }

    def get(self, request):
        if not _can(request.user, "VIEW", "CREATE", "UPDATE", "ACTIVATE"):
            return Response({"detail": "You cannot see the planning settings."}, status=403)
        return Response(self._payload(request.user))

    def put(self, request):
        if not _can(request.user, "UPDATE"):
            return Response({"detail": "You cannot change the planning settings."}, status=403)
        tenant_id = request.user.tenant_id
        current = planning_settings(tenant_id)
        wanted = {}
        for field in self.FIELDS:
            if field not in request.data:
                continue
            try:
                value = int(request.data.get(field))
            except (TypeError, ValueError):
                return Response({"detail": f"{field} must be a whole number.", "field": field}, status=400)
            low, high = SETTING_LIMITS[field]
            if not low <= value <= high:
                return Response(
                    {"detail": f"{field} must be between {low} and {high}.", "field": field}, status=400
                )
            wanted[field] = value
        if not wanted:
            return Response({"detail": "Nothing to save."}, status=400)

        row, _created = PlanningSettings.objects.get_or_create(tenant_id=tenant_id, defaults=settings_defaults())
        for field, value in wanted.items():
            setattr(row, field, value)
        row.save()
        record(
            user=request.user,
            resource=RESOURCE,
            action="UPDATE",
            entity_id=f"settings:{row.id}",
            request=request,
            kind="settings",
            before={field: current[field] for field in wanted},
            after=wanted,
        )
        return Response(self._payload(request.user))
