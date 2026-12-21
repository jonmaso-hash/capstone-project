"""REHEARSAL probe: the stored IC Memo sections of each order's analysis document, as JSON."""
import json
import sys

import django

django.setup()
from billing.models import ZeldaOrder  # noqa: E402
from zelda_api.vector_models import IntelligenceMemo  # noqa: E402

FIELDS = ('executive_summary', 'problem_solution', 'market_analysis', 'team_assessment', 'financial_analysis',
          'risk_assessment', 'business_model_analysis', 'information_readiness', 'supported_points',
          'open_concerns', 'what_would_change_the_picture', 'upside_scenario', 'base_scenario',
          'downside_scenario', 'zelda_advantage', 'questions_for_management', 'evidence_level')
out = {}
for oid in sys.argv[1:]:
    order = ZeldaOrder.objects.get(pk=oid)
    memo = IntelligenceMemo.objects.filter(document_id=order.analysis_document_id).order_by('-id').first()
    out[oid] = {f: getattr(memo, f) for f in FIELDS} if memo else None
print(json.dumps(out))
