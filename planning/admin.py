from django.contrib import admin

from .models import (
    ActionItem,
    Approval,
    FiscalYear,
    Goal,
    MeasurementUnit,
    Month,
    PeriodAllocation,
    PlanSubmission,
    Quarter,
    Week,
    WeeklyActual,
)


class WeekInline(admin.TabularInline):
    model = Week
    extra = 0


@admin.register(FiscalYear)
class FiscalYearAdmin(admin.ModelAdmin):
    list_display = ("label", "tenant", "year", "is_active")
    list_filter = ("tenant", "is_active")


@admin.register(Quarter)
class QuarterAdmin(admin.ModelAdmin):
    list_display = ("label", "fiscal_year", "cycle_label", "sequence", "is_active")
    list_filter = ("is_active",)
    inlines = [WeekInline]


@admin.register(Month)
class MonthAdmin(admin.ModelAdmin):
    list_display = ("name", "name_am", "quarter", "sequence")


@admin.register(Week)
class WeekAdmin(admin.ModelAdmin):
    list_display = ("sequence", "quarter", "starts_on", "ends_on", "deadline", "is_closed", "is_locked")
    list_filter = ("is_closed", "is_locked")


@admin.register(MeasurementUnit)
class MeasurementUnitAdmin(admin.ModelAdmin):
    list_display = ("code", "label", "symbol", "aggregation")


@admin.register(Goal)
class GoalAdmin(admin.ModelAdmin):
    list_display = ("title", "office", "status", "weight")
    list_filter = ("status", "office__cluster")
    search_fields = ("title", "title_am", "code")


@admin.register(ActionItem)
class ActionItemAdmin(admin.ModelAdmin):
    list_display = ("title", "goal", "planned_target", "unit", "status")
    list_filter = ("status", "unit")
    search_fields = ("title", "title_am", "code")


@admin.register(PeriodAllocation)
class PeriodAllocationAdmin(admin.ModelAdmin):
    list_display = ("action", "quarter", "planned_target")


@admin.register(WeeklyActual)
class WeeklyActualAdmin(admin.ModelAdmin):
    list_display = ("action", "week", "actual_value", "approval_status", "submitted_at")
    list_filter = ("approval_status", "week__quarter")
    search_fields = ("action__title",)


@admin.register(Approval)
class ApprovalAdmin(admin.ModelAdmin):
    list_display = ("actual", "status", "submitted_by", "submitted_at", "decided_by")
    list_filter = ("status",)


@admin.register(PlanSubmission)
class PlanSubmissionAdmin(admin.ModelAdmin):
    list_display = ("office", "quarter", "status", "submitted_by", "submitted_at", "decided_by")
    list_filter = ("status", "quarter")
