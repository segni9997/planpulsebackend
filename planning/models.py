from decimal import Decimal

from django.db import models

from accounts.models import User
from organization.models import Office, Tenant


class FiscalYear(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="fiscal_years")
    label = models.CharField(max_length=64)
    year = models.PositiveSmallIntegerField()
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["-year"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "year"], name="unique_fiscal_year_per_tenant"),
        ]

    def __str__(self) -> str:
        return self.label


class Quarter(models.Model):
    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.CASCADE, related_name="quarters")
    label = models.CharField(max_length=64)
    cycle_label = models.CharField(max_length=64)
    sequence = models.PositiveSmallIntegerField()
    start_date = models.DateField()
    end_date = models.DateField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["fiscal_year", "sequence"], name="unique_quarter_sequence"),
        ]

    def __str__(self) -> str:
        return f"{self.fiscal_year.label} · {self.label}"


class Month(models.Model):
    quarter = models.ForeignKey(Quarter, on_delete=models.CASCADE, related_name="months")
    name = models.CharField(max_length=32)
    name_am = models.CharField(max_length=32, blank=True)
    sequence = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["quarter", "sequence"], name="unique_month_sequence"),
        ]

    def __str__(self) -> str:
        return self.name


class Week(models.Model):
    """One reporting week inside a quarter (12 per 90-day cycle)."""

    quarter = models.ForeignKey(Quarter, on_delete=models.CASCADE, related_name="weeks")
    month = models.ForeignKey(Month, on_delete=models.PROTECT, related_name="weeks")
    sequence = models.PositiveSmallIntegerField()
    month_week = models.PositiveSmallIntegerField()
    starts_on = models.DateField()
    ends_on = models.DateField()
    deadline = models.DateTimeField()
    is_closed = models.BooleanField(default=False)
    is_locked = models.BooleanField(default=False)

    class Meta:
        ordering = ["sequence"]
        constraints = [
            models.UniqueConstraint(fields=["quarter", "sequence"], name="unique_week_sequence"),
            models.UniqueConstraint(fields=["quarter", "starts_on"], name="unique_week_start"),
        ]

    def __str__(self) -> str:
        return f"Week {self.sequence}"


class MeasurementUnit(models.Model):
    AGGREGATIONS = [("SUM", "Sum"), ("LATEST", "Latest")]

    code = models.CharField(max_length=16, unique=True)
    label = models.CharField(max_length=32)
    symbol = models.CharField(max_length=16)
    aggregation = models.CharField(max_length=8, choices=AGGREGATIONS, default="SUM")

    class Meta:
        ordering = ["label"]

    def __str__(self) -> str:
        return self.label


class Goal(models.Model):
    STATUSES = [("ACTIVE", "Active"), ("PAUSED", "Paused"), ("COMPLETED", "Completed")]

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="goals")
    office = models.ForeignKey(Office, on_delete=models.CASCADE, related_name="goals")
    quarter = models.ForeignKey(Quarter, on_delete=models.CASCADE, null=True, blank=True, related_name="goals")
    code = models.CharField(max_length=24)
    vision = models.CharField(max_length=240, blank=True, default="")
    vision_am = models.CharField(max_length=240, blank=True, default="")
    title = models.CharField(max_length=240)
    title_am = models.CharField(max_length=240, blank=True)
    status = models.CharField(max_length=12, choices=STATUSES, default="ACTIVE")
    weight = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("1"))

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "code"], name="unique_goal_code_per_tenant"),
        ]

    def __str__(self) -> str:
        return self.title


class ActionItem(models.Model):
    STATUSES = [("ON_TRACK", "On track"), ("AT_RISK", "At risk"), ("LAGGING", "Lagging")]
    EXECUTION_LEVELS = [("OFFICE", "Office"), ("WOREDA", "Woreda")]

    goal = models.ForeignKey(Goal, on_delete=models.CASCADE, related_name="actions")
    execution_level = models.CharField(max_length=10, choices=EXECUTION_LEVELS, default="OFFICE")
    woreda = models.ForeignKey(
        "organization.Woreda",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="actions",
    )
    code = models.CharField(max_length=24)
    vision = models.CharField(max_length=240, blank=True, default="")
    vision_am = models.CharField(max_length=240, blank=True, default="")
    title = models.CharField(max_length=240)
    title_am = models.CharField(max_length=240, blank=True)
    unit = models.ForeignKey(MeasurementUnit, on_delete=models.PROTECT, related_name="actions")
    planned_target = models.DecimalField(max_digits=14, decimal_places=2)
    status = models.CharField(max_length=12, choices=STATUSES, default="ON_TRACK")
    owner = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="owned_actions")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["goal__code", "sort_order", "code"]
        constraints = [
            models.UniqueConstraint(fields=["goal", "code"], name="unique_action_code_per_goal"),
        ]

    def __str__(self) -> str:
        return self.title

    @property
    def office(self) -> Office:
        return self.goal.office


class PeriodAllocation(models.Model):
    """The planned target for one action inside one quarter."""

    action = models.ForeignKey(ActionItem, on_delete=models.CASCADE, related_name="allocations")
    quarter = models.ForeignKey(Quarter, on_delete=models.CASCADE, related_name="allocations")
    planned_target = models.DecimalField(max_digits=14, decimal_places=2)
    tags = models.CharField(max_length=250, blank=True, default="")
    sort_order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ["sort_order"]
        constraints = [
            models.UniqueConstraint(fields=["action", "quarter"], name="unique_allocation_per_quarter"),
        ]

    def __str__(self) -> str:
        return f"{self.action.code}@{self.quarter_id}"


