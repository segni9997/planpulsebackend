"""Planning, weekly reporting and approval endpoints."""

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.audit import record
from accounts.i18n import save_translation, translations_by_language
from accounts.scoping import can_touch_office, has_capability, scope_offices
from config.pagination import paginated_response
from organization.models import Office, Woreda
from .models import (
    ActionItem,
    Approval,
    Goal,
    MeasurementUnit,
    PeriodAllocation,
    Quarter,
    Week,
    WeeklyActual,
    WoredaWeeklyEntry,
)
from .serializers import approval_payload, translation_maps
from .services import (
    action_rows,
    approvals_queryset,
    current_quarter,
    decide_approval,
    goal_quarter_q,
    invalidate_plan_submission,
    save_woreda_entries,
    submit_week,
    upsert_actuals,
    week_state,
)


def resolve_quarter(request):
    quarter_id = request.query_params.get("quarter")
    if quarter_id:
        return Quarter.objects.select_related("fiscal_year").filter(
            pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id
        ).first()
    return current_quarter(request.user.tenant_id)


class ActionListView(APIView):
    """Action plan rows with the full weekly grid, already scope-filtered."""

    def get(self, request):
        quarter = resolve_quarter(request)
        if quarter is None:
            return Response({"detail": "Quarter not found."}, status=404)
        rows = action_rows(
            request.user,
            quarter,
            office_id=request.query_params.get("office") or None,
            cluster_id=request.query_params.get("cluster") or None,
            search=request.query_params.get("search") or None,
        )
        return Response(
            {
                "quarter": quarter.id,
                "count": len(rows),
                "rows": rows,
                "current_week": _current_week(quarter),
            }
        )


def _current_week(quarter) -> int:
    from .services import current_week_sequence

    return current_week_sequence(list(quarter.weeks.order_by("sequence")))


class ActualBulkView(APIView):
    """Upsert drafts for many action/week pairs in one transaction."""

    def post(self, request):
        items = request.data.get("items")
        if not isinstance(items, list):
            return Response({"detail": "Expected an items list."}, status=400)
        try:
            saved = upsert_actuals(request.user, items)
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": "Some rows could not be saved.", "errors": exc.messages}, status=400)
        return Response({"saved": len(saved), "ids": [actual.id for actual in saved]})


class WeekSubmitView(APIView):
    def post(self, request, week_id: int):
        office_id = request.data.get("office_id")
        if not office_id:
            return Response({"detail": "office_id is required."}, status=400)
        try:
            week = Week.objects.select_related("quarter").get(pk=week_id)
        except Week.DoesNotExist:
            return Response({"detail": "Week not found."}, status=404)
        try:
            count = submit_week(request.user, week, int(office_id))
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=400)
        return Response({"submitted": count})


def can_manage_weeks(user) -> bool:
    """Who may move the reporting calendar."""

    return has_capability(user, "PLAN", "UPDATE", "LOCK") or has_capability(
        user, "WEEKLY_ACTUAL", "LOCK"
    )


def week_admin_payload(week: Week) -> dict:
    actual_count = getattr(week, "actual_count", None)
    if actual_count is None:
        actual_count = week.actuals.count()
    return {
        "id": week.id,
        "sequence": week.sequence,
        "month_id": week.month_id,
        "month": week.month.name,
        "month_week": week.month_week,
        "starts_on": week.starts_on.isoformat(),
        "ends_on": week.ends_on.isoformat(),
        "deadline": week.deadline.isoformat() if week.deadline else None,
        "state": week_state(week),
        "is_closed": week.is_closed or week_state(week) != "open",
        "is_locked": week.is_locked,
        "actual_count": actual_count,
    }


def _parse_date(raw):
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except (TypeError, ValueError):
        return None


def _parse_deadline(raw):
    """Accept `2026-11-08` or a full ISO timestamp; a bare date means end of day."""

    text = str(raw or "").strip()
    if not text:
        return None
    # A bare date has to be checked first: `parse_datetime` happily turns
    # "2026-12-13" into midnight, which would move the deadline to the start
    # of the day instead of the end of it.
    if "T" in text or ":" in text:
        value = parse_datetime(text)
        if value is None:
            return None
    else:
        day = parse_date(text)
        if day is None:
            return None
        value = datetime.combine(day, time(23, 59, 59))
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.get_current_timezone())
    return value


class WoredaEntryBulkView(APIView):
    """Save per-Woreda weekly plan/actual entries and roll sums up to WeeklyActual."""

    def post(self, request):
        items = request.data.get("items") or []
        if not isinstance(items, list):
            return Response({"detail": "Send a list under `items`."}, status=400)
        try:
            saved = save_woreda_entries(request.user, items)
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": "; ".join(exc.messages)}, status=400)
        return Response({"saved": len(saved), "ids": [entry.id for entry in saved]})


class WeekListView(APIView):
    """The reporting calendar: every week with its opening, closing and lock dates."""

    def get(self, request):
        if not has_capability(request.user, "PLAN", "VIEW", "CREATE", "UPDATE", "LOCK"):
            return Response({"detail": "You cannot see the reporting calendar."}, status=403)
        quarter = resolve_quarter(request)
        if quarter is None:
            return Response({"detail": "Quarter not found."}, status=404)
        weeks = (
            quarter.weeks.select_related("month")
            .annotate(actual_count=Count("actuals"))
            .order_by("sequence")
        )
        return Response(
            {
                "quarter": {
                    "id": quarter.id,
                    "label": quarter.label,
                    "start_date": quarter.start_date.isoformat(),
                    "end_date": quarter.end_date.isoformat(),
                },
                "today": timezone.localdate().isoformat(),
                "can_manage": can_manage_weeks(request.user),
                "weeks": [week_admin_payload(week) for week in weeks],
            }
        )


