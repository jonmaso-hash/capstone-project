"""Zelda 2.0 release notifications for users who opted in from a Coming Soon tab."""
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import ZeldaReleaseOptIn
from .zelda_catalog import ALL_STRIPE_PRODUCTS


def notify_release(product_key):
    """Send one in-app notification per opted-in user for a released product.

    Safe to re-run: rows already stamped notified_at are skipped. Returns the
    number of notifications sent.
    """
    from notifications.models import Notification
    name = ALL_STRIPE_PRODUCTS[product_key][0]
    sent = 0
    with transaction.atomic():
        pending = ZeldaReleaseOptIn.objects.select_for_update().filter(product=product_key, notified_at__isnull=True)
        for opt_in in pending:
            Notification.objects.create(
                recipient_id=opt_in.user_id, notification_type='zelda_release',
                message=f'{name} is now available in Zelda.'[:255],
                target_url=reverse('billing:pricing'),
            )
            opt_in.notified_at = timezone.now()
            opt_in.save(update_fields=['notified_at'])
            sent += 1
    return sent
