# zelda_api/truth_delta_views.py
"""
Truth Delta Verification API Endpoints
Returns credibility verification and Truth Delta score
"""
import logging
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.authentication import SessionAuthentication, TokenAuthentication

from .vector_models import DocumentSource
from .truth_delta_models import TruthDeltaReport

logger = logging.getLogger(__name__)


class TruthDeltaVerifyView(APIView):
    """
    POST /api/v1/zelda/documents/{id}/truth-delta/verify/

    Trigger Truth Delta verification for a document.
    Fetches external data and calculates credibility score.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)

            if doc.uploaded_by != request.user and not request.user.is_staff:
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            from .quotas import has_credits_for, upgrade_message

            if not has_credits_for(request.user, 'truth_delta_verify'):
                return Response(
                    {"error": upgrade_message(request.user), "code": "quota_exceeded"},
                    status=status.HTTP_402_PAYMENT_REQUIRED
                )

            # The credit check above cannot see runs that never write a report
            # (in flight, no claims, failed), so each accepted run is also
            # counted here: one per document at a time, a few per day. Staff
            # stay exempt, as they are from credits. Fails closed.
            if not request.user.is_staff:
                from accounts import rate_limits
                _tokens, refused = rate_limits.reserve_all([
                    ('truth_delta_verify_document', str(doc.pk)),
                    ('truth_delta_verify_user', str(request.user.pk)),
                ])
                if refused:
                    message = (
                        'Verification is already running for this document. Try again in a few minutes.'
                        if refused[0] == 'truth_delta_verify_document'
                        else "You have reached today's verification limit. Please try again tomorrow."
                    )
                    return Response({"error": message, "code": "rate_limited"},
                                    status=status.HTTP_429_TOO_MANY_REQUESTS)

            logger.info(f"Starting Truth Delta verification for document {document_id}")

            # Queue async verification task
            from .truth_delta_tasks import verify_document_truth_delta
            task = verify_document_truth_delta.delay(document_id)

            # Entity Integrity runs alongside — same button, same click,
            # a distinct question ("does this exist?") from Truth Delta's
            # ("is this internally consistent?").
            from .entity_verification_tasks import verify_entity_integrity
            verify_entity_integrity.delay(document_id)

            return Response({
                'status': 'verification_queued',
                'document_id': document_id,
                'task_id': task.id,
                'message': 'Truth Delta verification has been queued for processing',
                'polling_url': f'/api/v1/zelda/documents/{document_id}/truth-delta/'
            }, status=status.HTTP_202_ACCEPTED)

        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class TruthDeltaScoreView(APIView):
    """
    GET /api/v1/zelda/documents/{id}/truth-delta/

    Returns the Truth Delta verification score for a document.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request, document_id):
        document = DocumentSource.objects.filter(id=document_id).first()

        # Visibility first, same order as the page: a private, archived or
        # denied company answers as a missing report, so this JSON can't be
        # walked by document id, and "under review" below never confirms that
        # a hidden company's document exists.
        from .document_access import document_is_visible_to
        if document is not None and not document_is_visible_to(request.user, document):
            return Response({"error": "Report not found"}, status=status.HTTP_404_NOT_FOUND)

        # Same rule as the Truth Delta page (truth_delta_ui_view): a document
        # staff have hidden while it's under review is visible only to its
        # owner and staff. Checked before the report lookup, as the page does,
        # so other viewers can't tell whether a hidden document has a report.
        if (document and document.is_hidden_by_staff
                and document.uploaded_by != request.user and not request.user.is_staff):
            return Response(
                {"error": "This document is currently under review and isn't visible yet."},
                status=status.HTTP_403_FORBIDDEN,
            )

        # Verification can be re-run (nothing enforces one report per
        # document), so always take the most recent row rather than a bare
        # .get() — a bare .get() throws MultipleObjectsReturned and 500s
        # the endpoint as soon as a document has ever been re-verified.
        report = TruthDeltaReport.objects.filter(document_id=document_id).order_by('-created_at').first()

        # A run that finished with nothing to check writes no report. Answering
        # 404 made the page present a completed run as "Verification
        # Unavailable"; this is a result, so it gets a 200 that says what it is.
        # After the visibility checks above, and it reveals no more than a
        # report would. Newest outcome wins, so a stale report is not served.
        if document is not None and document.verification_state == DocumentSource.NO_CLAIMS:
            from .disclaimers import NO_CLAIMS_SUMMARY
            return Response({
                "status": "no_claims",
                "overall_truth_score": None,
                "credibility_risk": "no_claims",
                "summary": NO_CLAIMS_SUMMARY,
                "details": {},
                "category_states": {},
                "verified_count": 0,
                "contradicted_count": 0,
                "unverified_count": 0,
                "coverage_sentence": '',
                "grounding_reasons": {},
            })

        if report is None:
            return Response({"error": "Report not found"}, status=404)

        from .truth_delta_models import truth_delta_unlocked
        tier = 'full' if truth_delta_unlocked(request.user, report.document) else 'lite'

        details = report.details or {}
        if details:
            details = {**details, 'per_claim': report.per_claim_rows()}
        if tier == 'lite' and details:
            details = {
                'claims': details.get('claims', []),
                'per_claim': (details.get('per_claim') or [])[:3],
            }

        category_states = report.category_states()
        # The same display counts every surface uses (ic_memo.coverage_counts).
        from .ic_memo import coverage_counts, coverage_sentence, display_summary
        # Claim counts, one per claim row (RA-104); categories stay in category_states.
        counts = coverage_counts(report.claim_stats())

        return Response({
            "tier": tier,
            "overall_truth_score": report.overall_truth_score,
            "credibility_risk": report.credibility_risk,
            "summary": display_summary(report),
            "details": details,
            "category_states": category_states,
            "claims_analyzed": counts['total'],
            "verified_count": counts['verified'],
            "contradicted_count": counts['contradicted'],
            "unverified_count": counts['not_established'],
            "coverage_sentence": coverage_sentence(counts) if counts['total'] else '',
            "grounding_reasons": report.grounding_reasons(),
        })
