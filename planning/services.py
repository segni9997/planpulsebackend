"""Business rules for planning, weekly reporting and approvals.

All write paths re-check capability and data scope server-side; the frontend
gating is a convenience, never the authority.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from accounts.i18n import save_translation, translations_by_language
from accounts.models import AuditLog
from accounts.scoping import best_scope, has_capability, office_scope, scope_offices
from organization.models import Office, Woreda

from .ethiopian import (
    MONTHS,
    add_months,
    from_ethiopian,
    month_end,
    month_start,
    next_months,
    to_ethiopian,
)
from .models import (
    ActionItem,
    Approval,
    FiscalYear,
    Month,
    PeriodAllocation,
    PlanSubmission,
    PlanningSettings,
    Quarter,
    StatusThreshold,
    Week,
    WeeklyActual,
    WoredaWeeklyEntry,
)

# Used until a tenant saves its own cut-offs; the reports screen writes the same
# numbers on first read so the editor always opens on a real value.
DEFAULT_GREEN_MIN = 80
DEFAULT_AMBER_MIN = 50
DEFAULT_ON_TRACK_COLOR = "#14958a"
DEFAULT_AT_RISK_COLOR = "#d98b2b"
DEFAULT_LAGGING_COLOR = "#c9453a"

# Field names in the order the API, the settings panel and the workbook use them.
COLOR_FIELDS = ("on_track_color", "at_risk_color", "lagging_color")

ON_TRACK = "on_track"
AT_RISK = "at_risk"
LAGGING = "lagging"


def status_thresholds(tenant_id: int) -> dict:
    """The tenant's colour cut-offs, created on first read."""

    defaults = {
        "green_min": DEFAULT_GREEN_MIN,
        "amber_min": DEFAULT_AMBER_MIN,
        "on_track_color": DEFAULT_ON_TRACK_COLOR,
        "at_risk_color": DEFAULT_AT_RISK_COLOR,
        "lagging_color": DEFAULT_LAGGING_COLOR,
    }
    if not tenant_id:
        return {**defaults, "updated_at": None}
    threshold, _created = StatusThreshold.objects.get_or_create(
        tenant_id=tenant_id, defaults=defaults
    )
    return {
        "green_min": threshold.green_min,
        "amber_min": threshold.amber_min,
        "on_track_color": threshold.on_track_color,
        "at_risk_color": threshold.at_risk_color,
        "lagging_color": threshold.lagging_color,
        "updated_at": threshold.updated_at.isoformat() if threshold.updated_at else None,
    }


def status_for(percent: float, thresholds: dict) -> str:
    """Turn a completion percentage into the colour every report shares."""

    if percent >= thresholds["green_min"]:
        return ON_TRACK
    if percent >= thresholds["amber_min"]:
        return AT_RISK
    return LAGGING


def current_quarter(tenant_id: int, today: date | None = None) -> Quarter | None:
    """The quarter the calendar itself says we are in.

    The dates decide, not a flag: a quarter that opens on Hamle 1 is the current
    one from that morning, and the workspace rolls on to the next quarter the
    day it starts, nobody pressing anything. The one exception is a quarter
    opened by hand ("Report on this"), which lets a plan start reporting before
    its first week opens; that only holds while the quarter is still running, so
    a forgotten flag can never sit on the dashboard for ever.

    With no quarter covering today the next one to open wins (a workspace can be
    ahead of its calendar), and failing that the last quarter that ran.
    """

    today = today or timezone.localdate()
    quarters = Quarter.objects.filter(fiscal_year__tenant_id=tenant_id).select_related("fiscal_year")

    pinned = quarters.filter(is_active=True, end_date__gte=today).order_by("start_date").first()
    if pinned is not None:
        return pinned

    covering = (
        quarters.filter(start_date__lte=today, end_date__gte=today)
        .order_by("start_date", "sequence")
        .first()
    )
    if covering is not None:
        return covering

    upcoming = quarters.filter(start_date__gt=today).order_by("start_date").first()
    if upcoming is not None:
        return upcoming

    return quarters.order_by("-end_date").first()


# ---------------------------------------------------------------------------
# Calendar settings: how the workspace shapes years, quarters and weeks.
# ---------------------------------------------------------------------------

DEFAULT_YEAR_START_MONTH = 1
DEFAULT_YEAR_START_DAY = 1
DEFAULT_QUARTERS_PER_YEAR = 4
DEFAULT_DEADLINE_HOUR = 23

# Weeks follow the months: week 1 of a month opens on its first day, week 4
# closes on its last. Four weeks of seven days plus the two days a 30-day month
# has left over — the last week takes them. That is the whole rule, so a
# three-month quarter always holds twelve weeks.
WEEKS_PER_MONTH = 4
WEEK_BLOCK = 7

# Bounded on purpose: a year that opens on day 33 is a typo, not a policy.
SETTING_LIMITS = {
    "year_start_month": (1, 12),
    "year_start_day": (1, 30),
    "quarters_per_year": (1, 6),
    "deadline_hour": (0, 23),
}


def settings_defaults() -> dict:
    return {
        "year_start_month": DEFAULT_YEAR_START_MONTH,
        "year_start_day": DEFAULT_YEAR_START_DAY,
        "quarters_per_year": DEFAULT_QUARTERS_PER_YEAR,
        "deadline_hour": DEFAULT_DEADLINE_HOUR,
    }


