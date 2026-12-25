from django.contrib import admin
from .models import Subscription
from .models import ReportFeedback


@admin.register(ReportFeedback)
class ReportFeedbackAdmin(admin.ModelAdmin):
    list_display = ('user', 'report_key', 'will_use', 'order', 'document', 'updated_at')
    list_filter = ('report_key', 'will_use', 'created_at')
    search_fields = ('user__username', 'user__email', 'comment')
    readonly_fields = ('user', 'report_key', 'will_use', 'comment', 'order', 'document', 'created_at', 'updated_at')

    def has_add_permission(self, request):
        return False


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ('user', 'plan', 'status', 'current_period_end', 'updated_at')
    list_filter = ('plan', 'status')
    search_fields = ('user__username', 'stripe_customer_id', 'stripe_subscription_id')
    readonly_fields = ('created_at', 'updated_at')


from .models import ZeldaReleaseOptIn


@admin.register(ZeldaReleaseOptIn)
class ZeldaReleaseOptInAdmin(admin.ModelAdmin):
    list_display = ('user', 'product', 'created_at', 'notified_at')
    list_filter = ('product', 'notified_at')
    search_fields = ('user__username',)
    readonly_fields = ('created_at', 'notified_at')
