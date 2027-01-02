import logging
from celery import shared_task
from celery.signals import worker_ready
from django.db import transaction
from django.utils import timezone
from .models import ZeldaOrder

logger = logging.getLogger(__name__)


@shared_task(soft_time_limit=90, time_limit=120)
def prepare_bundle_reassessment(reassessment_id, generation):
    """Local comparison of saved findings, not another paid report run."""
    from .models import BundleReassessment
    from .reassessment import prepare
    from zelda_api.principal import Principal, ORIGIN_TASK
    record = BundleReassessment.objects.select_related(
        'order__user', 'order__source_document', 'order__analysis_document',
        'founder__user', 'investor__user', 'seller__user', 'buyer__user',
    ).filter(pk=reassessment_id, generation=generation, status='queued').first()
    if not record:
        return
    try:
        digest, snapshot = prepare(record, Principal.for_user(record.order.user, ORIGIN_TASK, 'bundle reassessment'))
        BundleReassessment.objects.filter(pk=record.pk, generation=generation, status='queued').update(
            input_fingerprint=digest, snapshot=snapshot, status='preview', updated_at=timezone.now())
    except Exception:
        logger.exception('Could not prepare bundle reassessment %s', reassessment_id)
        BundleReassessment.objects.filter(pk=record.pk, generation=generation, status='queued').update(
            status='failed', updated_at=timezone.now())


@shared_task(soft_time_limit=90, time_limit=120)
def fulfill_zelda_order(order_id):
    from .fulfillment import clone_source, notify, reconcile_order
    from zelda_api.principal import Principal, ORIGIN_TASK
    from zelda_api.authorization import authorize
    from zelda_api.tasks import generate_intelligence_memo, process_document_pipeline, process_valuation_document_task
    from zelda_api.entity_verification import build_document_identity_report
    order = None
    try:
        with transaction.atomic():
            order = ZeldaOrder.objects.select_for_update().select_related('user', 'source_document').get(pk=order_id)
            if order.status != 'paid' or not order.paid_at:
                return
            auth = authorize(Principal.for_user(order.user, ORIGIN_TASK, 'paid Zelda product'))
            if not auth.text_permitted(order.source_document):
                raise ValueError('Evidence access refused')
            if any(key in order.reports for key in ('intelligence_memo', 'ic_memo', 'truth_delta')) and not order.analysis_document_id:
                order.analysis_document = clone_source(order, 'pitch_deck')
            if 'valuation' in order.reports and not order.valuation_document_id:
                order.valuation_document = clone_source(order, 'business_valuation')
            if order.entity_report_id and order.entity_report.status == 'failed':
                # A retried run must not keep pointing at the failed report while the
                # new one is built: reconciliation (any status poll) would read it,
                # flip the order straight back to failed and reopen the retry, so a
                # second click would build the report again. The failed report stays
                # in the database; the order just stops citing it.
                order.entity_report = None
            order.status, order.finished_at = 'processing', None
            order.save()
        context = order.public_web_context.copy()
        if context.get('status') in ('requested', 'unavailable'):
            from zelda_api.firecrawl import search_company

            context.update(search_company(order.source_document.source_entity))
        company = context.get('companyenrich', {})
        if company.get('status') == 'requested':
            from .company_context import collect_snapshot

            context['companyenrich'] = collect_snapshot(order.source_document, company)
        workforce = context.get('coresignal', {})
        if workforce.get('status') in ('requested', 'unavailable'):
            from .company_context import collect_workforce_snapshot

            context['coresignal'] = collect_workforce_snapshot(order.source_document, workforce)
        if context != order.public_web_context:
            order.public_web_context = context
            order.save(update_fields=['public_web_context'])
        if 'entity' in order.reports:
            order.entity_report = build_document_identity_report(order.source_document)
            order.save(update_fields=['entity_report'])
        for doc, task in ((order.analysis_document, process_document_pipeline),
                          (order.valuation_document, process_valuation_document_task)):
            if doc and doc.status != 'analyzed':
                if doc == order.analysis_document and memo_stage_failed(doc):
                    # Extraction and verification finished; only the memo stage failed. A retry runs that stage
                    # again: a full re-run would extract every claim a second time beside the first set, and the
                    # memo would read the check report against the wrong set.
                    generate_intelligence_memo.delay(doc.id)
                else:
                    task.delay(doc.id, doc.raw_text_full)
        reconcile_order(order)
        if order.status == 'processing':
            monitor_zelda_order.delay(str(order.id))
    except Exception:
        logger.exception('Could not fulfill Zelda order %s', order_id)
        if order and order.paid_at:
            ZeldaOrder.objects.filter(pk=order.pk, status__in=['paid', 'processing']).update(status='failed', finished_at=timezone.now())
            order.refresh_from_db()
            notify(order)


def memo_stage_failed(document):
    """The analysis reached a terminal verification outcome and has insights, but no memo: the memo stage failed."""
    from zelda_api.vector_models import IntelligenceInsight, IntelligenceMemo
    return (document.verification_state in (document.COMPLETE, document.NO_CLAIMS)
            and IntelligenceInsight.objects.filter(document=document).exists()
            and not IntelligenceMemo.objects.filter(document=document).exists())


@shared_task(bind=True, max_retries=60)
def monitor_zelda_order(self, order_id):
    from .fulfillment import reconcile_order, notify
    order = ZeldaOrder.objects.filter(pk=order_id).first()
    if not order:
        return
    reconcile_order(order)
    if order.status == 'processing':
        if self.request.retries < self.max_retries:
            raise self.retry(countdown=30)
        ZeldaOrder.objects.filter(pk=order.pk, status='processing').update(status='failed', finished_at=timezone.now())
        order.refresh_from_db()
        notify(order)


# ── Launch payment analytics: verifying invoices with Stripe ──────────────────
# The webhook stores a positive live invoice as pending and queues this task; it
# never calls Stripe itself. Each attempt waits at most payment_ledger.STRIPE_TIMEOUT.

@shared_task(bind=True, max_retries=5, soft_time_limit=30, time_limit=45, ignore_result=True)
def verify_launch_invoice(self, invoice_id):
    from .payment_ledger import retry_delay, verify_invoice
    outcome = verify_invoice(invoice_id)
    if outcome == 'retry' and not self.request.is_eager and self.request.retries < self.max_retries:
        # Stays pending either way; once these retries are spent, recovery picks it up.
        raise self.retry(countdown=retry_delay(self.request.retries + 1))
    return outcome


@shared_task(soft_time_limit=30, time_limit=45, ignore_result=True)
def recover_launch_invoice_verification():
    """Re-queue pending invoices whose verification is overdue (a queue outage, a lost task)."""
    from .payment_ledger import claim_overdue_invoices, enqueue_verification
    return enqueue_verification(claim_overdue_invoices())


@worker_ready.connect(dispatch_uid='billing.launch_invoice_verification.worker_ready')
def recover_launch_invoices_on_worker_start(sender=None, **kwargs):
    """A restarted worker recovers what an outage left pending. Production runs no beat."""
    try:
        recover_launch_invoice_verification.apply_async(countdown=15, retry=False)
    except Exception:
        logger.warning('Could not queue launch invoice recovery at worker start', exc_info=True)