def planning_settings(tenant_id: int) -> dict:
    """The tenant's calendar shape, created on first read."""

    defaults = settings_defaults()
    if not tenant_id:
        return {**defaults, "updated_at": None}
    row, _created = PlanningSettings.objects.get_or_create(
        tenant_id=tenant_id, defaults=defaults
    )
    return {
        **{field: getattr(row, field) for field in SETTING_LIMITS},
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def fiscal_year_dates(year: int, settings: dict) -> tuple[date, date]:
    """First and last day of the fiscal year the calendar calls `year`.

    A fiscal year takes the name of the Ethiopian calendar year it belongs to,
    the one that opens inside it: budget year 2019 runs from Hamle 1, 2018 to
    Sene 30, 2019, and September is when it changes number, not when it starts.
    A year that opens in Meskerem or later already sits inside its own named
    year; one that opens in Hamle, Nehase or Pagume starts in the tail of the
    year before and rolls over into it.
    """

    month = int(settings["year_start_month"])
    day = int(settings["year_start_day"])
    opening_year = year - 1 if month >= 11 else year
    return (
        from_ethiopian(opening_year, month, day),
        from_ethiopian(opening_year + 1, month, day) - timedelta(days=1),
    )


def latest_fiscal_year(tenant_id: int) -> FiscalYear | None:
    return FiscalYear.objects.filter(tenant_id=tenant_id).order_by("-year").first()


def ensure_fiscal_year(tenant_id: int, year: int, settings: dict | None = None) -> FiscalYear:
    """The year row for `year`, written with the settings' dates when missing.

    A year is never created on its own: adding its first quarter writes it, so a
    workspace that starts in the middle of a year still gets a real row to hang
    its quarters on.
    """

    settings = settings or planning_settings(tenant_id)
    fiscal_year = FiscalYear.objects.filter(tenant_id=tenant_id, year=year).first()
    if fiscal_year is not None:
        return fiscal_year
    start, end = fiscal_year_dates(year, settings)
    return FiscalYear.objects.create(
        tenant_id=tenant_id,
        year=year,
        label=f"Fiscal year {year}",
        start_date=start,
        end_date=end,
        # The first year in a workspace becomes the active one, the same rule the
        # management command applies, so a fresh tenant is never left without a
        # dashboard quarter.
        is_active=not FiscalYear.objects.filter(tenant_id=tenant_id, is_active=True).exists(),
    )


def next_quarter_start(tenant_id: int) -> date:
    """The first day of the month after the newest quarter.

    Quarters are runs of whole months now, so the next one opens on day 1 of the
    month that follows the last quarter's final month — never a weekday snap,
    which would leave a gap or cut a month in half.
    """

    latest = Quarter.objects.filter(fiscal_year__tenant_id=tenant_id).order_by("-end_date").first()
    if latest is None:
        return month_start(timezone.localdate())
    return add_months(latest.end_date, 1)


def suggest_quarter(tenant_id: int, settings: dict | None = None) -> dict:
    """What the next quarter would look like, without writing anything."""

    settings = settings or planning_settings(tenant_id)
    fiscal_year = latest_fiscal_year(tenant_id)
    latest = fiscal_year.quarters.order_by("-sequence").first() if fiscal_year else None
    sequence = (latest.sequence + 1) if latest else 1
    start = next_quarter_start(tenant_id)
    months = next_months(start)
    return {
        "year": fiscal_year.year if fiscal_year else to_ethiopian(timezone.localdate())[0],
        "sequence": sequence,
        "start": start.isoformat(),
        # The quarter runs to the last day of its third month, whatever the week
        # count says: the months are the calendar, the weeks are how they are read.
        "end": (add_months(start, len(months)) - timedelta(days=1)).isoformat(),
        "weeks": len(months) * WEEKS_PER_MONTH,
        "months": [name for name, _am, _om in months],
    }


def resolve_months(start: date, names: list[str] | None = None) -> list[tuple[str, str, str]]:
    """Three Ethiopian months, either named or read off the start date."""

    if not names:
        return next_months(start)
    found = []
    for name in names:
        match = next((item for item in MONTHS if item[0].lower() == str(name).strip().lower()), None)
        if match is None:
            raise ValueError(f"Unknown month “{name}”.")
        found.append(match)
    if len(found) != 3:
        raise ValueError("Name exactly three months, for example Tir,Yekatit,Megabit.")
    return found


def ordinal(number: int) -> str:
    if 10 <= number % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{suffix}"


@transaction.atomic
def create_quarter_structure(
    *,
    fiscal_year: FiscalYear,
    sequence: int,
    start: date,
    end: date,
    months: list[tuple[str, str, str]],
    label: str | None = None,
    cycle_label: str | None = None,
    activate: bool = False,
    settings: dict | None = None,
) -> Quarter:
    """Write one quarter with its months and weeks in a single transaction."""

    settings = settings or planning_settings(fiscal_year.tenant_id)
    deadline_hour = int(settings["deadline_hour"])

    if activate:
        Quarter.objects.filter(fiscal_year=fiscal_year).update(is_active=False)
        FiscalYear.objects.filter(tenant_id=fiscal_year.tenant_id).exclude(
            pk=fiscal_year.pk
        ).update(is_active=False)
        fiscal_year.is_active = True
        fiscal_year.save(update_fields=["is_active"])

    quarter = Quarter.objects.create(
        fiscal_year=fiscal_year,
        sequence=sequence,
        label=label or f"Quarter {sequence}",
        cycle_label=cycle_label or f"{ordinal(sequence)} 90-day cycle",
        start_date=start,
        end_date=end,
        is_active=activate
        or not Quarter.objects.filter(is_active=True, fiscal_year__tenant_id=fiscal_year.tenant_id).exists(),
    )

    month_rows = [
        Month.objects.create(quarter=quarter, sequence=index + 1, name=name, name_am=name_am)
        for index, (name, name_am, _om) in enumerate(months)
    ]
    # The calendar headers read from the translation table, so a new quarter
    # arrives already translated instead of falling back to English names.
    for month, (name, name_am, name_om) in zip(month_rows, months):
        save_translation(fiscal_year.tenant_id, "month", month.id, "name", "am", name_am)
        save_translation(fiscal_year.tenant_id, "month", month.id, "name", "om", name_om)

    # Weeks follow the months: week 1 of a month opens on its first day and the
    # last week of a month takes whatever days are left (22-30 in a 30-day
    # month). A quarter that opens mid-month begins with a short week instead of
    # leaving a gap, so every reporting week still ends before the next opens.
    blocks = WEEKS_PER_MONTH
    sequence = 0
    for index, month_row in enumerate(month_rows):
        first = add_months(start, index)
        last = month_end(first)
        for block in range(blocks):
            week_start = first + timedelta(days=block * WEEK_BLOCK)
            if week_start > last or week_start > end:
                break
            week_end = (
                last
                if block == blocks - 1
                else week_start + timedelta(days=WEEK_BLOCK - 1)
            )
            week_start = max(week_start, start)
            week_end = min(week_end, end)
            if week_end < week_start:
                continue
            sequence += 1
            naive = datetime.combine(week_end, time(deadline_hour, 59, 59))
            Week.objects.create(
                quarter=quarter,
                month=month_row,
                sequence=sequence,
                month_week=block + 1,
                starts_on=week_start,
                ends_on=week_end,
                deadline=timezone.make_aware(naive, timezone.get_current_timezone()),
            )
    return quarter


def quarter_weeks(quarter: Quarter):
    return list(quarter.weeks.select_related("month").order_by("sequence"))


# A week is only writable while today falls inside its date range. Past weeks are
# closed automatically; future weeks stay locked until their month block opens.
WEEK_OPEN = "open"
WEEK_CLOSED = "closed"
WEEK_UPCOMING = "upcoming"


def week_state(week: Week, today=None) -> str:
    """Resolve the lifecycle state of a week from its dates.

    `is_closed` / `is_locked` remain available for an explicit early close, but
    the calendar is the authority: nothing can be written to a past week.
    """

    today = today or timezone.localdate()
    if week.is_locked:
        return WEEK_CLOSED
    if week.is_closed or today > week.ends_on:
        return WEEK_CLOSED
    if today < week.starts_on:
        return WEEK_UPCOMING
    return WEEK_OPEN


def open_week(weeks: list[Week], today=None) -> Week | None:
    for week in weeks:
        if week_state(week, today) == WEEK_OPEN:
            return week
    return None


def current_week_sequence(weeks: list[Week], today=None) -> int:
    """Sequence of the open week, else the next week that will open."""

    active = open_week(weeks, today)
    if active is not None:
        return active.sequence
    upcoming = [week.sequence for week in weeks if week_state(week, today) == WEEK_UPCOMING]
    if upcoming:
        return min(upcoming)
    return weeks[-1].sequence if weeks else 1


def week_of_quarter(quarter: Quarter, today: date | None = None) -> int:
    """Which week of a quarter a day falls in, read off the week rows.

    Weeks follow the months, so the blocks are not all seven days and counting
    from the quarter's first day would drift. The row whose dates hold the day
    is the answer; a week that was closed or locked early is still the week its
    dates fall in, which is why the calendar header shows this number rather
    than the open week's sequence.
    """

    today = today or timezone.localdate()
    weeks = list(quarter.weeks.order_by("sequence"))
    if not weeks:
        return 1
    for week in weeks:
        if week.starts_on <= today <= week.ends_on:
            return week.sequence
    return weeks[0].sequence if today < weeks[0].starts_on else weeks[-1].sequence


def goal_quarter_q(quarter: Quarter, prefix: str = ""):
    """Scope Goals by quarter: legacy null-quarter Goals remain in Q1/Q2 of the active fiscal year."""
    from django.db.models import Q

    if quarter.sequence <= 2 and quarter.fiscal_year.is_active:
        return Q(**{f"{prefix}quarter": quarter}) | Q(**{f"{prefix}quarter__isnull": True})
    return Q(**{f"{prefix}quarter": quarter})


def scoped_actions(user, quarter: Quarter, *, office_id=None, cluster_id=None, subcity_id=None, search=None):
    queryset = (
        ActionItem.objects.select_related("goal__office__cluster", "unit", "owner")
        .filter(goal__tenant_id=quarter.fiscal_year.tenant_id, goal__status="ACTIVE")
        .filter(goal_quarter_q(quarter, "goal__"))
        .filter(goal__office_id__in=scope_offices(user).values("id"))
    )
    if office_id:
        queryset = queryset.filter(goal__office_id=office_id)
    if cluster_id:
        queryset = queryset.filter(goal__office__cluster_id=cluster_id)
    if subcity_id:
        queryset = queryset.filter(goal__office__cluster__subcity_id=subcity_id)
    if search:
        queryset = queryset.filter(search_filter(search, quarter))
    return queryset


def search_filter(needle: str, quarter: Quarter):
    from django.db.models import Q

    needle = needle.strip()
    return (
        Q(title__icontains=needle)
        | Q(title_am__icontains=needle)
        | Q(goal__title__icontains=needle)
        | Q(goal__title_am__icontains=needle)
        | Q(goal__office__name__icontains=needle)
        | Q(goal__office__name_am__icontains=needle)
        | Q(goal__office__cluster__name__icontains=needle)
        | Q(allocations__quarter=quarter, allocations__tags__icontains=needle)
    )


def action_rows(user, quarter: Quarter, **filters) -> list[dict]:
    """Serialize actions with a full 12-week actual grid."""

    actions = list(scoped_actions(user, quarter, **filters))
    action_ids = [action.id for action in actions]
    weeks = quarter_weeks(quarter)
    states = {week.id: week_state(week) for week in weeks}

    allocations = {
        allocation.action_id: allocation
        for allocation in PeriodAllocation.objects.filter(quarter=quarter, action_id__in=action_ids)
    }
    actuals = {
        (actual.action_id, actual.week.sequence): actual
        for actual in WeeklyActual.objects.filter(
            week__quarter=quarter, action_id__in=action_ids
        ).select_related("week")
    }
    woreda_entries_raw = list(
        WoredaWeeklyEntry.objects.filter(week__quarter=quarter, action_id__in=action_ids)
        .select_related("woreda", "week")
        .order_by("woreda__name", "week__sequence")
    )
    woreda_entry_map: dict[int, dict[int, dict]] = {}
    for entry in woreda_entries_raw:
        by_w = woreda_entry_map.setdefault(entry.action_id, {})
        wb = by_w.setdefault(
            entry.woreda_id,
            {
                "woreda_id": entry.woreda_id,
                "woreda": entry.woreda.name,
                "woreda_am": entry.woreda.name_am,
                "by_seq": {},
            },
        )
        wb["by_seq"][entry.week.sequence] = {
            "week_id": entry.week_id,
            "sequence": entry.week.sequence,
            "planned": float(entry.planned_value),
            "actual": float(entry.actual_value),
            "remark": entry.variance_remark,
        }

    rows = []
    goal_copy = translations_by_language("goal")
    action_copy = translations_by_language("action")
    office_copy = translations_by_language("office")
    cluster_copy = translations_by_language("cluster")
    for action in actions:
        office = action.goal.office
        cluster = office.cluster
        week_payload = []
        for week in weeks:
            actual = actuals.get((action.id, week.sequence))
            week_payload.append(
                {
                    "week_id": week.id,
                    "sequence": week.sequence,
                    "actual": float(actual.actual_value) if actual else 0.0,
                    "planned": float(actual.planned_value) if actual else 0.0,
                    "remark": actual.variance_remark if actual else "",
                    "status": actual.approval_status if actual else "EMPTY",
                    "has_record": actual is not None,
                    "state": states[week.id],
                    "is_closed": states[week.id] != WEEK_OPEN,
                    "locked": week.is_locked,
                    "opens_on": week.starts_on.isoformat(),
                    "deadline": week.deadline.isoformat() if week.deadline else None,
                }
            )
        rows.append(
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
                "execution_level": action.execution_level,
                "woreda_id": action.woreda_id,
                "woreda": action.woreda.name if action.woreda_id else "",
                "woreda_am": action.woreda.name_am if action.woreda_id else "",
                "cluster_id": cluster.id,
                "cluster": cluster.name,
                "cluster_am": cluster.name_am,
                "cluster_color": cluster.color,
                "target": float(
                    allocations[action.id].planned_target
                    if action.id in allocations
                    else action.planned_target
                ),
                "tags": allocations[action.id].tags if action.id in allocations else "",
                "unit": action.unit.symbol,
                "unit_code": action.unit.code,
                "status": action.status,
                "owner": action.owner.label if action.owner else "",
                "translations": {
                    "goal": goal_copy.get(action.goal_id, {}),
                    "action": action_copy.get(action.id, {}),
                    "office": office_copy.get(office.id, {}),
                    "cluster": cluster_copy.get(cluster.id, {}),
                },
                "weeks": week_payload,
                "has_woreda_breakdown": action.id in woreda_entry_map,
                "activated_woreda_ids": list(woreda_entry_map.get(action.id, {}).keys()),
                "woreda_entries": [
                    {
                        "woreda_id": wb["woreda_id"],
                        "woreda": wb["woreda"],
                        "woreda_am": wb["woreda_am"],
                        "weeks": [
                            wb["by_seq"].get(
                                w.sequence,
                                {
                                    "week_id": w.id,
                                    "sequence": w.sequence,
                                    "planned": 0.0,
                                    "actual": 0.0,
                                    "remark": "",
                                },
                            )
                            for w in weeks
                        ],
                    }
                    for wb in woreda_entry_map.get(action.id, {}).values()
                ],
            }
        )
    return rows


