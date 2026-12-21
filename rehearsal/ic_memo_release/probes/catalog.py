"""REHEARSAL probe: the app's Stripe product catalog (name, amount) as JSON, for the simulated Stripe API."""
import json

import django

django.setup()
from billing.zelda_catalog import ALL_STRIPE_PRODUCTS  # noqa: E402

print(json.dumps([{'key': k, 'name': v[0], 'amount': v[1]} for k, v in ALL_STRIPE_PRODUCTS.items()]))
