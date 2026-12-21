# zelda_api/pipeline_views.py
"""
Zelda Intelligence Pipeline API Views
These views use the centralized intelligence pipeline for document processing.
Replaces old scan_pitch_deck-based endpoints with RAG-powered analysis.
"""
import logging
from django.core.exceptions import ValidationError
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.parsers import MultiPartParser, FormParser
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from .truth_delta_tasks import verify_document_truth_delta as initiate_truth_delta_verification
from .memo_lists import memo_text
from .vector_models import DocumentSource, IntelligenceMemo, IntelligenceInsight, BusinessValuationReport
from .intelligence_pipeline import intelligence_pipeline
from .authorization import authorize
from .principal import Principal
from .retrieval import VectorRetriever, document_chunks, retriever, validate_top_k
from .tasks import process_document_pipeline, process_valuation_document_task

logger = logging.getLogger(__name__)


def _evidence_verdicts(document):
    """
    Evidence verdict counts for a memo's document, kept apart from the
    completeness score: completeness measures what the documents discuss,
    these say what an external comparison found. Counts come from the one
    canonical helper (ic_memo.coverage_counts); None when no Truth Delta exists.
    """
    from django.urls import reverse
    from .ic_memo import coverage_counts
    from .truth_delta_models import TruthDeltaReport
    from .vector_models import DocumentSource
    # Same rule as the evidence page (truth_delta_ui_view): when the newest run
    # found nothing to check, an older report is not the current answer.
    if document.verification_state == DocumentSource.NO_CLAIMS:
        return {'evidence_counts': None, 'evidence_url': ''}
    report = TruthDeltaReport.objects.filter(document=document).order_by('-created_at', '-id').first()
    if not report:
        return {'evidence_counts': None, 'evidence_url': ''}
    return {'evidence_counts': coverage_counts(report.claim_stats()),
            'evidence_url': reverse('zelda_api:truth_delta_ui', args=[document.id])}


def _query_from(request):
    """The search query from a request body: a stripped string, or '' for anything else."""
    query = request.data.get('query', '')
    return query.strip() if isinstance(query, str) else ''