def _to_decimal(raw) -> Decimal:
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("Actual values must be numeric.") from exc
    if value < 0:
        raise ValidationError("Actual values cannot be negative.")
    if value > Decimal("1000000000"):
        raise ValidationError("Actual value is too large.")
    return value.quantize(Decimal("0.01"))


@transaction.atomic
def save_woreda_entries(user, items: list[dict]) -> list[WoredaWeeklyEntry]:
    """Save per-Woreda weekly plan/actual entries and roll up sums into parent WeeklyActual."""
    if not items:
        return []
    can_edit_plan = has_capability(user, "PLAN", "CREATE", "UPDATE")
    can_edit_actual = has_capability(user, "WEEKLY_ACTUAL", "CREATE", "UPDATE")
    if not (can_edit_plan or can_edit_actual):
        raise PermissionDenied("You cannot edit Woreda plan or weekly actual entries.")

    scope = office_scope(user)
    can_edit_past = has_capability(user, "WEEKLY_ACTUAL", "EDIT_PAST")
    saved: list[WoredaWeeklyEntry] = []
    affected_pairs: dict[tuple[int, int], tuple[ActionItem, Week, bool, bool]] = {}

    for idx, item in enumerate(items, start=1):
        try:
            action = ActionItem.objects.select_related("goal__office").get(pk=item.get("action_id"))
            woreda = Woreda.objects.get(pk=item.get("woreda_id"))
            week = Week.objects.select_related("quarter").get(pk=item.get("week_id"))
        except (ActionItem.DoesNotExist, Woreda.DoesNotExist, Week.DoesNotExist) as exc:
            raise ValidationError(f"Row {idx}: unknown action, woreda, or week.") from exc

        if action.goal.office.tenant_id != user.tenant_id or woreda.tenant_id != user.tenant_id:
            raise PermissionDenied(f"Row {idx}: record belongs to another tenant.")
        if not scope.allows(action.goal.office_id):
            raise PermissionDenied(f"Row {idx}: {action.goal.office.name} is outside your scope.")
        if woreda.office_id != action.goal.office_id:
            raise ValidationError(f"Row {idx}: Woreda '{woreda.name}' does not belong to {action.goal.office.name}.")

        has_plan = "planned_value" in item and item.get("planned_value") is not None
        has_actual = "actual_value" in item and item.get("actual_value") is not None
        if has_plan and not can_edit_plan:
            raise PermissionDenied("You cannot edit Woreda plan targets.")
        if has_actual and not can_edit_actual:
            raise PermissionDenied("You cannot edit Woreda weekly actuals.")

        if has_actual:
            state = week_state(week)
            if week.is_locked:
                raise ValidationError(f"Row {idx}: week {week.sequence} is locked.")
            if state == WEEK_CLOSED and not can_edit_past:
                raise ValidationError(f"Row {idx}: week {week.sequence} is closed.")
            if state == WEEK_UPCOMING:
                raise ValidationError(f"Row {idx}: week {week.sequence} opens on {week.starts_on.isoformat()}.")

        entry, _ = WoredaWeeklyEntry.objects.select_for_update().get_or_create(
            action=action,
            woreda=woreda,
            week=week,
        )
        if has_plan:
            entry.planned_value = _to_decimal(item.get("planned_value"))
        if has_actual:
            entry.actual_value = _to_decimal(item.get("actual_value"))
        if "variance_remark" in item and item.get("variance_remark") is not None:
            entry.variance_remark = str(item.get("variance_remark"))[:500]
        entry.updated_by = user
        entry.save()
        saved.append(entry)

        prev = affected_pairs.get((action.id, week.id))
        affected_pairs[(action.id, week.id)] = (
            action,
            week,
            (prev[2] if prev else False) or has_plan,
            (prev[3] if prev else False) or has_actual,
        )

    # Roll up Woreda sums into parent WeeklyActual (prevents double-counting)
    for (action_id, week_id), (action, week, touch_plan, touch_actual) in affected_pairs.items():
        agg = WoredaWeeklyEntry.objects.filter(action_id=action_id, week_id=week_id).aggregate(
            total_plan=Sum("planned_value"),
            total_actual=Sum("actual_value"),
        )
        parent, _ = WeeklyActual.objects.select_for_update().get_or_create(
            action=action,
            week=week,
            defaults={"planned_value": Decimal("0"), "actual_value": Decimal("0")},
        )
        if touch_plan:
            parent.planned_value = agg["total_plan"] or Decimal("0")
        if touch_actual:
            parent.actual_value = agg["total_actual"] or Decimal("0")
            if parent.approval_status in {"SUBMITTED", "APPROVED", "REJECTED"}:
                parent.approval_status = "DRAFT"
        parent.save()

    # If quarterly plan targets changed via Woreda breakdown, sync parent PeriodAllocation & ActionItem target
    touched_plan_actions = {(action.id, week.quarter_id): action for action, week, touch_plan, _ in affected_pairs.values() if touch_plan}
    for (action_id, quarter_id), action in touched_plan_actions.items():
        q_plan_sum = WeeklyActual.objects.filter(action_id=action_id, week__quarter_id=quarter_id).aggregate(
            total=Sum("planned_value")
        )["total"] or Decimal("0")
        PeriodAllocation.objects.update_or_create(
            action=action,
            quarter_id=quarter_id,
            defaults={"planned_target": q_plan_sum},
        )
        action.planned_target = q_plan_sum
        action.save(update_fields=["planned_target"])

    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="WOREDA",
        action="UPDATE",
        entity_id=f"woreda-entries:{len(saved)}",
        payload={"count": len(saved)},
    )
    return saved