class WeekDetailView(APIView):
    """Move the opening/closing dates, set the deadline, close or lock one week."""

    def _get(self, request, week_id: int) -> Week | None:
        return (
            Week.objects.select_related("quarter", "month")
            .filter(pk=week_id, quarter__fiscal_year__tenant_id=request.user.tenant_id)
            .first()
        )

    def patch(self, request, week_id: int):
        if not can_manage_weeks(request.user):
            return Response({"detail": "You cannot change the reporting calendar."}, status=403)
        week = self._get(request, week_id)
        if week is None:
            return Response({"detail": "Week not found."}, status=404)

        before = {
            "starts_on": week.starts_on.isoformat(),
            "ends_on": week.ends_on.isoformat(),
            "deadline": week.deadline.isoformat() if week.deadline else None,
            "is_closed": week.is_closed,
            "is_locked": week.is_locked,
        }

        starts_on = week.starts_on
        ends_on = week.ends_on
        today = timezone.localdate()
        end_moved = False
        if "starts_on" in request.data:
            parsed = _parse_date(request.data.get("starts_on"))
            if parsed is None:
                return Response({"detail": "Opening date must be a date.", "field": "starts_on"}, status=400)
            starts_on = parsed
        if "ends_on" in request.data:
            parsed = _parse_date(request.data.get("ends_on"))
            if parsed is None:
                return Response({"detail": "Closing date must be a date.", "field": "ends_on"}, status=400)
            end_moved = parsed != week.ends_on
            ends_on = parsed

        if ends_on < starts_on:
            return Response(
                {"detail": "The closing date cannot be before the opening date.", "field": "ends_on"}, status=400
            )

        if starts_on != week.starts_on and (
            Week.objects.filter(quarter_id=week.quarter_id, starts_on=starts_on).exclude(pk=week.pk).exists()
        ):
            return Response(
                {"detail": "Another week in this quarter already opens on that date.", "field": "starts_on"},
                status=400,
            )

        deadline = week.deadline
        supplied_deadline = str(request.data.get("deadline") or "").strip() if "deadline" in request.data else ""
        if "deadline" in request.data and not supplied_deadline:
            deadline = timezone.make_aware(
                datetime.combine(ends_on, time(23, 59, 59)), timezone.get_current_timezone()
            )
        elif supplied_deadline:
            parsed = _parse_deadline(supplied_deadline)
            if parsed is None:
                return Response({"detail": "Deadline must be a date.", "field": "deadline"}, status=400)
            if parsed.date() < starts_on:
                return Response(
                    {"detail": "The deadline cannot fall before the week opens.", "field": "deadline"}, status=400
                )
            deadline = parsed
        elif end_moved:
            # The closing date moved and no deadline came with it: the deadline
            # follows the new closing date instead of staying behind.
            deadline = timezone.make_aware(
                datetime.combine(ends_on, time(23, 59, 59)), timezone.get_current_timezone()
            )

        if "is_closed" in request.data:
            is_closed = bool(request.data.get("is_closed"))
            week.is_closed = is_closed
            if not is_closed:
                week.is_locked = False
                # `week_state()` reads the dates, so reopening a week that has
                # already ended has to pull the closing date up to today.
                if ends_on < today:
                    ends_on = today
                    deadline = timezone.make_aware(
                        datetime.combine(today, time(23, 59, 59)), timezone.get_current_timezone()
                    )
                # Opening an upcoming week early moves its starts_on to today so week_state becomes open.
                elif starts_on > today:
                    starts_on = today
                    if ends_on < today:
                        ends_on = today
                    if deadline is None or deadline < timezone.now():
                        deadline = timezone.make_aware(
                            datetime.combine(ends_on, time(23, 59, 59)), timezone.get_current_timezone()
                        )
                elif deadline is None or deadline < timezone.now():
                    deadline = timezone.make_aware(
                        datetime.combine(ends_on, time(23, 59, 59)), timezone.get_current_timezone()
                    )

        if "is_locked" in request.data:
            is_locked = bool(request.data.get("is_locked"))
            week.is_locked = is_locked
            if is_locked:
                week.is_closed = True
            elif starts_on <= today <= ends_on:
                week.is_closed = False

        # Pushing the closing date into today or the future reopens a week the
        # calendar had closed. A lock always wins, and an explicit `is_closed`
        # in the same request is the caller's decision, not ours to override.
        if end_moved and ends_on >= today and "is_closed" not in request.data and not week.is_locked:
            week.is_closed = False

        week.starts_on = starts_on
        week.ends_on = ends_on
        week.deadline = deadline
        week.save()

        record(
            user=request.user,
            resource="WEEKLY_ACTUAL",
            action="LOCK",
            entity_id=f"week:{week.id}",
            request=request,
            kind="week",
            week=week.sequence,
            before=before,
            after={
                "starts_on": week.starts_on.isoformat(),
                "ends_on": week.ends_on.isoformat(),
                "deadline": week.deadline.isoformat() if week.deadline else None,
                "is_closed": week.is_closed,
                "is_locked": week.is_locked,
            },
        )
        return Response(week_admin_payload(week))


class ApprovalListView(APIView):
    def get(self, request):
        if not has_capability(request.user, "APPROVAL", "VIEW_QUEUE", "APPROVE", "REJECT"):
            return Response({"detail": "You cannot review weekly updates."}, status=403)
        queryset = approvals_queryset(request.user)
        state = (request.query_params.get("status") or "PENDING").upper()
        if state != "ALL":
            queryset = queryset.filter(status__in=[item for item in state.split(",") if item])
        office_id = request.query_params.get("office")
        if office_id:
            queryset = queryset.filter(actual__action__goal__office_id=office_id)
        week_id = request.query_params.get("week")
        if week_id:
            queryset = queryset.filter(actual__week_id=week_id)
        copies = translation_maps()
        return paginated_response(
            request, [approval_payload(approval, copies) for approval in queryset], default_limit=20
        )


class ApprovalDecisionView(APIView):
    def post(self, request, approval_id: int):
        decision = str(request.data.get("decision", "")).upper()
        if decision not in {"APPROVE", "REJECT"}:
            return Response({"detail": "decision must be APPROVE or REJECT."}, status=400)
        try:
            approval = approvals_queryset(request.user).get(pk=approval_id)
        except Approval.DoesNotExist:
            return Response({"detail": "Submission not found in your scope."}, status=404)
        try:
            approval = decide_approval(request.user, approval, decision, str(request.data.get("note", "")))
        except PermissionDenied as exc:
            return Response({"detail": str(exc)}, status=403)
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0]}, status=400)
        return Response(approval_payload(approval))


def _decimal(raw, *, field: str = "value") -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise DjangoValidationError(f"{field} must be numeric.") from exc
    if value < 0:
        raise DjangoValidationError(f"{field} cannot be negative.")
    if value > Decimal("1000000000"):
        raise DjangoValidationError(f"{field} is too large.")
    return value.quantize(Decimal("0.01"))


def _next_action_code(goal: Goal) -> str:
    prefix = f"A-{goal.office.code or 'OFF'}-"
    used = {code for code in goal.actions.values_list("code", flat=True) if code.startswith(prefix)}
    index = 1
    while f"{prefix}{index}" in used:
        index += 1
    return f"{prefix}{index}"


def unit_payload(unit: MeasurementUnit) -> dict:
    return {
        "id": unit.id,
        "code": unit.code,
        "label": unit.label,
        "symbol": unit.symbol,
        "aggregation": unit.aggregation,
    }