class WeeklyActual(models.Model):
    STATUSES = [
        ("DRAFT", "Draft"),
        ("SUBMITTED", "Submitted"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Returned"),
    ]

    action = models.ForeignKey(ActionItem, on_delete=models.CASCADE, related_name="actuals")
    week = models.ForeignKey(Week, on_delete=models.CASCADE, related_name="actuals")
    planned_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    actual_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    variance_remark = models.CharField(max_length=500, blank=True)
    approval_status = models.CharField(max_length=12, choices=STATUSES, default="DRAFT")
    submitted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="submitted_actuals"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="decided_actuals"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["action_id", "week__sequence"]
        constraints = [
            models.UniqueConstraint(fields=["action", "week"], name="unique_actual_per_action_week"),
        ]
        indexes = [
            models.Index(fields=["week", "approval_status"]),
            models.Index(fields=["action"]),
        ]

    def __str__(self) -> str:
        return f"{self.action_id} w{self.week.sequence}={self.actual_value}"

    @property
    def is_editable(self) -> bool:
        return self.approval_status in {"DRAFT", "REJECTED"} and not self.week.is_closed and not self.week.is_locked


class WoredaWeeklyEntry(models.Model):
    """Per-Woreda weekly planned target and actual execution under an ActionItem."""

    action = models.ForeignKey(ActionItem, on_delete=models.CASCADE, related_name="woreda_entries")
    woreda = models.ForeignKey("organization.Woreda", on_delete=models.PROTECT, related_name="weekly_entries")
    week = models.ForeignKey(Week, on_delete=models.CASCADE, related_name="woreda_entries")
    planned_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    actual_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0"))
    variance_remark = models.CharField(max_length=500, blank=True, default="")
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["action_id", "woreda__name", "week__sequence"]
        constraints = [
            models.UniqueConstraint(fields=["action", "woreda", "week"], name="unique_woreda_entry_action_week"),
        ]
        indexes = [
            models.Index(fields=["action", "week"]),
            models.Index(fields=["woreda", "week"]),
        ]

    def __str__(self) -> str:
        return f"{self.action_id}@{self.woreda_id} w{self.week.sequence}"


class Approval(models.Model):
    """Review record for a submitted weekly actual."""

    STATUSES = [("PENDING", "Pending"), ("APPROVED", "Approved"), ("REJECTED", "Returned")]

    actual = models.OneToOneField(WeeklyActual, on_delete=models.CASCADE, related_name="approval")
    status = models.CharField(max_length=12, choices=STATUSES, default="PENDING")
    submitted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="approvals_submitted"
    )
    submitted_at = models.DateTimeField()
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="approvals_decided"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        indexes = [models.Index(fields=["status", "-submitted_at"])]

    def __str__(self) -> str:
        return f"approval:{self.actual_id}:{self.status}"


class PlanSubmission(models.Model):
    STATUSES = [
        ("DRAFT", "Draft"),
        ("PENDING", "Pending"),
        ("APPROVED", "Approved"),
        ("REJECTED", "Returned"),
    ]

    office = models.ForeignKey(Office, on_delete=models.CASCADE, related_name="plan_submissions")
    quarter = models.ForeignKey(Quarter, on_delete=models.CASCADE, related_name="plan_submissions")
    status = models.CharField(max_length=12, choices=STATUSES, default="DRAFT")
    submitted_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="plan_submissions"
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="plan_submissions_decided"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(fields=["office", "quarter"], name="unique_plan_submission_per_office_quarter"),
        ]

    def __str__(self) -> str:
        return f"plan:{self.office_id}:{self.quarter_id}:{self.status}"


class PlanningSettings(models.Model):
    """How this workspace shapes a year, a quarter and a reporting week.

    One row per tenant, read by the Quarters & years screen, by the API and by
    `create_quarter`, so a bureau that runs six quarters a year or starts its
    year on a different Ethiopian month changes a setting instead of the code.
    Reporting weeks are not a setting: they follow the months, week 1 opening on
    every month's first day.
    """

    tenant = models.OneToOneField(
        Tenant, on_delete=models.CASCADE, related_name="planning_settings"
    )
    # Ethiopian month/day the fiscal year opens on (1 = Meskerem).
    year_start_month = models.PositiveSmallIntegerField(default=1)
    year_start_day = models.PositiveSmallIntegerField(default=1)
    quarters_per_year = models.PositiveSmallIntegerField(default=4)
    deadline_hour = models.PositiveSmallIntegerField(default=23)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "planning settings"
        verbose_name_plural = "planning settings"

    def __str__(self) -> str:
        return f"{self.quarters_per_year} quarters from month {self.year_start_month}, day {self.year_start_day}"


class StatusThreshold(models.Model):
    """The two cut-offs that turn a completion percentage into a colour.

    One row per tenant: at or above `green_min` the work is on track, at or above
    `amber_min` it is at risk, anything below is lagging. Keeping the numbers on
    the server means the screen, the Excel export and the API agree on the same
    colours instead of each holding a copy of the rule.
    """

    tenant = models.OneToOneField(
        Tenant, on_delete=models.CASCADE, related_name="status_threshold"
    )
    green_min = models.PositiveSmallIntegerField(default=80)
    amber_min = models.PositiveSmallIntegerField(default=50)
    # The paint itself: bars, pills and the Excel status column read these, so a
    # workspace can keep its own palette instead of the shipped teal/amber/rose.
    on_track_color = models.CharField(max_length=7, default="#14958a")
    at_risk_color = models.CharField(max_length=7, default="#d98b2b")
    lagging_color = models.CharField(max_length=7, default="#c9453a")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "status threshold"

    def __str__(self) -> str:
        return f"green≥{self.green_min} amber≥{self.amber_min}"