@transaction.atomic
def upsert_actuals(user, items: list[dict]) -> list[WeeklyActual]:
    """Validate every row first, then persist as drafts in one transaction."""

    if not items:
        raise ValidationError("No actuals were provided.")
    can_edit_actuals = has_capability(user, "WEEKLY_ACTUAL", "CREATE", "UPDATE")
    can_edit_plan = has_capability(user, "PLAN", "CREATE", "UPDATE")
    if not (can_edit_actuals or can_edit_plan):
        raise PermissionDenied("You cannot edit weekly actuals or plan targets.")

    # Holders of WEEKLY_ACTUAL/EDIT_PAST may correct closed weeks on purpose.
    # Everything still goes through the same validation, scope check and audit.
    can_edit_past = has_capability(user, "WEEKLY_ACTUAL", "EDIT_PAST")
    scope = office_scope(user)
    prepared: list[tuple[ActionItem, Week, Decimal | None, str, Decimal | None]] = []
    errors: list[str] = []

    for index, item in enumerate(items, start=1):
        try:
            action = ActionItem.objects.select_related("goal__office").get(pk=item.get("action_id"))
            week = Week.objects.select_related("quarter").get(pk=item.get("week_id"))
        except (ActionItem.DoesNotExist, Week.DoesNotExist):
            errors.append(f"Row {index}: unknown action or week.")
            continue
        if action.goal.office.tenant_id != user.tenant_id:
            errors.append(f"Row {index}: action belongs to another tenant.")
            continue
        if not scope.allows(action.goal.office_id):
            errors.append(f"Row {index}: {action.goal.office.name} is outside your visibility scope.")
            continue
        state = week_state(week)
        is_plan_target_edit = ("planned_value" in item or "planned" in item) and (
            "actual_value" not in item or item.get("actual_value") is None
        )
        # A locked week is frozen for actual reporting for everyone, including
        # “Edit past weeks” holders and super administrators; 90-day plan target
        # edits remain governed by plan permissions.
        if not is_plan_target_edit and week.is_locked:
            errors.append(f"Row {index}: week {week.sequence} is locked.")
            continue
        if not is_plan_target_edit:
            if state == WEEK_CLOSED and not can_edit_past:
                errors.append(f"Row {index}: week {week.sequence} is closed and can no longer change.")
                continue
            if state == WEEK_UPCOMING:
                errors.append(
                    f"Row {index}: week {week.sequence} opens on {week.starts_on.isoformat()}."
                )
                continue
        value = None
        if "actual_value" in item and item.get("actual_value") is not None:
            try:
                value = _to_decimal(item.get("actual_value"))
            except ValidationError as exc:
                errors.append(f"Row {index}: {exc.messages[0]}")
                continue
        remark = str(item.get("variance_remark") or "")[:500]
        planned_val = None
        if "planned_value" in item or "planned" in item:
            try:
                raw_plan = item.get("planned_value", item.get("planned"))
                if raw_plan is not None:
                    planned_val = _to_decimal(raw_plan)
            except ValidationError:
                pass
        prepared.append((action, week, value, remark, planned_val))

    if errors:
        raise ValidationError(errors)

    affected_actions = {}
    for action, week, _value, _remark, planned_val in prepared:
        if planned_val is not None:
            affected_actions.setdefault((action.id, week.quarter_id), {})[week.id] = planned_val

    plan_errors = []
    for (action_id, quarter_id), week_plans in affected_actions.items():
        action = ActionItem.objects.select_related("goal").get(pk=action_id)
        allocation = PeriodAllocation.objects.filter(action_id=action_id, quarter_id=quarter_id).first()
        target = allocation.planned_target if allocation else action.planned_target
        existing = {
            week_id: planned
            for week_id, planned in WeeklyActual.objects.filter(
                action_id=action_id,
                week__quarter_id=quarter_id,
            ).values_list("week_id", "planned_value")
        }
        existing.update(week_plans)
        planned = sum(existing.values(), Decimal("0"))
        if abs(planned - target) > Decimal("0.01"):
            plan_errors.append(
                f"{action.title}: weekly plan total {planned} must equal quarter target {target}."
            )
    if plan_errors:
        raise ValidationError(plan_errors[:15])

    saved: list[WeeklyActual] = []
    # One audit row covers the whole sheet, so it has to carry the rows that
    # moved: an action, its week and the two values the screen can compare.
    rows: list[dict] = []
    for action, week, value, remark, planned_val in prepared:
        actual, created = WeeklyActual.objects.select_for_update().get_or_create(
            action=action,
            week=week,
            defaults={
                "actual_value": value if value is not None else Decimal("0"),
                "planned_value": planned_val or Decimal("0"),
            },
        )
        before = None if created else float(actual.actual_value)
        if planned_val is not None:
            actual.planned_value = planned_val
            invalidate_plan_submission(action.goal.office_id, week.quarter_id)
        if value is not None:
            actual.actual_value = value
        if remark:
            actual.variance_remark = remark
        reopened = actual.approval_status in {"SUBMITTED", "APPROVED"}
        if value is not None and reopened and not (user.is_superuser or can_edit_past):
            raise ValidationError(
                f"Week {week.sequence} for {action.title} is already submitted and cannot be edited."
            )
        if value is not None and (reopened or actual.approval_status == "REJECTED"):
            actual.approval_status = "DRAFT"
        actual.save()
        saved.append(actual)
        rows.append(
            {
                "action": action.title,
                "office": action.goal.office.name,
                "week": week.sequence,
                "before": before,
                "after": float(value if value is not None else actual.actual_value),
                "created": created,
            }
        )
        closed_week = (week_state(week) == WEEK_CLOSED)
        if closed_week:
            AuditLog.objects.create(
                tenant_id=user.tenant_id,
                actor=user,
                resource="WEEKLY_ACTUAL",
                action="EDIT_PAST",
                entity_id=f"{action.code}/week:{week.sequence}",
                payload={
                    "action": action.title,
                    "office": action.goal.office.name,
                    "week": week.sequence,
                    "before": before,
                    "after": float(value if value is not None else actual.actual_value),
                    "reopened": reopened,
                },
            )

    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="WEEKLY_ACTUAL",
        action="UPDATE",
        entity_id="bulk",
        payload={
            "count": len(saved),
            "created": sum(1 for row in rows if row["created"]),
            "updated": sum(1 for row in rows if not row["created"]),
            "office": ", ".join(sorted({row["office"] for row in rows}))[:200],
            "items": rows[:20],
            "truncated": max(0, len(rows) - 20),
        },
    )
    return saved


