from django.urls import path

from .views import (
    ClusterDetailView,
    ClusterListView,
    OfficeDetailView,
    OfficeListView,
    SubCityDetailView,
    SubCityListView,
    WoredaBatchCreateView,
    WoredaDetailView,
    WoredaListView,
    WoredaMappingSyncView,
)

urlpatterns = [
    path("subcities/", SubCityListView.as_view(), name="subcity-list"),
    path("subcities/<int:subcity_id>/", SubCityDetailView.as_view(), name="subcity-detail"),
    path("clusters/", ClusterListView.as_view(), name="cluster-list"),
    path("clusters/<int:cluster_id>/", ClusterDetailView.as_view(), name="cluster-detail"),
    path("offices/", OfficeListView.as_view(), name="office-list"),
    path("offices/<int:office_id>/", OfficeDetailView.as_view(), name="office-detail"),
    path("woredas/", WoredaListView.as_view(), name="woreda-list"),
    path("woredas/batch/", WoredaBatchCreateView.as_view(), name="woreda-batch"),
    path("woredas/sync-mapping/", WoredaMappingSyncView.as_view(), name="woreda-sync-mapping"),
    path("woredas/<int:woreda_id>/", WoredaDetailView.as_view(), name="woreda-detail"),
]