class UnitListView(APIView):
    """The metric catalog (units of measure) used by action items."""

    def get(self, request):
        units = MeasurementUnit.objects.all()
        return Response({"count": units.count(), "results": [unit_payload(unit) for unit in units]})

    def post(self, request):
        if not has_capability(request.user, "ORG_STRUCTURE", "CREATE"):
            return Response({"detail": "You cannot add metrics."}, status=403)
        code = str(request.data.get("code") or "").strip().upper()[:16]
        label = str(request.data.get("label") or "").strip()[:32]
        if not code or not label:
            return Response({"detail": "A metric needs a code and a label."}, status=400)
        if MeasurementUnit.objects.filter(code=code).exists():
            return Response({"detail": f"Metric {code} already exists.", "field": "code"}, status=400)
        aggregation = request.data.get("aggregation") if request.data.get("aggregation") in dict(
            MeasurementUnit.AGGREGATIONS
        ) else "SUM"
        unit = MeasurementUnit.objects.create(
            code=code,
            label=label,
            symbol=str(request.data.get("symbol") or code)[:16],
            aggregation=aggregation,
        )
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="CREATE",
            entity_id=unit.id,
            request=request,
            kind="metric",
            after=unit_payload(unit),
        )
        return Response(unit_payload(unit), status=201)


class UnitDetailView(APIView):
    """Rename a metric, or retire it once no job measures with it."""

    def _get(self, unit_id: int) -> MeasurementUnit:
        return MeasurementUnit.objects.filter(pk=unit_id).first()

    def patch(self, request, unit_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "UPDATE"):
            return Response({"detail": "You cannot change metrics."}, status=403)
        unit = self._get(unit_id)
        if unit is None:
            return Response({"detail": "Metric not found."}, status=404)

        before = unit_payload(unit)
        if "label" in request.data:
            label = str(request.data.get("label") or "").strip()[:32]
            if not label:
                return Response({"detail": "A metric needs a label.", "field": "label"}, status=400)
            unit.label = label
        if "symbol" in request.data:
            unit.symbol = str(request.data.get("symbol") or unit.code)[:16]
        if request.data.get("aggregation") in dict(MeasurementUnit.AGGREGATIONS):
            unit.aggregation = request.data["aggregation"]
        unit.save()

        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="UPDATE",
            entity_id=unit.id,
            request=request,
            kind="metric",
            before=before,
            after=unit_payload(unit),
        )
        return Response(unit_payload(unit))

    def delete(self, request, unit_id: int):
        if not has_capability(request.user, "ORG_STRUCTURE", "DELETE"):
            return Response({"detail": "You cannot delete metrics."}, status=403)
        unit = self._get(unit_id)
        if unit is None:
            return Response({"detail": "Metric not found."}, status=404)

        in_use = ActionItem.objects.filter(unit=unit).count()
        if in_use:
            return Response(
                {"detail": f"{in_use} job(s) still measure in {unit.label}. Move them to another metric first."},
                status=400,
            )

        detail = unit_payload(unit)
        unit.delete()
        record(
            user=request.user,
            resource="ORG_STRUCTURE",
            action="DELETE",
            entity_id=unit_id,
            request=request,
            kind="metric",
            before=detail,
        )
        return Response({"deleted": unit_id})


