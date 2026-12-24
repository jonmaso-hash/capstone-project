"""Verify pending launch-analytics invoices with Stripe now, without a worker or queue.

For recovery after a queue outage. Each invoice gets one attempt with the same
bounded timeout the background task uses; failures stay pending.
"""
from collections import Counter

from django.core.management.base import BaseCommand

from billing.payment_ledger import claim_overdue_invoices, verify_invoice


class Command(BaseCommand):
    help = 'Verify pending launch-analytics invoices with Stripe (one attempt each).'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=100)
        parser.add_argument('--include-queued', action='store_true',
                            help='Also take invoices a queue already holds (normally left for their task).')

    def handle(self, *args, limit, include_queued, **options):
        ids = claim_overdue_invoices(limit=limit, include_leased=include_queued)
        outcomes = Counter(verify_invoice(invoice_id) for invoice_id in ids)
        summary = ', '.join(f'{name} {outcomes[name]}' for name in ('verified', 'rejected', 'retry', 'done'))
        self.stdout.write(f'{len(ids)} pending invoice(s) attempted: {summary}.')
