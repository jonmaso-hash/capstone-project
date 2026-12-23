from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html

from .models import LaunchCohort, LaunchMember


@admin.register(LaunchCohort)
class LaunchCohortAdmin(admin.ModelAdmin):
    list_display = ['name', 'starts_at', 'enabled', 'dashboard_link']
    filter_horizontal = ['excluded_users']
    actions = ['enroll_launch_signups']

    def get_readonly_fields(self, request, obj=None):
        return ['starts_at', 'excluded_users'] if obj and obj.members.exists() else []

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description='First 100 dashboard')
    def dashboard_link(self, obj):
        return format_html('<a href="{}">Open dashboard</a>', reverse('admin:growth_launch_dashboard', args=[obj.pk]))

    def get_urls(self):
        return [path('<int:cohort_id>/dashboard/', self.admin_site.admin_view(self.dashboard),
                     name='growth_launch_dashboard')] + super().get_urls()

    def dashboard(self, request, cohort_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        from .cohort_metrics import build_dashboard
        cohort = get_object_or_404(LaunchCohort, pk=cohort_id)
        context = {**self.admin_site.each_context(request), **build_dashboard(cohort),
                   'title': 'First 100 launch users', 'opts': self.model._meta}
        response = TemplateResponse(request, 'admin/growth/launch_dashboard.html', context)
        response['Cache-Control'] = 'private, no-store'
        return response

    @admin.action(description='Enroll eligible launch signups (maximum 100)')
    def enroll_launch_signups(self, request, queryset):
        if not self.has_change_permission(request):
            raise PermissionDenied
        from .cohort_tracking import enroll
        count = sum(enroll(cohort.pk) for cohort in queryset)
        self.message_user(request, f'Enrolled {count} users in signup order.')


@admin.register(LaunchMember)
class LaunchMemberAdmin(admin.ModelAdmin):
    list_display = ['cohort', 'position', 'user', 'joined_at', 'enrolled_at']
    list_filter = ['cohort']
    readonly_fields = ['cohort', 'position', 'user', 'joined_at', 'enrolled_at']

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