class ActionCreateView(APIView):
    """Add a job-to-do (action item) to an office, inline from the grid."""

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot add action items."}, status=403)
        office = Office.objects.filter(
            pk=request.data.get("office_id"), tenant_id=request.user.tenant_id
        ).first()
        if office is None:
            return Response({"detail": "Pick the office that owns this job.", "field": "office_id"}, status=400)
        if not can_touch_office(request.user, office.id):
            return Response({"detail": "That office is outside your scope."}, status=403)

        title = str(request.data.get("action") or request.data.get("title") or "").strip()[:240]
        if not title:
            return Response({"detail": "Describe the job to do.", "field": "action"}, status=400)

        quarter_id = request.data.get("quarter_id")
        quarter = None
        if quarter_id:
            quarter = Quarter.objects.filter(
                pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id
            ).first()
            if quarter is None:
                return Response({"detail": "Quarter not found.", "field": "quarter_id"}, status=404)
        if quarter is None:
            quarter = current_quarter(request.user.tenant_id)

        goal = None
        goal_id = request.data.get("goal_id")
        if goal_id:
            goal = Goal.objects.filter(pk=goal_id, tenant_id=request.user.tenant_id, office=office).first()
            if goal is None:
                return Response({"detail": "That goal belongs to another office.", "field": "goal_id"}, status=400)
        if goal is None:
            goal_title = str(request.data.get("goal") or "").strip()[:240]
            if not goal_title:
                return Response({"detail": "Pick an outcome or name a new one.", "field": "goal"}, status=400)
            goal_qs = Goal.objects.filter(office=office, title__iexact=goal_title)
            if quarter is not None:
                goal_qs = goal_qs.filter(goal_quarter_q(quarter))
            goal = goal_qs.first()
            if goal is None:
                base_code = f"G-{office.code or office.id}"[:20]
                code = base_code
                suffix = Goal.objects.filter(tenant_id=request.user.tenant_id).count() + 1
                while Goal.objects.filter(tenant_id=request.user.tenant_id, code=code).exists():
                    code = f"{base_code}-{suffix}"[:24]
                    suffix += 1
                goal = Goal.objects.create(
                    tenant=request.user.tenant,
                    office=office,
                    quarter=quarter,
                    code=code,
                    title=goal_title,
                    title_am=str(request.data.get("goal_am") or "").strip()[:240],
                    status="ACTIVE",
                )

        unit = MeasurementUnit.objects.filter(code=request.data.get("unit_code")).first()
        if unit is None:
            unit = MeasurementUnit.objects.order_by("label").first()
        if unit is None:
            return Response({"detail": "No metrics exist yet. Add one first.", "field": "unit_code"}, status=400)
        try:
            target = _decimal(request.data.get("target") or 0, field="Target")
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages[0], "field": "target"}, status=400)

        action_status = str(request.data.get("status") or "ON_TRACK").upper()
        if action_status not in dict(ActionItem.STATUSES):
            action_status = "ON_TRACK"

        execution_level = str(request.data.get("execution_level") or "OFFICE").upper()
        if execution_level not in dict(ActionItem.EXECUTION_LEVELS):
            execution_level = "OFFICE"
        woreda = None
        woreda_id = request.data.get("woreda_id")
        raw_woreda_ids = request.data.get("woreda_ids")
        raw_woreda_codes = request.data.get("woreda_codes")
        selected_woredas: list[Woreda] = []
        if execution_level == "WOREDA":
            if isinstance(raw_woreda_ids, list) and len(raw_woreda_ids) > 0:
                clean_ids = [int(x) for x in raw_woreda_ids if str(x).isdigit()]
                selected_woredas = list(
                    Woreda.objects.filter(pk__in=clean_ids, office=office, tenant_id=request.user.tenant_id)
                )
                if len(selected_woredas) != len(set(clean_ids)) or not selected_woredas:
                    return Response(
                        {"detail": "One or more selected Woredas do not belong to this office.", "field": "woreda_ids"},
                        status=400,
                    )
            elif isinstance(raw_woreda_codes, list) and len(raw_woreda_codes) > 0:
                for raw_c in raw_woreda_codes:
                    c_str = str(raw_c).strip().upper()[:32]
                    if not c_str:
                        continue
                    num_part = "".join(ch for ch in c_str if ch.isdigit())
                    idx_num = int(num_part) if num_part else None
                    w_name = f"Woreda {idx_num:02d}" if idx_num is not None else c_str
                    w_am = f"ወረዳ {idx_num:02d}" if idx_num is not None else c_str
                    w_obj, _ = Woreda.objects.get_or_create(
                        office=office,
                        name=w_name,
                        defaults={
                            "tenant_id": request.user.tenant_id,
                            "name_am": w_am,
                            "code": c_str,
                            "is_active": True,
                        },
                    )
                    selected_woredas.append(w_obj)
            elif woreda_id:
                woreda = Woreda.objects.filter(pk=int(woreda_id), office=office, tenant_id=request.user.tenant_id).first()
                if woreda is None:
                    return Response({"detail": "Selected Woreda does not belong to this office.", "field": "woreda_id"}, status=400)
            else:
                return Response(
                    {"detail": "Select at least one Woreda for Woreda-level activities.", "field": "woreda_ids"},
                    status=400,
                )

        if target > Decimal("0") and request.data.get("weekly_plans"):
            weekly_plans = request.data.get("weekly_plans")
            sum_weeks = Decimal("0")
            if isinstance(weekly_plans, dict):
                for val in weekly_plans.values():
                    if val is not None:
                        try:
                            sum_weeks += _decimal(val, field="Weekly plan")
                        except DjangoValidationError:
                            pass
            elif isinstance(weekly_plans, list):
                for val in weekly_plans:
                    if val is not None:
                        try:
                            sum_weeks += _decimal(val, field="Weekly plan")
                        except DjangoValidationError:
                            pass
            if abs(sum_weeks - target) > Decimal("0.01"):
                return Response(
                    {
                        "detail": f"The summation of all weeks ({sum_weeks}) must equal the main target ({target}).",
                        "field": "weekly_plans",
                    },
                    status=400,
                )

        vision = str(request.data.get("vision") or "").strip()[:240]
        vision_am = str(request.data.get("vision_am") or "").strip()[:240]
        last = ActionItem.objects.filter(goal__office=office).order_by("-sort_order").first()

        with transaction.atomic():
            action = ActionItem.objects.create(
                goal=goal,
                execution_level=execution_level,
                woreda=woreda,
                code=_next_action_code(goal),
                title=title,
                title_am=str(request.data.get("action_am") or "").strip()[:240],
                vision=vision,
                vision_am=vision_am,
                unit=unit,
                planned_target=target,
                status=action_status,
                sort_order=(last.sort_order + 1) if last else 0,
            )
            if quarter is None:
                quarter = current_quarter(request.user.tenant_id)
            if quarter is not None:
                invalidate_plan_submission(office.id, quarter.id)
                PeriodAllocation.objects.create(
                    action=action, quarter=quarter, planned_target=target, sort_order=action.sort_order
                )
                weeks = list(quarter.weeks.order_by("sequence"))
                raw_woreda_plans = request.data.get("woreda_plans") or {}
                if selected_woredas and weeks:
                    first_week = weeks[0]
                    entries_to_create: list[WoredaWeeklyEntry] = []
                    for sel_w in selected_woredas:
                        w_week_map = None
                        if isinstance(raw_woreda_plans, dict):
                            w_week_map = raw_woreda_plans.get(str(sel_w.id)) or raw_woreda_plans.get(sel_w.code)
                        if isinstance(w_week_map, dict) and w_week_map:
                            created_for_w = False
                            for wk in weeks:
                                raw_v = w_week_map.get(str(wk.sequence)) or w_week_map.get(wk.sequence)
                                if raw_v is not None:
                                    try:
                                        p_val = _decimal(raw_v, field=f"Week {wk.sequence}")
                                    except DjangoValidationError:
                                        p_val = Decimal("0")
                                    if p_val != Decimal("0") or wk.id == first_week.id:
                                        entries_to_create.append(
                                            WoredaWeeklyEntry(
                                                action=action,
                                                woreda=sel_w,
                                                week=wk,
                                                planned_value=p_val,
                                                actual_value=Decimal("0"),
                                                updated_by=request.user,
                                            )
                                        )
                                        created_for_w = True
                            if not created_for_w:
                                entries_to_create.append(
                                    WoredaWeeklyEntry(
                                        action=action,
                                        woreda=sel_w,
                                        week=first_week,
                                        planned_value=Decimal("0"),
                                        actual_value=Decimal("0"),
                                        updated_by=request.user,
                                    )
                                )
                        else:
                            entries_to_create.append(
                                WoredaWeeklyEntry(
                                    action=action,
                                    woreda=sel_w,
                                    week=first_week,
                                    planned_value=Decimal("0"),
                                    actual_value=Decimal("0"),
                                    updated_by=request.user,
                                )
                            )
                    if entries_to_create:
                        WoredaWeeklyEntry.objects.bulk_create(entries_to_create, ignore_conflicts=True)
                weekly_plans = request.data.get("weekly_plans")
                if weekly_plans:
                    for week in weeks:
                        val = None
                        if isinstance(weekly_plans, dict):
                            val = weekly_plans.get(str(week.sequence)) or weekly_plans.get(week.sequence)
                            if str(week.sequence) in weekly_plans:
                                val = weekly_plans[str(week.sequence)]
                            elif week.sequence in weekly_plans:
                                val = weekly_plans[week.sequence]
                        elif isinstance(weekly_plans, list) and 0 <= (week.sequence - 1) < len(weekly_plans):
                            val = weekly_plans[week.sequence - 1]
                        if val is not None:
                            try:
                                dec_val = _decimal(val, field=f"Week {week.sequence}")
                                WeeklyActual.objects.update_or_create(
                                    action=action,
                                    week=week,
                                    defaults={"planned_value": dec_val},
                                )
                            except DjangoValidationError:
                                pass

        record(
            user=request.user,
            resource="PLAN",
            action="CREATE",
            entity_id=action.id,
            request=request,
            kind="action",
            office=office.name,
            goal=goal.title,
            after={
                "action": action.title,
                "code": action.code,
                "target": float(target),
                "unit": unit.code,
                "goal": goal.title,
            },
        )
        if goal.title_am:
            save_translation(request.user.tenant_id, "goal", goal.id, "title", "am", goal.title_am)
        if action.title_am:
            save_translation(request.user.tenant_id, "action", action.id, "title", "am", action.title_am)
        return Response(
            {
                "id": action.id,
                "code": action.code,
                "goal_id": goal.id,
                "goal": goal.title,
                "office_id": office.id,
            },
            status=201,
        )