def invalidate_plan_submission(office_id: int, quarter_id: int) -> None:
    PlanSubmission.objects.filter(office_id=office_id, quarter_id=quarter_id).exclude(
        status="DRAFT"
    ).update(status="DRAFT")


@transaction.atomic
def submit_plan(user, office_id: int, quarter: Quarter) -> PlanSubmission:
    if not (has_capability(user, "PLAN", "SUBMIT") or has_capability(user, "PLAN", "UPDATE")):
        raise PermissionDenied("You cannot submit plans.")
    if quarter.fiscal_year.tenant_id != user.tenant_id:
        raise ValidationError("Quarter not found.")
    if not office_scope(user).allows(office_id):
        raise PermissionDenied("This office is outside your plan scope.")

    office = Office.objects.filter(pk=office_id, tenant_id=user.tenant_id).first()
    if office is None:
        raise ValidationError("Office not found.")
    actions = list(scoped_actions(user, quarter, office_id=office_id))
    if not actions:
        raise ValidationError("There are no plan actions for this office and quarter.")

    allocations = {
        allocation.action_id: allocation.planned_target
        for allocation in PeriodAllocation.objects.filter(quarter=quarter, action_id__in=[a.id for a in actions])
    }
    errors = []
    for action in actions:
        target = allocations.get(action.id, action.planned_target)
        planned = sum(
            WeeklyActual.objects.filter(action=action, week__quarter=quarter).values_list("planned_value", flat=True),
            Decimal("0"),
        )
        if planned != target:
            errors.append(f"{action.title}: weekly plan total {planned} must equal quarter target {target}.")
    if errors:
        raise ValidationError(errors[:15])

    submission, _ = PlanSubmission.objects.get_or_create(office=office, quarter=quarter)
    if submission.status in {"PENDING", "APPROVED"}:
        return submission

    now = timezone.now()
    submission.status = "PENDING"
    submission.submitted_by = user
    submission.submitted_at = now
    submission.decided_by = None
    submission.decided_at = None
    submission.note = ""
    submission.save()
    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="PLAN",
        action="SUBMIT",
        entity_id=f"quarter:{quarter.id}/office:{office.id}",
        payload={"office": office.name, "quarter": quarter.label, "actions": len(actions)},
    )
    return submission


