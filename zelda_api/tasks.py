# zelda_api/tasks.py
"""
Celery async tasks for Zelda Intelligence Pipeline background processing.
Handles document ingestion, chunking, embedding, analysis, and memo generation
asynchronously to prevent blocking HTTP requests.
"""
import logging
from celery import shared_task
from django.utils import timezone
from .vector_models import DocumentSource
from .intelligence_pipeline import intelligence_pipeline
from .vector_models import DocumentChunk

logger = logging.getLogger(__name__)


@shared_task(bind=True, max_retries=3)
def process_document_pipeline(self, document_id: int, raw_text: str):
    """
    Main async task: Process a document through the complete Zelda Intelligence Pipeline.
    Handles chunking → embedding → analysis → verification. The memo, and
    the "analysis ready" notification, follow verification
    (generate_intelligence_memo).
    """
    try:
        logger.info(f"[Celery] Starting pipeline processing for document {document_id}")
        
        document = DocumentSource.objects.get(id=document_id)
        
        # 1. CLEANUP: Wipe existing chunks for this document before processing
        # This prevents the UNIQUE constraint error on re-runs or retries
        deleted_count, _ = DocumentChunk.objects.filter(document_id=document_id).delete()
        if deleted_count > 0:
            logger.info(f"[Celery] Purged {deleted_count} existing chunks for document {document_id}")
        
        # 2. Run the complete pipeline
        result = intelligence_pipeline.process_document(document, raw_text)
        
        if result['status'] == 'success':
            logger.info(f"[Celery] Pipeline complete for document {document_id}")

            return {
                'status': 'success',
                'document_id': document_id,
                'chunks': result['chunks_created'],
                'insights': result['insights_extracted'],
            }
        elif result.get('retryable') is False:
            # A retry can't make an unreadable document readable, and the
            # pipeline has already marked it failed.
            logger.warning(f"[Celery] Not retrying document {document_id}: {result['error']}")
            return {'status': 'error', 'document_id': document_id, 'error': result['error']}
        else:
            logger.error(f"[Celery] Pipeline failed for document {document_id}: {result['error']}")
            raise Exception(result['error'])
        
    except DocumentSource.DoesNotExist:
        logger.error(f"Document {document_id} not found")
        return {'status': 'error', 'error': 'Document not found'}
    
    except Exception as exc:
        logger.error(f"Pipeline error for document {document_id}: {str(exc)}")
        
        # Retry with exponential backoff
        retry_count = self.request.retries
        if retry_count < self.max_retries:
            countdown = 2 ** retry_count  # 2, 4, 8 seconds
            self.retry(exc=exc, countdown=countdown)
        else:
            # Mark document as failed after max retries
            document = DocumentSource.objects.get(id=document_id)
            document.status = 'error'
            document.error_message = f"Pipeline failed after {self.max_retries} retries: {str(exc)}"
            document.save()

            from ops.models import log_failed_task
            log_failed_task('zelda_api.tasks.process_document_pipeline', [document_id, raw_text], str(exc))

            return {'status': 'error', 'error': str(exc), 'retries_exhausted': True}


@shared_task(bind=True, max_retries=3)
def process_valuation_document_task(self, document_id: int, raw_text: str):
    """
    Parallel to process_document_pipeline for document_type='business_valuation':
    chunking → embedding → analysis → valuation report generation. No Truth
    Delta trigger — valuation isn't a fundraising claim to verify.
    """
    try:
        logger.info(f"[Celery] Starting valuation pipeline for document {document_id}")

        document = DocumentSource.objects.get(id=document_id)

        deleted_count, _ = DocumentChunk.objects.filter(document_id=document_id).delete()
        if deleted_count > 0:
            logger.info(f"[Celery] Purged {deleted_count} existing chunks for document {document_id}")

        result = intelligence_pipeline.process_valuation_document(document, raw_text)

        if result['status'] == 'success':
            logger.info(f"[Celery] Valuation pipeline complete for document {document_id}")
            # The pitch-deck pipeline notifies through notify_document_processed;
            # this path never did, so a finished valuation told nobody. A
            # failure was already covered by the post_save error signal.
            from .terminal_notifications import notify_terminal_state
            notify_terminal_state(document, succeeded=True)
            return {
                'status': 'success',
                'document_id': document_id,
                'chunks': result['chunks_created'],
                'insights': result['insights_extracted'],
            }
        else:
            logger.error(f"[Celery] Valuation pipeline failed for document {document_id}: {result['error']}")
            raise Exception(result['error'])

    except DocumentSource.DoesNotExist:
        logger.error(f"Document {document_id} not found")
        return {'status': 'error', 'error': 'Document not found'}

    except Exception as exc:
        logger.error(f"Valuation pipeline error for document {document_id}: {str(exc)}")

        retry_count = self.request.retries
        if retry_count < self.max_retries:
            countdown = 2 ** retry_count
            self.retry(exc=exc, countdown=countdown)
        else:
            document = DocumentSource.objects.get(id=document_id)
            document.status = 'error'
            document.error_message = f"Valuation pipeline failed after {self.max_retries} retries: {str(exc)}"
            document.save()

            from ops.models import log_failed_task
            log_failed_task('zelda_api.tasks.process_valuation_document_task', [document_id, raw_text], str(exc))

            return {'status': 'error', 'error': str(exc), 'retries_exhausted': True}


