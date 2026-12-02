from django.urls import path

from .calendar_views import (
    CalendarView,
    PlanningSettingsView,
    QuarterActivateView,
    QuarterListCreateView,
    YearListCreateView,
)
from .plan_import_views import (
    HistoricalQuarterImportView,
    PlanAIHarmonizeView,
    PlanImportExcelView,
    PlanImportPreviousQuarterView,
    PlanTemplateDownloadView,
)
from .plan_submission_views import PlanSubmissionAmendView, PlanSubmissionDecisionView, PlanSubmissionListView
from .views import (
    ActionCreateView,
    ActionDetailView,
    ActionListView,
    ActualBulkView,
    ApprovalDecisionView,
    ApprovalListView,
    GoalDetailView,
    GoalListView,
    QuarterMigrateView,
    SubmitOptionsView,
    UnitDetailView,
    UnitListView,
    WeekDetailView,
    WeekListView,
    WeekSubmitView,
    WoredaEntryBulkView,
)

urlpatterns = [
    path("actions/", ActionListView.as_view(), name="action-list"),
    path("actions/create/", ActionCreateView.as_view(), name="action-create"),
    path("actions/<int:action_id>/", ActionDetailView.as_view(), name="action-detail"),
    path("goals/", GoalListView.as_view(), name="goal-list"),
    path("goals/<int:goal_id>/", GoalDetailView.as_view(), name="goal-detail"),
    path("units/", UnitListView.as_view(), name="unit-list"),
    path("units/<int:unit_id>/", UnitDetailView.as_view(), name="unit-detail"),
    path("actuals/bulk/", ActualBulkView.as_view(), name="actual-bulk"),
    path("woredas/entries/bulk/", WoredaEntryBulkView.as_view(), name="woreda-entry-bulk"),
    path("weeks/", WeekListView.as_view(), name="week-list"),
    path("weeks/<int:week_id>/", WeekDetailView.as_view(), name="week-detail"),
    path("weeks/<int:week_id>/submit/", WeekSubmitView.as_view(), name="week-submit"),
    path("weeks/<int:week_id>/submit-options/", SubmitOptionsView.as_view(), name="week-submit-options"),
    path("approvals/", ApprovalListView.as_view(), name="approval-list"),
    path("approvals/<int:approval_id>/decision/", ApprovalDecisionView.as_view(), name="approval-decision"),
    # Plan templates & import
    path("plan/template/", PlanTemplateDownloadView.as_view(), name="plan-template"),
    path("plan/import-excel/", PlanImportExcelView.as_view(), name="plan-import-excel"),
    path("plan/import-previous/", PlanImportPreviousQuarterView.as_view(), name="plan-import-previous"),
    path("plan/migrate-quarter/", QuarterMigrateView.as_view(), name="plan-migrate-quarter"),
    path("plan/import-historical/", HistoricalQuarterImportView.as_view(), name="plan-import-historical"),
    path("plan/ai-harmonize/", PlanAIHarmonizeView.as_view(), name="plan-ai-harmonize"),
    path("plan/submissions/", PlanSubmissionListView.as_view(), name="plan-submissions"),
    path("plan/submissions/amend/", PlanSubmissionAmendView.as_view(), name="plan-submission-amend"),
    path("plan/submissions/<int:submission_id>/decision/", PlanSubmissionDecisionView.as_view(), name="plan-submission-decision"),
    # The planning calendar: years, quarters, activation and the rules they follow.
    path("calendar/", CalendarView.as_view(), name="calendar"),
    path("calendar/quarters/", QuarterListCreateView.as_view(), name="quarter-list"),
    path("calendar/quarters/<int:quarter_id>/activate/", QuarterActivateView.as_view(), name="quarter-activate"),
    path("calendar/years/", YearListCreateView.as_view(), name="year-list"),
    path("calendar/settings/", PlanningSettingsView.as_view(), name="planning-settings"),
]