@transaction.atomic
def decide_plan_submission(user, submission: PlanSubmission, decision: str, note: str = "") -> PlanSubmission:
    capability = "APPROVE" if decision == "APPROVE" else "REJECT"
    if not has_capability(user, "APPROVAL", capability):
        raise PermissionDenied(f"You cannot {decision.lower()} plans.")
    if submission.submitted_by_id == user.id:
        raise PermissionDenied("A different reviewer must decide this plan.")
    if not office_scope(user).allows(submission.office_id):
        raise PermissionDenied("This plan is outside your review scope.")
    if submission.status != "PENDING":
        raise ValidationError("This plan has already been decided.")
    if decision == "REJECT" and not note.strip():
        raise ValidationError("A short reason is required when returning a plan.")

    submission.status = "APPROVED" if decision == "APPROVE" else "REJECTED"
    submission.decided_by = user
    submission.decided_at = timezone.now()
    submission.note = note[:500]
    submission.save(update_fields=["status", "decided_by", "decided_at", "note"])
    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="APPROVAL",
        action=capability,
        entity_id=f"plan:{submission.id}",
        payload={
            "office": submission.office.name,
            "quarter": submission.quarter.label,
            "note": submission.note,
        },
    )
    return submission


@transaction.atomic
def submit_week(user, week: Week, office_id: int) -> int:
    """Move every draft of one office/week into the approval queue."""

    if not has_capability(user, "WEEKLY_ACTUAL", "SUBMIT"):
        raise PermissionDenied("You cannot submit weekly updates.")
    if not office_scope(user).allows(office_id):
        raise PermissionDenied("That office is outside your visibility scope.")
    state = week_state(week)
    if week.is_locked:
        raise ValidationError(f"Week {week.sequence} is locked.")
    if state == WEEK_CLOSED and not has_capability(user, "WEEKLY_ACTUAL", "EDIT_PAST"):
        raise ValidationError(f"Week {week.sequence} is closed.")
    if state == WEEK_UPCOMING:
        raise ValidationError(f"Week {week.sequence} opens on {week.starts_on.isoformat()}.")

    pending = (
        WeeklyActual.objects.select_for_update()
        .select_related("action__goal__office")
        .filter(
            week=week, action__goal__office_id=office_id, approval_status__in={"DRAFT", "REJECTED"}
        )
    )
    if not pending.exists():
        raise ValidationError("There are no draft actuals to submit for this office and week.")

    now = timezone.now()
    count = 0
    titles: list[str] = []
    office_name = ""
    for actual in pending:
        actual.approval_status = "SUBMITTED"
        actual.submitted_by = user
        actual.submitted_at = now
        actual.save(update_fields=["approval_status", "submitted_by", "submitted_at", "updated_at"])
        Approval.objects.update_or_create(
            actual=actual,
            defaults={
                "status": "PENDING",
                "submitted_by": user,
                "submitted_at": now,
                "decided_by": None,
                "decided_at": None,
                "note": "",
            },
        )
        count += 1
        titles.append(actual.action.title)
        office_name = actual.action.goal.office.name

    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="WEEKLY_ACTUAL",
        action="SUBMIT",
        entity_id=f"week:{week.id}/office:{office_id}",
        payload={
            "office": office_name,
            "week": week.sequence,
            "count": count,
            "actions": titles[:12],
            "truncated": max(0, len(titles) - 12),
        },
    )
    return count


