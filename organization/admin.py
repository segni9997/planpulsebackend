from django.contrib import admin

from .models import Cluster, Office, Tenant


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "locale", "timezone")


@admin.register(Cluster)
class ClusterAdmin(admin.ModelAdmin):
    list_display = ("name", "name_am", "tenant", "color", "sort_order")
    list_filter = ("tenant", "color")


@admin.register(Office)
class OfficeAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "cluster", "tenant", "is_active")
    list_filter = ("tenant", "cluster", "is_active")
    search_fields = ("name", "code", "name_am")