class ActionDetailView(APIView):
    """Rename a job, swap its metric, retarget it or delete it."""

    def _get(self, request, action_id: int) -> ActionItem | None:
        action = (
            ActionItem.objects.select_related("goal__office", "unit")
            .filter(pk=action_id, goal__tenant_id=request.user.tenant_id)
            .first()
        )
        if action is None or not can_touch_office(request.user, action.goal.office_id):
            return None
        return action

    def patch(self, request, action_id: int):
        if not has_capability(request.user, "PLAN", "UPDATE"):
            return Response({"detail": "You cannot change action items."}, status=403)
        action = self._get(request, action_id)
        if action is None:
            return Response({"detail": "Action item not found in your scope."}, status=404)

        before = {
            "action": action.title,
            "goal": action.goal.title,
            "unit": action.unit.code,
            "target": float(action.planned_target),
        }
        title = request.data.get("action", request.data.get("title"))
        if title is not None:
            title = str(title).strip()[:240]
            if not title:
                return Response({"detail": "Describe the job to do.", "field": "action"}, status=400)
            action.title = title
        if "action_am" in request.data or "title_am" in request.data:
            action.title_am = str(request.data.get("action_am") or request.data.get("title_am") or "").strip()[:240]
        if "status" in request.data and request.data.get("status") in dict(ActionItem.STATUSES):
            action.status = request.data["status"]
        if (
            "execution_level" in request.data
            or "woreda_id" in request.data
            or "woreda_ids" in request.data
            or "woreda_codes" in request.data
        ):
            new_level = str(request.data.get("execution_level") or action.execution_level).upper()
            if new_level not in dict(ActionItem.EXECUTION_LEVELS):
                return Response({"detail": "Invalid execution level.", "field": "execution_level"}, status=400)
            q_id = request.data.get("quarter_id")
            active_q = (
                Quarter.objects.filter(pk=q_id, fiscal_year__tenant_id=request.user.tenant_id).first()
                if q_id
                else current_quarter(request.user.tenant_id)
            )
            if new_level == "OFFICE":
                action.execution_level = "OFFICE"
                action.woreda = None
                if active_q is not None:
                    WoredaWeeklyEntry.objects.filter(
                        action=action, week__quarter=active_q, actual_value=Decimal("0")
                    ).delete()
            else:
                raw_wids = request.data.get("woreda_ids")
                raw_wcodes = request.data.get("woreda_codes")
                wid = request.data.get("woreda_id", action.woreda_id)
                selected_woredas: list[Woreda] = []
                if isinstance(raw_wids, list) and len(raw_wids) > 0:
                    clean_ids = [int(x) for x in raw_wids if str(x).isdigit()]
                    found_by_id = list(
                        Woreda.objects.filter(
                            pk__in=clean_ids, office=action.goal.office, tenant_id=request.user.tenant_id
                        )
                    )
                    if len(found_by_id) != len(set(clean_ids)):
                        return Response(
                            {"detail": "One or more selected Woredas do not belong to this office.", "field": "woreda_ids"},
                            status=400,
                        )
                    selected_woredas.extend(found_by_id)
                if isinstance(raw_wcodes, list) and len(raw_wcodes) > 0:
                    existing_sel_ids = {w.id for w in selected_woredas}
                    for raw_c in raw_wcodes:
                        c_str = str(raw_c).strip().upper()[:32]
                        if not c_str:
                            continue
                        num_part = "".join(ch for ch in c_str if ch.isdigit())
                        idx_num = int(num_part) if num_part else None
                        w_name = f"Woreda {idx_num:02d}" if idx_num is not None else c_str
                        w_am = f"ወረዳ {idx_num:02d}" if idx_num is not None else c_str
                        w_obj, _ = Woreda.objects.get_or_create(
                            office=action.goal.office,
                            name=w_name,
                            defaults={
                                "tenant_id": request.user.tenant_id,
                                "name_am": w_am,
                                "code": c_str,
                                "is_active": True,
                            },
                        )
                        if not w_obj.is_active:
                            w_obj.is_active = True
                            w_obj.save(update_fields=["is_active"])
                        if w_obj.id not in existing_sel_ids:
                            selected_woredas.append(w_obj)
                            existing_sel_ids.add(w_obj.id)
                if not selected_woredas and wid:
                    w_obj = Woreda.objects.filter(
                        pk=int(wid), office=action.goal.office, tenant_id=request.user.tenant_id
                    ).first()
                    if w_obj is None:
                        return Response({"detail": "Selected Woreda does not belong to this office.", "field": "woreda_id"}, status=400)
                    action.woreda = w_obj
                    selected_woredas = [w_obj]
                if not selected_woredas:
                    return Response(
                        {"detail": "Select at least one Woreda for Woreda-level activities.", "field": "woreda_ids"},
                        status=400,
                    )
                action.execution_level = "WOREDA"
                if not wid or isinstance(raw_wids, list) or isinstance(raw_wcodes, list):
                    action.woreda = None
                if active_q is not None and selected_woredas:
                    sel_ids = {w.id for w in selected_woredas}
                    WoredaWeeklyEntry.objects.filter(
                        action=action, week__quarter=active_q, actual_value=Decimal("0")
                    ).exclude(woreda_id__in=sel_ids).delete()
                    first_week = active_q.weeks.order_by("sequence").first()
                    if first_week is not None:
                        existing_wids = set(
                            WoredaWeeklyEntry.objects.filter(action=action, week__quarter=active_q).values_list(
                                "woreda_id", flat=True
                            )
                        )
                        to_add = [
                            WoredaWeeklyEntry(
                                action=action,
                                woreda=sel_w,
                                week=first_week,
                                planned_value=Decimal("0"),
                                actual_value=Decimal("0"),
                                updated_by=request.user,
                            )
                            for sel_w in selected_woredas
                            if sel_w.id not in existing_wids
                        ]
                        if to_add:
                            WoredaWeeklyEntry.objects.bulk_create(to_add, ignore_conflicts=True)
        if "unit_code" in request.data:
            unit = MeasurementUnit.objects.filter(code=request.data.get("unit_code")).first()
            if unit is None:
                return Response({"detail": "Unknown metric.", "field": "unit_code"}, status=400)
            action.unit = unit

        target = None
        if "target" in request.data:
            try:
                target = _decimal(request.data.get("target") or 0, field="Target")
            except DjangoValidationError as exc:
                return Response({"detail": exc.messages[0], "field": "target"}, status=400)
            quarter = current_quarter(request.user.tenant_id)
            quarter_id = request.data.get("quarter_id")
            quarter = (
                Quarter.objects.filter(pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id).first()
                if quarter_id
                else current_quarter(request.user.tenant_id)
            )
            if quarter is not None:
                planned = sum(
                    WeeklyActual.objects.filter(action=action, week__quarter=quarter).values_list(
                        "planned_value", flat=True
                    ),
                    Decimal("0"),
                )
                if abs(planned - target) > Decimal("0.01"):
                    return Response(
                        {
                            "detail": f"The summation of all weeks ({planned}) must equal the main target ({target}).",
                            "field": "target",
                        },
                        status=400,
                    )

        if "vision" in request.data:
            action.vision = str(request.data.get("vision") or "").strip()[:240]
        if "vision_am" in request.data:
            action.vision_am = str(request.data.get("vision_am") or "").strip()[:240]

        goal_before = action.goal.title
        if "goal" in request.data and str(request.data.get("goal") or "").strip():
            new_goal = str(request.data.get("goal")).strip()[:240]
            if new_goal.lower() != action.goal.title.lower():
                if not has_capability(request.user, "PLAN", "UPDATE"):
                    return Response({"detail": "You cannot rename outcomes."}, status=403)
                action.goal.title = new_goal
                action.goal.save(update_fields=["title"])
        if "goal_am" in request.data:
            action.goal.title_am = str(request.data.get("goal_am") or "").strip()[:240]
            action.goal.save(update_fields=["title_am"])

        with transaction.atomic():
            action.save()
            if target is not None:
                quarter = current_quarter(request.user.tenant_id)
                if quarter is not None:
                    allocation, _created = PeriodAllocation.objects.get_or_create(
                        action=action, quarter=quarter, defaults={"planned_target": target}
                    )
                    allocation.planned_target = target
                    allocation.save()
                action.planned_target = target
                action.save(update_fields=["planned_target"])
            quarter = current_quarter(request.user.tenant_id)
            if quarter is not None:
                invalidate_plan_submission(action.goal.office_id, quarter.id)

        if action.title_am:
            save_translation(request.user.tenant_id, "action", action.id, "title", "am", action.title_am)
        if action.goal.title_am:
            save_translation(request.user.tenant_id, "goal", action.goal_id, "title", "am", action.goal.title_am)

        record(
            user=request.user,
            resource="PLAN",
            action="UPDATE",
            entity_id=action.id,
            request=request,
            kind="action",
            office=action.goal.office.name,
            before={**before, "goal": goal_before},
            after={
                "action": action.title,
                "goal": action.goal.title,
                "unit": action.unit.code,
                "target": float(target if target is not None else action.planned_target),
            },
        )
        office = action.goal.office
        cluster = office.cluster
        quarter = current_quarter(request.user.tenant_id)
        weeks = list(quarter.weeks.order_by("sequence")) if quarter else []
        states = {week.id: week_state(week) for week in weeks}
        actuals = (
            {
                actual.week.sequence: actual
                for actual in WeeklyActual.objects.filter(
                    week__quarter=quarter, action_id=action.id
                ).select_related("week")
            }
            if quarter
            else {}
        )
        week_payload = [
            {
                "week_id": week.id,
                "sequence": week.sequence,
                "actual": float(actuals[week.sequence].actual_value) if week.sequence in actuals else 0.0,
                "planned": float(actuals[week.sequence].planned_value) if week.sequence in actuals else 0.0,
                "remark": actuals[week.sequence].variance_remark if week.sequence in actuals else "",
                "status": actuals[week.sequence].approval_status if week.sequence in actuals else "EMPTY",
                "has_record": week.sequence in actuals,
                "state": states[week.id],
                "is_closed": states[week.id] != "open",
                "opens_on": week.starts_on.isoformat(),
                "deadline": week.deadline.isoformat() if week.deadline else None,
            }
            for week in weeks
        ]
        return Response(
            {
                "id": action.id,
                "code": action.code,
                "goal_id": action.goal_id,
                "goal": action.goal.title,
                "goal_am": action.goal.title_am,
                "action": action.title,
                "action_am": action.title_am,
                "vision": getattr(action, "vision", "") or "",
                "vision_am": getattr(action, "vision_am", "") or "",
                "office_id": office.id,
                "office": office.name,
                "office_am": office.name_am,
                "cluster_id": cluster.id,
                "cluster": cluster.name,
                "cluster_am": cluster.name_am,
                "cluster_color": cluster.color,
                "target": float(target if target is not None else action.planned_target),
                "unit": action.unit.symbol,
                "unit_code": action.unit.code,
                "status": action.status,
                "owner": action.owner.label if action.owner else "",
                "weeks": week_payload,
            }
        )

    def delete(self, request, action_id: int):
        if not has_capability(request.user, "PLAN", "DELETE"):
            return Response({"detail": "You cannot delete action items."}, status=403)
        action = self._get(request, action_id)
        if action is None:
            return Response({"detail": "Action item not found in your scope."}, status=404)
        reported = WeeklyActual.objects.filter(action=action).exists()
        force = str(request.query_params.get("force", "")).lower() in {"1", "true", "yes"}
        if reported and not force:
            return Response(
                {"detail": f"{action.title} already has weekly values. Delete with force to erase them."}, status=400
            )
        detail = {
            "action": action.title,
            "goal": action.goal.title,
            "office": action.goal.office.name,
            "unit": action.unit.code,
            "target": float(action.planned_target),
            "reported": reported,
        }
        office_id = action.goal.office_id
        with transaction.atomic():
            action.delete()
            quarter = current_quarter(request.user.tenant_id)
            if quarter is not None:
                invalidate_plan_submission(office_id, quarter.id)
        record(
            user=request.user,
            resource="PLAN",
            action="DELETE",
            entity_id=action_id,
            request=request,
            kind="action",
            before=detail,
        )
        return Response({"deleted": action_id})