@transaction.atomic
def decide_approval(user, approval: Approval, decision: str, note: str = "") -> Approval:
    capability = "APPROVE" if decision == "APPROVE" else "REJECT"
    if not has_capability(user, "APPROVAL", capability):
        raise PermissionDenied(f"You cannot {decision.lower()} weekly updates.")
    office_id = approval.actual.action.goal.office_id
    if not office_scope(user).allows(office_id):
        raise PermissionDenied("This submission is outside your review scope.")
    if approval.status != "PENDING":
        raise ValidationError("This submission has already been decided.")

    now = timezone.now()
    actual = approval.actual
    if decision == "APPROVE":
        actual.approval_status = "APPROVED"
        approval.status = "APPROVED"
    else:
        if not note.strip():
            raise ValidationError("A short reason is required when returning a submission.")
        actual.approval_status = "REJECTED"
        approval.status = "REJECTED"

    actual.decided_by = user
    actual.decided_at = now
    actual.save(update_fields=["approval_status", "decided_by", "decided_at", "updated_at"])

    approval.decided_by = user
    approval.decided_at = now
    approval.note = note[:500]
    approval.save(update_fields=["status", "decided_by", "decided_at", "note"])

    AuditLog.objects.create(
        tenant_id=user.tenant_id,
        actor=user,
        resource="APPROVAL",
        action=capability,
        entity_id=str(approval.id),
        payload={
            "office": actual.action.goal.office.name,
            "action": actual.action.title,
            "week": actual.week.sequence,
            "value": float(actual.actual_value),
            "note": note[:300],
            "before": {"status": "PENDING"},
            "after": {"status": approval.status},
        },
    )
    return approval


