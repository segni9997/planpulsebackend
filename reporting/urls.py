from django.urls import path

from .views import ExportView, OverviewView, ReportAiInsightsView, ReportAnalyticsView, ThresholdView

urlpatterns = [
    path("overview/", OverviewView.as_view(), name="report-overview"),
    path("analytics/", ReportAnalyticsView.as_view(), name="report-analytics"),
    path("ai-insights/", ReportAiInsightsView.as_view(), name="report-ai-insights"),
    path("thresholds/", ThresholdView.as_view(), name="report-thresholds"),
    path("export/", ExportView.as_view(), name="report-export"),
]