@shared_task
def process_document_chunking_only(document_id: int, raw_text: str):
    """
    Focused task: Only chunk a document (lighter weight).
    Useful for quick preview generation.
    """
    try:
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'chunking'
        document.save()
        
        result = intelligence_pipeline._chunk_document(document, raw_text)
        
        if 'error' not in result:
            document.status = 'chunked'
            document.save()
            return {'status': 'success', 'chunks': result['chunk_count']}
        else:
            raise Exception(result['error'])
    
    except Exception as exc:
        logger.error(f"Chunking error for document {document_id}: {str(exc)}")
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'error'
        document.error_message = str(exc)
        document.save()
        return {'status': 'error', 'error': str(exc)}


@shared_task
def embed_document_chunks(document_id: int):
    """
    Focused task: Generate embeddings for an already-chunked document.
    Can be run independently or as part of the full pipeline.
    """
    try:
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'embedding'
        document.save()
        
        result = intelligence_pipeline._embed_chunks(document)
        
        if 'error' not in result:
            document.status = 'embedded'
            document.save()
            logger.info(f"Embedded {result['embedded_count']} chunks for document {document_id}")
            return {'status': 'success', 'embedded': result['embedded_count']}
        else:
            raise Exception(result['error'])
    
    except Exception as exc:
        logger.error(f"Embedding error for document {document_id}: {str(exc)}")
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'error'
        document.error_message = str(exc)
        document.save()
        return {'status': 'error', 'error': str(exc)}


@shared_task
def analyze_document_insights(document_id: int, raw_text: str):
    """
    Focused task: Run intelligent analysis and extract insights.
    Requires document to already be chunked and embedded.
    """
    try:
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'analyzing'
        document.save()
        
        result = intelligence_pipeline._analyze_document(document, raw_text)
        
        if 'error' not in result:
            logger.info(f"Extracted {len(result['insights'])} insights for document {document_id}")
            return {'status': 'success', 'insights': len(result['insights'])}
        else:
            raise Exception(result['error'])
    
    except Exception as exc:
        logger.error(f"Analysis error for document {document_id}: {str(exc)}")
        document = DocumentSource.objects.get(id=document_id)
        document.status = 'error'
        document.error_message = str(exc)
        document.save()
        return {'status': 'error', 'error': str(exc)}