class DocumentIngestView(APIView):
    """
    POST /api/v1/zelda/documents/ingest/
    
    Ingest a document, queue for Zelada intelligence processing,
    and trigger the Truth Delta verification engine.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]
    parser_classes = [MultiPartParser, FormParser]
    
    def post(self, request):
        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return Response(
                {"error": "No file provided. Use form-data key 'file'."},
                status=status.HTTP_400_BAD_REQUEST
            )

        # Unlike every model-backed upload path (pitch_deck, cim_document,
        # data_room), this view builds a DocumentSource by hand with no
        # ModelForm/full_clean() — so MaxFileSizeValidator never ran here,
        # and an arbitrarily large file would be read entirely into memory
        # by PyPDF2/python-pptx before anything rejected it. Same 25MB cap
        # used elsewhere for pitch decks/CIMs.
        from matchmaking.validators import MaxFileSizeValidator
        try:
            MaxFileSizeValidator(max_mb=25)(uploaded_file)
        except ValidationError as e:
            return Response({"error": str(e.message)}, status=status.HTTP_400_BAD_REQUEST)

        source_entity = request.data.get('source_entity', 'Unknown')
        document_type = request.data.get('document_type', 'other')

        valuation_tier = None
        if document_type == 'business_valuation':
            # No upload-time gate — everyone can always generate a
            # valuation. valuation_tier decides whether DocumentValuationView
            # renders it in full or redacts it to a free preview.
            from .quotas import valuation_tier_for_new_upload
            valuation_tier = valuation_tier_for_new_upload(request.user)
        else:
            from .quotas import has_credits_for, upgrade_message
            if not has_credits_for(request.user, 'memo'):
                return Response(
                    {"error": upgrade_message(request.user), "code": "quota_exceeded"},
                    status=status.HTTP_402_PAYMENT_REQUIRED
                )

        try:
            # Extract text from file
            from .utils import (
                EXTRACTION_FAILURE_MESSAGES, UNREADABLE_DOCUMENT_MESSAGE, ExtractionError,
                extract_text_from_file, has_usable_text, strip_page_markers,
            )
            try:
                extracted_text, page_count = extract_text_from_file(uploaded_file)
            except ExtractionError as failure:
                # Refused before any document or task exists: a failure to read
                # the file is never stored as the document's text.
                return Response(
                    {"error": EXTRACTION_FAILURE_MESSAGES[failure.reason], "code": failure.reason},
                    status=(status.HTTP_503_SERVICE_UNAVAILABLE if failure.reason == 'dependency_missing'
                            else status.HTTP_400_BAD_REQUEST),
                )

            # Whitespace counts as nothing: a deck of empty text boxes extracts
            # to newlines. Refused before any document or task exists.
            if not has_usable_text(extracted_text):
                return Response(
                    {"error": UNREADABLE_DOCUMENT_MESSAGE},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # 1. Create DocumentSource record
            doc = DocumentSource.objects.create(
                filename=uploaded_file.name,
                document_type=document_type,
                source_entity=source_entity,
                uploaded_by=request.user,
                raw_text_preview=strip_page_markers(extracted_text)[:1000],
                raw_text_full=extracted_text,
                total_word_count=len(strip_page_markers(extracted_text).split()),
                total_pages=page_count,
                status='ingested',
                **({'valuation_tier': valuation_tier} if valuation_tier else {}),
            )
            
            # 2. Queue for processing — valuation requests take a parallel path
            # (no Truth Delta trigger, different memo shape) from the standard
            # fundraising pipeline.
            if document_type == 'business_valuation':
                process_valuation_document_task.delay(doc.id, extracted_text)
            else:
                process_document_pipeline.delay(doc.id, extracted_text)

            # 3. BRIDGE: Trigger Truth Delta verification engine (async)
            # This makes the connection you requested.
            #initiate_truth_delta_verification.delay(doc.id)
            
            response_data = {
                'status': 'ingested',
                'document_id': doc.id,
                'filename': doc.filename,
                'source_entity': doc.source_entity,
                'polling_url': f'/api/v1/zelda/documents/{doc.id}/status/',
            }
            if document_type == 'business_valuation':
                response_data['valuation_url'] = f'/api/v1/zelda/documents/{doc.id}/valuation/'
                response_data['message'] = 'Document queued for business valuation analysis.'
            else:
                response_data['memo_url'] = f'/api/v1/zelda/documents/{doc.id}/memo/'
                response_data['verification_url'] = f'/api/v1/zelda/documents/{doc.id}/truth-delta/'
                response_data['message'] = 'Document queued for both Zelda Intelligence and Truth Delta verification.'

            return Response(response_data, status=status.HTTP_201_CREATED)
        
        except Exception as e:
            logger.error(f"Document ingestion error: {str(e)}")
            return Response(
                {"error": "Zelda couldn't process this document."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )


class DocumentStatusView(APIView):
    """
    GET /api/v1/zelda/documents/{document_id}/status/
    
    Poll the processing status of a document through the pipeline.
    Provides real-time updates on chunking, embedding, analysis progress.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            
            # Check authorization
            if doc.uploaded_by != request.user and not request.user.is_staff:
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )
            
            # Build status response
            response = {
                'document_id': doc.id,
                'filename': doc.filename,
                'status': doc.status,
                # `status` is the INTELLIGENCE pipeline's. It stays 'analyzed'
                # when Truth Delta dies, so a caller polling this endpoint
                # concluded the whole document was fine. Verification gets its
                # own answer, from the one authority both surfaces read.
                'verification_state': doc.verification_state,
                'confidence_score': doc.confidence_score,
                'created_at': doc.created_at.isoformat(),
            }
            
            # Add progress details
            if doc.status in ['chunking', 'chunked', 'embedding', 'embedded', 'analyzing', 'verifying']:
                chunks = doc.chunks.count()
                response['progress'] = {
                    'chunks_created': chunks,
                    'embeddings_generated': doc.chunks.filter(embedding_vector__isnull=False).count(),
                    'insights_extracted': doc.insights.count(),
                }
            
            # Add error if failed
            if doc.status == 'error':
                response['error'] = "Zelda couldn't complete this analysis. Please try again later."
            
            # Add memo link if complete
            if doc.status == 'analyzed' and hasattr(doc, 'memo'):
                response['memo_available'] = True
                response['memo_id'] = doc.memo.id
                response['memo_evidence_level'] = doc.memo.evidence_level
            
            return Response(response, status=status.HTTP_200_OK)
        
        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentMemoView(APIView):
    """
    GET /api/v1/zelda/documents/{document_id}/memo/
    
    Retrieve the generated intelligence memo with full source attribution.
    Only available after pipeline completes successfully.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]
    
    def get(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            
            # Check authorization
            # Check authorization
            # Allow: document owner, staff, or any authenticated investor
            viewer_is_investor = (
                getattr(request.user, 'accounts_investor_profile', None) is not None or
                getattr(request.user, 'match_investor_profile', None) is not None
            )
            if doc.uploaded_by != request.user and not request.user.is_staff and not viewer_is_investor:
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            # A company every discovery surface hides answers here exactly as a
            # missing document would -- 404, never 403, so walking document ids
            # can't confirm a private, archived or denied company is there.
            from .document_access import document_is_visible_to
            if not document_is_visible_to(request.user, doc):
                return Response(
                    {"error": "Document not found"},
                    status=status.HTTP_404_NOT_FOUND
                )

            if doc.is_hidden_by_staff and doc.uploaded_by != request.user and not request.user.is_staff:
                return Response(
                    {"error": "This document is currently under review and isn't visible yet."},
                    status=status.HTTP_403_FORBIDDEN
                )

            if not hasattr(doc, 'memo'):
                # A failed pipeline never writes a memo, so without this the
                # document would answer "not yet generated" forever and the
                # panel would poll a memo that can't arrive. The status view
                # is owner-only, so this is the only place an investor who
                # paid for the analysis can learn it failed. The internal
                # error_message stays out: a non-owner investor reads this.
                if doc.status == 'error':
                    return Response(
                        {"status": "failed", "error": "Zelda couldn't finish this analysis."},
                        status=status.HTTP_200_OK
                    )
                return Response(
                    {"status": "processing", "error": "Memo not yet generated. Check status endpoint."},
                    status=status.HTTP_202_ACCEPTED
                )

            memo = doc.memo

            # Free discovery signal for the founder even when the memo
            # content itself is Premium-locked below — "an investor showed
            # interest" should never be paywalled.
            if doc.uploaded_by != request.user and viewer_is_investor:
                from matchmaking.models import Application, log_investor_event
                founder_app = Application.objects.filter(user=doc.uploaded_by).first()
                if founder_app:
                    log_investor_event(request.user, founder_app, 'memo_view')

            from .truth_delta_models import _owner_is_premium
            memo_unlocked = request.user.is_staff or _owner_is_premium(doc.uploaded_by)

            if not memo_unlocked:
                is_owner = doc.uploaded_by == request.user
                locked_response = {
                    'memo_id': memo.id,
                    'document_id': doc.id,
                    'document_name': doc.source_entity,
                    'locked': True,
                    'is_owner': is_owner,
                    'generated_at': memo.created_at.isoformat(),
                }
                # An investor who spent an analysis on a founder without
                # Premium gets the Zelda Lite section set -- the same one the
                # IC memo page's lite tier shows -- instead of an empty lock
                # card. Only those fields leave the server; the rest of the
                # memo stays redacted. The owner's own locked view is unchanged.
                if not is_owner:
                    from .ic_memo import LITE_MEMO_SECTION_KEYS
                    from .disclaimers import DUE_DILIGENCE_DISCLAIMER
                    locked_response['tier'] = 'lite'
                    locked_response['lite_sections'] = {
                        key: memo_text(getattr(memo, key)) for key in sorted(LITE_MEMO_SECTION_KEYS)
                    }
                    locked_response['disclaimer'] = DUE_DILIGENCE_DISCLAIMER
                return Response(locked_response, status=status.HTTP_200_OK)

            # Serialize memo with full citations
            response = {
                'memo_id': memo.id,
                'document_id': doc.id,
                'document_name': doc.source_entity,
                'locked': False,
                'evidence_level': memo.evidence_level,
                'completeness_score': memo.completeness_score,
                **_evidence_verdicts(doc),
                'citations_count': memo.citations_count,
                'sections': {
                    'executive_summary': memo.executive_summary,
                    'problem_solution': memo.problem_solution,
                    'market_analysis': memo.market_analysis,
                    'team_assessment': memo.team_assessment,
                    'financial_analysis': memo.financial_analysis,
                    'risk_assessment': memo.risk_assessment,
                    'business_model_analysis': memo.business_model_analysis,
                    'information_readiness': memo.information_readiness,
                    'supported_points': memo_text(memo.supported_points),
                    'open_concerns': memo_text(memo.open_concerns),
                    'what_would_change_the_picture': memo_text(memo.what_would_change_the_picture),
                    'upside_scenario': memo_text(memo.upside_scenario),
                    'base_scenario': memo_text(memo.base_scenario),
                    'downside_scenario': memo_text(memo.downside_scenario),
                    'zelda_advantage': memo.zelda_advantage,
                    'questions_for_management': memo_text(memo.questions_for_management),
                },
                'insights_cited': [
                    {
                        'category': i.category,
                        'text': i.insight_text,
                        'confidence': i.confidence_score,
                        'sources': list(i.source_chunks.values_list('page_number', flat=True)),
                    }
                    for i in memo.insights_used.all()
                ],
                'generated_at': memo.created_at.isoformat(),
            }
            from .disclaimers import DUE_DILIGENCE_DISCLAIMER
            response['disclaimer'] = DUE_DILIGENCE_DISCLAIMER

            return Response(response, status=status.HTTP_200_OK)

        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentValuationView(APIView):
    """
    GET /api/v1/zelda/documents/{document_id}/valuation/

    Retrieve the generated business valuation report. Owner-or-staff only —
    unlike DocumentMemoView, there's no "any investor" carve-out, since a
    valuation report is a personal financial document, not matchmaking
    content meant for a matching audience.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)

            if doc.uploaded_by != request.user and not request.user.is_staff:
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            if not hasattr(doc, 'valuation_report'):
                return Response(
                    {"error": "Valuation report not yet generated. Check status endpoint."},
                    status=status.HTTP_202_ACCEPTED
                )

            report = doc.valuation_report

            # Computed fresh from the document's current insights rather
            # than trusting the stored confidence_score field, so this
            # works retroactively on reports generated before the
            # confidence formula/breakdown existed — no reprocessing
            # (and no extra Claude cost) needed for historical reports.
            from .confidence_breakdown import compute_confidence_breakdown, compute_overall_confidence, compute_financial_completeness
            from .intelligence_pipeline import ZeldaIntelligencePipelineV2
            from .valuation_preview import build_valuation_response
            insights = list(doc.insights.all())
            confidence_breakdown = compute_confidence_breakdown(insights)
            overall_confidence = compute_overall_confidence(insights) if insights else report.confidence_score
            # The viewer's own principal and text access, never the owner's: a
            # figure whose source the viewer may not read is marked unavailable.
            principal = Principal.from_request(request, label='zelda_api:document_valuation')
            facts = ZeldaIntelligencePipelineV2()._build_structured_context(doc, insights, principal)
            financial_completeness = compute_financial_completeness(facts)

            response = build_valuation_response(
                doc, report, insights, confidence_breakdown, overall_confidence,
                financial_completeness, doc.valuation_tier,
            )
            response['unavailable_evidence'] = [e['label'] for e in facts.get('_unavailable_evidence', [])]
            if doc.valuation_tier == 'preview':
                from .quotas import valuation_unlock_price
                purchase_type, _price = valuation_unlock_price(request.user)
                response['unlock_purchase_type'] = purchase_type
                # No amount: the unlock's STRIPE_VALUATION_*_PRICE_ID has not been
                # verified against the live catalog, so the page must not quote one.
                # Stripe Checkout shows the real price before payment.
            else:
                from .valuation_trend import get_previous_full_valuation, compute_valuation_trend, compute_valuation_drivers
                previous_doc, previous_report = get_previous_full_valuation(doc)
                if previous_report:
                    trend = compute_valuation_trend(report, previous_report)
                    if trend:
                        response['trend'] = trend
                        previous_facts = ZeldaIntelligencePipelineV2()._build_structured_context(
                            previous_doc, list(previous_doc.insights.all()), principal,
                        )
                        drivers = compute_valuation_drivers(facts, previous_facts)
                        if drivers:
                            response['valuation_drivers'] = drivers

            return Response(response, status=status.HTTP_200_OK)

        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentChunksView(APIView):
    """
    GET /api/v1/zelda/documents/{document_id}/chunks/
    
    Retrieve all chunks for a document with embeddings and relevance scores.
    Useful for debugging and understanding the chunking strategy.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            principal = Principal.from_request(request, label='zelda_api:document_chunks')

            if not authorize(principal).text_permitted(doc):
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            chunks = document_chunks(principal, doc)
            
            chunks_data = [
                {
                    'chunk_id': c.id,
                    'chunk_index': c.chunk_index,
                    'page': c.page_number,
                    'section': c.section_title,
                    'text': c.raw_text[:300] + '...' if len(c.raw_text) > 300 else c.raw_text,
                    'token_count': c.token_count,
                    'is_key_insight': c.is_key_insight,
                    'relevance_score': c.relevance_score,
                    'has_embedding': c.embedding_vector is not None,
                    'insights_count': c.insights.count(),
                }
                for c in chunks
            ]
            
            return Response({
                'document_id': doc.id,
                'total_chunks': chunks.count(),
                'chunks': chunks_data,
            }, status=status.HTTP_200_OK)
        
        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentInsightsView(APIView):
    """
    GET /api/v1/zelda/documents/{document_id}/insights/
    
    Retrieve all extracted insights with source attribution.
    Each insight links back to the chunks it was derived from.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            
            if doc.uploaded_by != request.user and not request.user.is_staff:
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )
            
            insights = doc.insights.all().order_by('-confidence_score')
            
            insights_data = [
                {
                    'insight_id': i.id,
                    'category': i.category,
                    'type': i.insight_type,
                    'text': i.insight_text,
                    'confidence': i.confidence_score,
                    'metric': f"{i.metric_value} {i.metric_unit}".strip() if i.metric_value else None,
                    'source_chunks': list(i.source_chunks.values_list('chunk_index', flat=True)),
                    'source_attribution': i.source_attribution,
                    'created_at': i.created_at.isoformat(),
                }
                for i in insights
            ]
            
            return Response({
                'document_id': doc.id,
                'insights_count': insights.count(),
                'insights': insights_data,
            }, status=status.HTTP_200_OK)
        
        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentSearchView(APIView):
    """
    POST /api/v1/zelda/documents/{document_id}/search/
    
    Vector semantic search within a document.
    Returns most relevant chunks with similarity scores.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            principal = Principal.from_request(request, label='zelda_api:document_search')

            if not authorize(principal).text_permitted(doc):
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            query = _query_from(request)
            if not query:
                return Response(
                    {"error": "Query required"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Vector search within document, scoped to this principal
            results = retriever.retrieve(principal, query, doc)
            
            return Response({
                'document_id': doc.id,
                'query': query,
                'results_count': len(results),
                'results': results,
                # Said explicitly, so "nothing in this document bears on the
                # question" is never inferred from an empty list.
                'no_relevant_evidence': not results,
            }, status=status.HTTP_200_OK)
        
        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )


class DocumentRAGView(APIView):
    """
    POST /api/v1/zelda/documents/{document_id}/rag/
    
    Retrieval-Augmented Generation: Get context for a query from document chunks.
    Returns assembled context with source citations for AI prompting.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request, document_id):
        try:
            doc = DocumentSource.objects.get(id=document_id)
            principal = Principal.from_request(request, label='zelda_api:document_rag')

            if not authorize(principal).text_permitted(doc):
                return Response(
                    {"error": "Not authorized"},
                    status=status.HTTP_403_FORBIDDEN
                )

            query = _query_from(request)
            if not query:
                return Response(
                    {"error": "Query required"},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # Validated before any retrieval: an unchecked top_k from the
            # request body sized the candidate list.
            try:
                top_k = validate_top_k(request.data.get('top_k'))
            except ValueError as e:
                return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

            # Retrieve context for RAG, scoped to this principal
            results = VectorRetriever(top_k=top_k).retrieve(principal, query, doc)
            
            # Assemble context
            context_text = ("Retrieved Context:\n\n" if results else
                            "No relevant evidence was found in this document for this query.\n")
            for i, result in enumerate(results, 1):
                page = result['page'] if result['page'] is not None else 'unknown'
                context_text += f"[Source {i} - Page {page}, {result['section']}]\n"
                context_text += result['text']
                context_text += f"\n[Relevance: {result['relevance']:.1%}]\n\n"
            
            return Response({
                'document_id': doc.id,
                'query': query,
                'context': context_text,
                'source_count': len(results),
                'no_relevant_evidence': not results,
                'sources': [
                    {
                        'chunk_id': r['id'],
                        'page': r['page'],
                        'section': r['section'],
                        'relevance': r['relevance'],
                    }
                    for r in results
                ],
            }, status=status.HTTP_200_OK)
        
        except DocumentSource.DoesNotExist:
            return Response(
                {"error": "Document not found"},
                status=status.HTTP_404_NOT_FOUND
            )