class GoalListView(APIView):
    """List goals in the tenant, or create an outcome goal for an office."""

    def get(self, request):
        if not has_capability(request.user, "PLAN", "VIEW"):
            return Response({"detail": "You cannot view outcomes."}, status=403)
        quarter = resolve_quarter(request)
        goals = (
            Goal.objects.filter(tenant_id=request.user.tenant_id)
            .select_related("office__cluster")
            .prefetch_related("actions")
            .order_by("office__name", "code")
        )
        if quarter is not None:
            goals = goals.filter(goal_quarter_q(quarter))
        office_id = request.query_params.get("office")
        if office_id and str(office_id).isdigit():
            goals = goals.filter(office_id=int(office_id))
        cluster_id = request.query_params.get("cluster")
        if cluster_id and str(cluster_id).isdigit():
            goals = goals.filter(office__cluster_id=int(cluster_id))

        goal_copy = translations_by_language("goal")
        return Response(
            [
                {
                    "id": goal.id,
                    "code": goal.code,
                    "title": goal.title,
                    "title_am": goal.title_am,
                    "goal": goal.title,
                    "goal_am": goal.title_am,
                    "status": goal.status,
                    "office_id": goal.office_id,
                    "office": goal.office.name,
                    "office_am": goal.office.name_am,
                    "cluster_id": goal.office.cluster_id,
                    "cluster": goal.office.cluster.name,
                    "action_count": goal.actions.count(),
                    "translations": goal_copy.get(goal.id, {}),
                }
                for goal in goals
                if can_touch_office(request.user, goal.office_id)
            ]
        )

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot create outcomes."}, status=403)
        office_id = request.data.get("office_id")
        if not office_id:
            return Response({"detail": "Office is required.", "field": "office_id"}, status=400)
        try:
            office = Office.objects.get(pk=int(office_id), cluster__tenant_id=request.user.tenant_id)
        except (Office.DoesNotExist, ValueError):
            return Response({"detail": "Invalid office.", "field": "office_id"}, status=400)

        if not can_touch_office(request.user, office.id):
            return Response({"detail": "That office is outside your scope."}, status=403)

        title = str(request.data.get("title") or request.data.get("goal") or "").strip()[:240]
        if not title:
            return Response({"detail": "Goal outcome title is required.", "field": "title"}, status=400)

        title_am = str(request.data.get("title_am") or request.data.get("goal_am") or "").strip()[:240]
        status_val = request.data.get("status", "ACTIVE")
        if status_val not in dict(Goal.STATUSES):
            status_val = "ACTIVE"

        code = str(request.data.get("code") or "").strip()[:24]
        if not code:
            code = f"G-{office.code or office.id}"[:24]
            if Goal.objects.filter(tenant_id=request.user.tenant_id, code=code).exists():
                code = f"G-{office.code or office.id}-{Goal.objects.count() + 1}"[:24]

        quarter_id = request.data.get("quarter_id")
        quarter = (
            Quarter.objects.filter(pk=quarter_id, fiscal_year__tenant_id=request.user.tenant_id).first()
            if quarter_id
            else current_quarter(request.user.tenant_id)
        )
        goal = Goal.objects.create(
            tenant=request.user.tenant,
            office=office,
            quarter=quarter,
            code=code,
            title=title,
            title_am=title_am,
            status=status_val,
        )
        if title_am:
            save_translation(request.user.tenant_id, "goal", goal.id, "title", "am", title_am)

        record(
            user=request.user,
            resource="PLAN",
            action="CREATE",
            entity_id=goal.id,
            request=request,
            kind="goal",
            office=office.name,
            goal=goal.title,
            after={
                "title": goal.title,
                "code": goal.code,
                "status": goal.status,
                "office": office.name,
            },
        )

        return Response(
            {
                "id": goal.id,
                "code": goal.code,
                "title": goal.title,
                "title_am": goal.title_am,
                "goal": goal.title,
                "goal_am": goal.title_am,
                "status": goal.status,
                "office_id": goal.office_id,
                "office": goal.office.name,
                "office_am": goal.office.name_am,
                "cluster_id": goal.office.cluster_id,
                "cluster": goal.office.cluster.name,
                "action_count": 0,
                "translations": translations_by_language("goal").get(goal.id, {}),
            },
            status=201,
        )


