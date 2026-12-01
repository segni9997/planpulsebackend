from django.urls import path

from .views import ExportView, OverviewView, ThresholdView

urlpatterns = [
    path("overview/", OverviewView.as_view(), name="report-overview"),
    path("thresholds/", ThresholdView.as_view(), name="report-thresholds"),
    path("export/", ExportView.as_view(), name="report-export"),
]
