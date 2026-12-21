"""REHEARSAL probe: state of the given orders (status, payment, memo count, renderer sections, document state)."""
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


def renderer_match(document, memo):
    from zelda_api.evidence_memo import evidence_sections
    from zelda_api.grounded_context import GroundedContext
    from zelda_api.principal import ORIGIN_TASK, Principal
    context = GroundedContext.build(Principal.for_user(document.uploaded_by, ORIGIN_TASK), document,
                                    evidence_records=True)
    rendered = evidence_sections(context)
    return bool(rendered) and all(getattr(memo, f) == t for f, t in rendered.items())


out = {}
for oid in sys.argv[1:]:
    o = ZeldaOrder.objects.filter(pk=oid).select_related('analysis_document').first()
    if o is None:
        out[oid] = None
        continue
    doc = o.analysis_document
    memos = list(IntelligenceMemo.objects.filter(document=doc).order_by('id')) if doc else []
    row = dict(status=o.status, paid=bool(o.paid_at), amount=o.amount, currency=o.currency, user_id=o.user_id,
               session=bool(o.stripe_session_id), reports=list(o.reports or []), analysis_document=o.analysis_document_id,
               document_status=getattr(doc, 'status', None), verification_state=getattr(doc, 'verification_state', None),
               memos=len(memos))
    if memos:
        row['renderer_sections_match'] = renderer_match(doc, memos[-1])
        row['empty_fields'] = [f for f in FIELDS if not (getattr(memos[-1], f) or '').strip()]
    out[oid] = row
print(json.dumps(out, default=str))