class GoalDetailView(APIView):
    """Rename, inspect, or delete an outcome shared by several action items."""

    def get(self, request, goal_id: int):
        if not has_capability(request.user, "PLAN", "VIEW"):
            return Response({"detail": "You cannot view outcomes."}, status=403)
        goal = (
            Goal.objects.filter(pk=goal_id, tenant_id=request.user.tenant_id)
            .select_related("office__cluster")
            .prefetch_related("actions")
            .first()
        )
        if goal is None or not can_touch_office(request.user, goal.office_id):
            return Response({"detail": "Outcome not found in your scope."}, status=404)
        return Response(
            {
                "id": goal.id,
                "code": goal.code,
                "title": goal.title,
                "title_am": goal.title_am,
                "goal": goal.title,
                "goal_am": goal.title_am,
                "status": goal.status,
                "office_id": goal.office_id,
                "office": goal.office.name,
                "office_am": goal.office.name_am,
                "cluster_id": goal.office.cluster_id,
                "cluster": goal.office.cluster.name,
                "action_count": goal.actions.count(),
                "translations": translations_by_language("goal").get(goal.id, {}),
            }
        )

    def patch(self, request, goal_id: int):
        if not has_capability(request.user, "PLAN", "UPDATE"):
            return Response({"detail": "You cannot change outcomes."}, status=403)
        goal = (
            Goal.objects.filter(pk=goal_id, tenant_id=request.user.tenant_id)
            .select_related("office__cluster")
            .prefetch_related("actions")
            .first()
        )
        if goal is None or not can_touch_office(request.user, goal.office_id):
            return Response({"detail": "Outcome not found in your scope."}, status=404)
        before = {"goal": goal.title, "status": goal.status}
        if "goal" in request.data or "title" in request.data:
            title = str(request.data.get("goal") or request.data.get("title") or "").strip()[:240]
            if not title:
                return Response({"detail": "Name the outcome.", "field": "goal"}, status=400)
            goal.title = title
        if "goal_am" in request.data or "title_am" in request.data:
            goal.title_am = str(request.data.get("goal_am") or request.data.get("title_am") or "").strip()[:240]
        if "status" in request.data and request.data.get("status") in dict(Goal.STATUSES):
            goal.status = request.data["status"]
        goal.save()
        quarter = current_quarter(request.user.tenant_id)
        if quarter is not None:
            invalidate_plan_submission(goal.office_id, quarter.id)
        if goal.title_am:
            save_translation(request.user.tenant_id, "goal", goal.id, "title", "am", goal.title_am)
        record(
            user=request.user,
            resource="PLAN",
            action="UPDATE",
            entity_id=goal.id,
            request=request,
            kind="goal",
            office=goal.office.name,
            before=before,
            after={"goal": goal.title, "status": goal.status},
        )
        return Response(
            {
                "id": goal.id,
                "code": goal.code,
                "title": goal.title,
                "title_am": goal.title_am,
                "goal": goal.title,
                "goal_am": goal.title_am,
                "status": goal.status,
                "office_id": goal.office_id,
                "office": goal.office.name,
                "office_am": goal.office.name_am,
                "cluster_id": goal.office.cluster_id,
                "cluster": goal.office.cluster.name,
                "action_count": goal.actions.count(),
                "translations": translations_by_language("goal").get(goal.id, {}),
            }
        )

    def delete(self, request, goal_id: int):
        if not has_capability(request.user, "PLAN", "DELETE"):
            return Response({"detail": "You cannot delete outcomes."}, status=403)
        goal = (
            Goal.objects.filter(pk=goal_id, tenant_id=request.user.tenant_id)
            .select_related("office")
            .first()
        )
        if goal is None or not can_touch_office(request.user, goal.office_id):
            return Response({"detail": "Outcome not found in your scope."}, status=404)

        action_count = goal.actions.count()
        force = str(request.query_params.get("force", "")).lower() in {"1", "true", "yes"}
        if action_count > 0 and not force:
            return Response(
                {
                    "detail": f"Outcome '{goal.title}' has {action_count} job(s) assigned. Delete with force to remove them, or reassign them first."
                },
                status=400,
            )

        goal_title = goal.title
        office_name = goal.office.name
        before = {
            "title": goal.title,
            "code": goal.code,
            "status": goal.status,
            "office": office_name,
            "jobs": action_count,
        }
        with transaction.atomic():
            goal.actions.all().delete()
            goal.delete()
            quarter = current_quarter(request.user.tenant_id)
            if quarter is not None:
                invalidate_plan_submission(goal.office_id, quarter.id)

        record(
            user=request.user,
            resource="PLAN",
            action="DELETE",
            entity_id=goal_id,
            request=request,
            kind="goal",
            office=office_name,
            goal=goal_title,
            before=before,
        )
        return Response({"deleted": goal_id})


