from django.urls import path

from .views import (
    AuditLogView,
    BootstrapView,
    LanguageView,
    OrgStructureView,
    RoleDetailView,
    RoleListView,
    RolePermissionsView,
    TranslationView,
    UiStringView,
    UserAssignmentsView,
    UserDetailView,
    UserListView,
    UserUnlockView,
    assignments_view,
)
from .views_ai import ApplyTranslationsView, BatchLocalizeView, LocalizeTextView

urlpatterns = [
    path("bootstrap/", BootstrapView.as_view(), name="bootstrap"),
    path("languages/", LanguageView.as_view(), name="languages"),
    path("translations/", TranslationView.as_view(), name="translations"),
    path("ui-strings/", UiStringView.as_view(), name="ui-strings"),
    path("ai/localize/", LocalizeTextView.as_view(), name="ai-localize"),
    path("ai/batch-localize/", BatchLocalizeView.as_view(), name="ai-batch-localize"),
    path("ai/apply-translations/", ApplyTranslationsView.as_view(), name="ai-apply-translations"),
    path("audit/", AuditLogView.as_view(), name="audit-log"),
    path("org/structure/", OrgStructureView.as_view(), name="org-structure"),
    path("roles/", RoleListView.as_view(), name="role-list"),
    path("roles/<int:role_id>/", RoleDetailView.as_view(), name="role-detail"),
    path("roles/<int:role_id>/permissions/", RolePermissionsView.as_view(), name="role-permissions"),
    path("users/", UserListView.as_view(), name="user-list"),
    path("users/<int:user_id>/", UserDetailView.as_view(), name="user-detail"),
    path("users/<int:user_id>/assignments/", UserAssignmentsView.as_view(), name="user-assignments"),
    path("users/<int:user_id>/unlock/", UserUnlockView.as_view(), name="user-unlock"),
    path("assignments/", assignments_view, name="assignments"),
]