@shared_task
def generate_intelligence_memo(document_id: int):
    """
    The memo stage: runs once verification reaches a terminal state
    (truth_delta_tasks.verification_finished), including on a re-run.

    Acts as the document's owner -- the memo is the owner's artifact -- and
    builds a GroundedContext, which refuses rather than proceeding if there
    is no owner or the owner may not read the document. The memo is written
    from that context alone. Status updates are targeted (.update), so they
    never overwrite the verification fields Truth Delta just wrote.
    """
    from .grounded_context import GroundedContext
    from .principal import ORIGIN_TASK, Principal

    try:
        document = DocumentSource.objects.defer('raw_text_full', 'raw_text_preview').get(id=document_id)
        # A paid IC Memo is written by the evidence renderer or not at all: on a worker that is not renderer-ready
        # this raises, no memo is written, and the order fails with a retry instead of receiving the generated text.
        from .ic_memo_readiness import require_renderer
        require_renderer(document_id)
        principal = Principal.for_user(document.uploaded_by, ORIGIN_TASK,
                                       label='zelda_api.tasks.generate_intelligence_memo')
        # QA flag (default off): the context also carries the records the evidence renderer writes from.
        from django.conf import settings
        context = GroundedContext.build(principal, document, evidence_records=getattr(
            settings, 'ZELDA_IC_MEMO_EVIDENCE_RENDERER', False))

        result = intelligence_pipeline._generate_memo(context)

        if 'error' not in result:
            DocumentSource.objects.filter(id=document_id).update(
                status='analyzed',
                confidence_score=result['completeness_score'],
                processed_at=timezone.now(),
            )
            logger.info(f"Memo generated for document {document_id}")
            notify_document_processed.delay(document_id)
            return {'status': 'success', 'memo_id': result['memo_id']}
        else:
            raise Exception(result['error'])

    except Exception as exc:
        logger.error(f"Memo generation error for document {document_id}: {str(exc)}")
        from .vector_models import IntelligenceMemo
        if IntelligenceMemo.objects.filter(document_id=document_id).exists():
            # A regeneration failed; the earlier memo stands and so does the
            # document. Logged, not surfaced as a broken document.
            return {'status': 'error', 'error': str(exc), 'kept_previous_memo': True}
        DocumentSource.objects.filter(id=document_id).update(status='error', error_message=str(exc))
        return {'status': 'error', 'error': str(exc)}


@shared_task
def notify_document_processed(document_id: int):
    """
    Notification task: Called when pipeline completes successfully.
    Sends user notification (email, webhook, etc).
    """
    try:
        document = DocumentSource.objects.get(id=document_id)
        user = document.uploaded_by
        
        logger.info(f"Document {document.filename} processed for user {user.username}")

        # A durable "your analysis is ready" the user can come back to, since
        # the report page only tells them while they are on it. Email and
        # webhook delivery are deliberately out of scope.
        from .terminal_notifications import notify_terminal_state
        notify_terminal_state(document, succeeded=True)

        return {'status': 'notified', 'user_id': user.id}
    
    except Exception as exc:
        logger.warning(f"Notification error for document {document_id}: {str(exc)}")


@shared_task
def batch_process_unprocessed_documents():
    """
    Batch task: Find and process all documents that haven't been analyzed yet.
    Can be run on a schedule (e.g., every 30 minutes).
    """
    try:
        unprocessed = DocumentSource.objects.filter(
            status__in=['ingested', 'chunked', 'embedded']
        ).order_by('created_at')[:10]  # Batch of 10
        
        processed_count = 0
        for doc in unprocessed:
            # Queue for processing
            process_document_pipeline.delay(doc.id, doc.raw_text_full or doc.raw_text_preview)
            processed_count += 1
        
        logger.info(f"Queued {processed_count} documents for batch processing")
        return {'status': 'success', 'queued': processed_count}
    
    except Exception as exc:
        logger.error(f"Batch processing error: {str(exc)}")
        return {'status': 'error', 'error': str(exc)}


@shared_task
def cleanup_old_documents(days: int = 30):
    """
    Maintenance task: Clean up old processed documents.
    Run periodically to manage storage.
    """
    try:
        from datetime import timedelta
        cutoff_date = timezone.now() - timedelta(days=days)
        
        old_docs = DocumentSource.objects.filter(
            processed_at__lt=cutoff_date,
            status='analyzed'
        )
        
        deleted_count = old_docs.count()
        old_docs.delete()
        
        logger.info(f"Deleted {deleted_count} documents older than {days} days")
        return {'status': 'success', 'deleted': deleted_count}
    
    except Exception as exc:
        logger.error(f"Cleanup error: {str(exc)}")
        return {'status': 'error', 'error': str(exc)}

@shared_task
def generate_peer_market_benchmark(benchmark_id: int):
    """Generate one Founder/Seller Peer Market Benchmark in the worker."""
    from .peer_benchmark import generate_benchmark
    try:
        benchmark = generate_benchmark(benchmark_id)
        return {'status': benchmark.status, 'benchmark_id': benchmark.id}
    except Exception as exc:
        logger.error("Peer Market Benchmark generation error for %s: %s", benchmark_id, exc)
        return {'status': 'error', 'benchmark_id': benchmark_id, 'error': str(exc)}
