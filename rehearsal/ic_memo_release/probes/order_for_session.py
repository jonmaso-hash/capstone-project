"""REHEARSAL probe: the order id for a (simulated) Checkout session id, with its amount, currency and user."""
import json
import sys

import django

django.setup()
from billing.models import ZeldaOrder  # noqa: E402

o = ZeldaOrder.objects.filter(stripe_session_id=sys.argv[1]).first()
print(json.dumps(None if o is None else dict(order=str(o.pk), amount=o.amount, currency=o.currency,
                                              user_id=str(o.user_id), status=o.status, product=o.product)))