def achievement_pct(actual: float | Decimal, planned: float | Decimal) -> float:
    """Exact uncapped achievement percentage: (actual / planned) * 100."""
    planned_f = float(planned or 0)
    if planned_f <= 0:
        return 0.0
    return round((float(actual or 0) / planned_f) * 100, 1)


def attainment(action: ActionItem, week_sequence: int, values: dict[int, Decimal], target: Decimal) -> float:
    """Cumulative attainment as a fraction of the quarter target."""
    if target <= 0:
        return 0.0
    total = sum(values.get(seq, Decimal("0")) for seq in range(1, week_sequence + 1))
    return float(total / target)


def overview(user, quarter: Quarter) -> dict:
    """Aggregates used by the dashboard and reports."""

    rows = action_rows(user, quarter)
    weeks = quarter_weeks(quarter)
    current_sequence = current_week_sequence(weeks)

    targets = sum(row["target"] for row in rows) or 0.0
    totals_by_week: dict[int, float] = {}
    for sequence in range(1, len(weeks) + 1):
        totals_by_week[sequence] = sum(
            next((w["actual"] for w in row["weeks"] if w["sequence"] == sequence), 0.0) for row in rows
        )

    cumulative = 0.0
    trend = []
    for sequence in range(1, len(weeks) + 1):
        cumulative += totals_by_week.get(sequence, 0.0)
        trend.append(
            {
                "sequence": sequence,
                "actual": round(totals_by_week.get(sequence, 0.0), 2),
                "completion": achievement_pct(cumulative, targets),
            }
        )

    completion = achievement_pct(cumulative, targets)
    elapsed = max(current_sequence, 1) / max(len(weeks), 1)
    ideal = elapsed * 100

    goal_states = {"on_track": 0, "at_risk": 0, "lagging": 0}
    cluster_map: dict[int, dict] = {}
    for row in rows:
        cumulative_values = {w["sequence"]: w["actual"] for w in row["weeks"]}
        pace = 0.0
        if row["target"]:
            pace = sum(cumulative_values.values()) / row["target"]
        ideal_fraction = max(elapsed, 0.01)
        ratio = pace / ideal_fraction if ideal_fraction else 0.0
        if ratio >= 0.95:
            goal_states["on_track"] += 1
        elif ratio >= 0.75:
            goal_states["at_risk"] += 1
        else:
            goal_states["lagging"] += 1

        bucket = cluster_map.setdefault(
            row["cluster_id"],
            {
                "id": row["cluster_id"],
                "name": row["cluster"],
                "name_am": row["cluster_am"],
                "color": row["cluster_color"],
                "translations": row["translations"]["cluster"],
                "actions": 0,
                "target": 0.0,
                "actual": 0.0,
            },
        )
        bucket["actions"] += 1
        bucket["target"] += row["target"]
        bucket["actual"] += sum(cumulative_values.values())

    clusters = []
    for bucket in cluster_map.values():
        pct = achievement_pct(bucket["actual"], bucket["target"])
        clusters.append(
            {
                **bucket,
                "completion": pct,
                "state": "on_track" if pct >= ideal else "at_risk" if pct >= ideal - 15 else "lagging",
            }
        )
    clusters.sort(key=lambda item: item["name"])

    pending = approvals_queryset(user).filter(status="PENDING")
    scope = office_scope(user)
    offices = scope_offices(user)

    return {
        "quarter": {
            "id": quarter.id,
            "label": quarter.label,
            "cycle_label": quarter.cycle_label,
            "fiscal_year": quarter.fiscal_year.label,
            "weeks": len(weeks),
            "current_week": current_sequence,
        },
        "completion": completion,
        "ideal_completion": round(min(ideal, 100), 1),
        "active_actions": len(rows),
        "active_goals": len({row["goal_id"] for row in rows}),
        "weekly_updates": sum(
            1 for row in rows for week in row["weeks"] if week["actual"] or week["has_record"]
        ),
        "pending_approvals": pending.count(),
        "offices": offices.count(),
        "clusters": len(clusters),
        "scope": "all" if scope.all_access else "restricted",
        "goal_states": goal_states,
        "cluster_progress": clusters,
        "trend": trend,
        "current_week": current_sequence,
        "generated_at": timezone.now().isoformat(),
    }


def approvals_queryset(user):
    queryset = Approval.objects.select_related(
        "actual__action__goal__office__cluster",
        "actual__week",
        "submitted_by",
        "decided_by",
    ).all()
    scope = office_scope(user)
    queryset = queryset.filter(actual__action__goal__tenant_id=user.tenant_id)
    if not scope.all_access:
        queryset = queryset.filter(actual__action__goal__office_id__in=scope.office_ids)
    return queryset


def export_rows(user, quarter: Quarter, **filters) -> list[dict]:
    rows = action_rows(user, quarter, **filters)
    return rows


def scope_summary(user) -> dict:
    return {
        "PLAN": best_scope(user, "PLAN", "CREATE", "UPDATE"),
        "WEEKLY_ACTUAL": best_scope(user, "WEEKLY_ACTUAL", "CREATE", "UPDATE", "SUBMIT"),
        "APPROVAL": best_scope(user, "APPROVAL", "APPROVE", "REJECT", "VIEW_QUEUE"),
        "SUMMARY_REPORT": best_scope(user, "SUMMARY_REPORT", "VIEW", "EXPORT"),
    }