class SubmitOptionsView(APIView):
    """Which offices can be submitted for a given week."""

    def get(self, request, week_id: int):
        try:
            week = Week.objects.get(pk=week_id)
        except Week.DoesNotExist:
            return Response({"detail": "Week not found."}, status=404)
        offices = scope_offices(request.user)
        counts = {
            row["action__goal__office_id"]: row["count"]
            for row in WeeklyActual.objects.filter(
                week=week,
                action__goal__office_id__in=offices.values("id"),
                approval_status__in={"DRAFT", "REJECTED"},
            )
            .values("action__goal__office_id")
            .annotate(count=Count("id"))
        }
        return Response(
            {
                "week": week.id,
                "state": week_state(week),
                "closed": week_state(week) != "open",
                "drafts": [
                    {"office_id": office.id, "office": office.name, "drafts": counts.get(office.id, 0)}
                    for office in offices
                ],
            }
        )


class QuarterMigrateView(APIView):
    """Migrate Goal, Objective, and Action Item structure (whole or partial) from a previous Quarter."""

    def post(self, request):
        if not has_capability(request.user, "PLAN", "CREATE"):
            return Response({"detail": "You cannot migrate plans."}, status=403)
        target_qid = request.data.get("target_quarter_id")
        if not target_qid:
            return Response({"detail": "target_quarter_id is required.", "field": "target_quarter_id"}, status=400)
        target_q = Quarter.objects.filter(
            pk=int(target_qid), fiscal_year__tenant_id=request.user.tenant_id
        ).select_related("fiscal_year").first()
        if target_q is None:
            return Response({"detail": "Target quarter not found.", "field": "target_quarter_id"}, status=404)

        source_qid = request.data.get("source_quarter_id")
        if source_qid:
            source_q = Quarter.objects.filter(
                pk=int(source_qid), fiscal_year__tenant_id=request.user.tenant_id
            ).select_related("fiscal_year").first()
        else:
            source_q = (
                Quarter.objects.filter(fiscal_year__tenant_id=request.user.tenant_id)
                .filter(end_date__lt=target_q.start_date)
                .order_by("-end_date")
                .first()
            )
        if source_q is None:
            return Response({"detail": "No previous quarter found to migrate from."}, status=404)

        allowed_office_ids = set(scope_offices(request.user).values_list("id", flat=True))
        src_actions_qs = (
            ActionItem.objects.select_related("goal__office", "unit")
            .filter(goal__tenant_id=request.user.tenant_id, goal__office_id__in=allowed_office_ids)
            .filter(goal_quarter_q(source_q, "goal__"))
            .order_by("goal__office_id", "goal__code", "sort_order", "id")
        )
        raw_action_ids = request.data.get("action_ids")
        if isinstance(raw_action_ids, list) and len(raw_action_ids) > 0:
            clean_ids = [int(x) for x in raw_action_ids if str(x).isdigit()]
            src_actions_qs = src_actions_qs.filter(pk__in=clean_ids)

        src_actions = list(src_actions_qs)
        if not src_actions:
            return Response({"detail": "No source actions selected or found to migrate."}, status=400)

        migrated_goals = 0
        migrated_actions = 0
        with transaction.atomic():
            goal_map: dict[tuple[int, str], Goal] = {
                (g.office_id, g.title.strip().lower()): g
                for g in Goal.objects.filter(tenant_id=request.user.tenant_id, quarter=target_q)
            }
            for src_act in src_actions:
                src_goal = src_act.goal
                g_key = (src_goal.office_id, src_goal.title.strip().lower())
                tgt_goal = goal_map.get(g_key)
                if tgt_goal is None:
                    base_code = f"G-{src_goal.office.code or src_goal.office_id}"[:20]
                    code = base_code
                    suffix = Goal.objects.filter(tenant_id=request.user.tenant_id).count() + 1
                    while Goal.objects.filter(tenant_id=request.user.tenant_id, code=code).exists():
                        code = f"{base_code}-{suffix}"[:24]
                        suffix += 1
                    tgt_goal = Goal.objects.create(
                        tenant_id=request.user.tenant_id,
                        office_id=src_goal.office_id,
                        quarter=target_q,
                        code=code,
                        vision=src_goal.vision,
                        vision_am=src_goal.vision_am,
                        title=src_goal.title,
                        title_am=src_goal.title_am,
                        status="ACTIVE",
                        weight=src_goal.weight,
                    )
                    goal_map[g_key] = tgt_goal
                    migrated_goals += 1

                if ActionItem.objects.filter(goal=tgt_goal, title__iexact=src_act.title).exists():
                    continue
                new_act = ActionItem.objects.create(
                    goal=tgt_goal,
                    execution_level="OFFICE",
                    woreda=None,
                    code=_next_action_code(tgt_goal),
                    vision=src_act.vision,
                    vision_am=src_act.vision_am,
                    title=src_act.title,
                    title_am=src_act.title_am,
                    unit=src_act.unit,
                    planned_target=Decimal("0"),
                    status="ON_TRACK",
                    sort_order=src_act.sort_order,
                )
                PeriodAllocation.objects.create(
                    action=new_act,
                    quarter=target_q,
                    planned_target=Decimal("0"),
                    sort_order=new_act.sort_order,
                )
                migrated_actions += 1

            invalidate_plan_submission(None, target_q.id) if False else None
            for office_id in {a.goal.office_id for a in src_actions}:
                invalidate_plan_submission(office_id, target_q.id)

        return Response(
            {
                "target_quarter_id": target_q.id,
                "source_quarter_id": source_q.id,
                "migrated_goals": migrated_goals,
                "migrated_actions": migrated_actions,
            },
            status=200,
        )
