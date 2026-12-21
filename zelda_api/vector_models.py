# zelda_api/vector_models.py
"""
Zelda Vector Intelligence Layer
The central nervous system for document understanding, chunking, embedding,
retrieval, and contextual AI analysis with source attribution.
"""
from django.db import models
from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from datetime import datetime
from .protocol import FoundryStandardMixin


class DocumentSource(FoundryStandardMixin, models.Model):
    """
    Represents an ingested document (PDF, PPTX, etc).
    Gateway to the entire intelligence pipeline.
    """
    source_name = "document_sources"
    
    SOURCE_TYPES = [
        ('pitch_deck', 'Pitch Deck'),
        ('financial_model', 'Financial Model'),
        ('business_plan', 'Business Plan'),
        ('whitepaper', 'Whitepaper'),
        ('research', 'Research Report'),
        ('portfolio', 'Investor Portfolio'),
        ('business_valuation', 'Business Valuation Request'),
        ('other', 'Other'),
    ]
    
    STATUS_CHOICES = [
        ('ingested', 'Ingested'),
        ('chunking', 'Chunking'),
        ('chunked', 'Chunked'),
        ('embedding', 'Embedding'),
        ('embedded', 'Embedded'),
        ('analyzing', 'Analyzing'),
        ('verifying', 'Verifying'),
        ('analyzed', 'Analyzed'),
        ('error', 'Error'),
    ]
    

    
    # Metadata
    filename = models.CharField(max_length=255)
    document_type = models.CharField(max_length=20, choices=SOURCE_TYPES, default='pitch_deck')
    source_entity = models.CharField(max_length=255, help_text="Founder name, investor name, or source")
    is_external_subject = models.BooleanField(default=False, help_text='Evidence about another business, never the uploader profile.')
    is_product_input = models.BooleanField(default=False, help_text='Unprocessed evidence staged for a one-time Zelda purchase.')
    external_cik = models.CharField(max_length=10, blank=True, help_text='SEC identity selected through the shared resolver, when available.')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='zelda_documents')
    
    # Content summary
    raw_text_preview = models.TextField(blank=True, help_text="First 1000 chars for reference")
    raw_text_full = models.TextField(blank=True, default='')
    total_pages = models.IntegerField(default=0)
    total_word_count = models.IntegerField(default=0)
    
    # Pipeline status
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='ingested')
    
    # Intelligence scores
    confidence_score = models.FloatField(default=0.0, help_text="0.0-1.0 overall analysis confidence")
    intelligence_rank = models.IntegerField(default=0, help_text="Ranking by quality/relevance")
    
    # Error tracking
    error_message = models.TextField(blank=True)

    # Truth Delta run tracking. Separate from `status`/`error_message`, which
    # track the INTELLIGENCE pipeline -- a document can be fully 'analyzed'
    # while verification died, which is exactly how a failed run came to be
    # presented as "hasn't been run yet". Without a durable record there is
    # nothing to distinguish a crash from a run that has not started, and
    # "still working" from "this will never arrive".
    verification_failed_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When Truth Delta verification last failed. Cleared by a successful run.")
    # Staff and logs only. An end user is told that it failed and what they can
    # do, never a database error -- see pages/tests_exception_responses.py.
    verification_error = models.TextField(
        blank=True, help_text="Technical cause of the last verification failure. Never shown to end users.")
    # A run that completed and found nothing to check. Without it that outcome
    # wrote nothing at all, so it was indistinguishable from a run that never
    # started: the status endpoint said 'pending' forever and the memo said
    # verification had not run. It is not "no public data found" -- no claim
    # ever reached a public source.
    verification_no_claims_at = models.DateTimeField(
        null=True, blank=True,
        help_text="When Truth Delta last completed with no claims to verify. Cleared by a report or a failure.")

    # Staff moderation — default False means nothing changes for any
    # existing document; only takes effect once a staff member hides one.
    is_hidden_by_staff = models.BooleanField(default=False, help_text="Hides this document from everyone except the owner and staff.")

    # business_valuation only — everyone can always generate a valuation
    # now (see DocumentIngestView), but only 'full' renders the number,
    # methodology, and complete risk list; 'preview' redacts those
    # server-side (see DocumentValuationView) until unlocked via a
    # per-document purchase or an included plan allowance. Default 'full'
    # so every other document_type, and every valuation generated before
    # this field existed, is unaffected.
    VALUATION_TIER_CHOICES = [('preview', 'Preview'), ('full', 'Full')]
    valuation_tier = models.CharField(max_length=10, choices=VALUATION_TIER_CHOICES, default='full')
    # Deck sentences no extracted record holds, counted at analysis (zelda_api/deck_coverage.py). None: not
    # measured. The memo may call something "not disclosed in the deck" only when this is 0 or the deck says so.
    extraction_uncovered_sentences = models.PositiveIntegerField(null=True, blank=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    processed_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        app_label = 'zelda_api'
        ordering = ['-created_at']
        verbose_name = "Document Source"
        verbose_name_plural = "Document Sources"
        indexes = [
            models.Index(fields=['status', '-created_at']),
            models.Index(fields=['source_entity']),
        ]
    
    PENDING, FAILED, COMPLETE, NO_CLAIMS = 'pending', 'failed', 'complete', 'no_claims'

    @property
    def verification_state(self):
        """
        'pending' | 'failed' | 'complete' | 'no_claims' -- one authority, because the report
        page and the status endpoint each concluded independently that a
        document was fine: the endpoint reports the intelligence pipeline's
        status (still 'analyzed' when verification died), and the page treated
        "no report" as "hasn't been run yet".

        A failure only stands while it is the LATEST word. A report written
        after the failure means a retry worked; a failure after the newest
        report means the retry did not, and a stale report must not be
        presented as the current answer.

        The same rule holds for a run that found no claims: each terminal
        outcome stands only while it is the newest. The writers clear the
        superseded timestamps too, but this does not rely on them having done
        so -- a stale timestamp left behind must still lose. On a tie the
        report wins, as it always has against a failure.
        """
        from .truth_delta_models import TruthDeltaReport
        latest = (TruthDeltaReport.objects.filter(document=self)
                  .order_by('-created_at').first())
        outcomes = [
            (when, rank, state) for when, rank, state in (
                (latest.created_at if latest else None, 2, self.COMPLETE),
                (self.verification_failed_at, 1, self.FAILED),
                (self.verification_no_claims_at, 0, self.NO_CLAIMS),
            ) if when is not None
        ]
        if not outcomes:
            return self.PENDING
        return max(outcomes)[2]

    def get_serialized_data(self):
        return {
            "id": self.id,
            "filename": self.filename,
            "document_type": self.document_type,
            "source_entity": self.source_entity,
            "status": self.status,
            "confidence_score": self.confidence_score,
            "total_chunks": self.chunks.count(),
            "created_at": self.created_at.isoformat(),
        }
    
    def __str__(self):
        return f"{self.filename} ({self.source_entity})"


class DocumentChunk(FoundryStandardMixin, models.Model):
    """
    A semantic chunk extracted from a document.
    Chunks are typically 300-500 tokens, with overlaps for context.
    """
    source_name = "document_chunks"
    
    document = models.ForeignKey(DocumentSource, on_delete=models.CASCADE, related_name='chunks')
    
    # Position in document
    chunk_index = models.IntegerField(help_text="Order in the document (0-indexed)")
    # The REAL slide/page number from extraction markers, or None when the
    # source has none (zelda_api.chunking). Never a split position. Rows
    # chunked before this carry a legacy split index until reprocessed.
    page_number = models.IntegerField(null=True, blank=True, default=None,
                                      help_text="Slide/page this chunk came from; null when unknown")
    section_title = models.CharField(max_length=255, blank=True, help_text="e.g., 'Problem Statement', 'Market Size'")
    
    # Content
    raw_text = models.TextField(help_text="The actual text chunk")
    token_count = models.IntegerField(help_text="Approximate token count for this chunk")
    
    # Vector embedding (PostgreSQL pgvector or similar)
    # If using pgvector: use VectorField from django-pgvector
    # For now, we'll store as JSON array for compatibility
    embedding_vector = models.JSONField(null=True, blank=True, help_text="Vector embedding (list of floats)")
    # Which scheme produced embedding_vector (EmbeddingEngine.label()). Blank
    # until embedded; never a model name no model produced.
    embedding_model = models.CharField(max_length=100, default='', blank=True)
    
    # Metadata
    is_key_insight = models.BooleanField(default=False, help_text="Marked as particularly important")
    relevance_score = models.FloatField(default=0.5, help_text="0.0-1.0 relevance for the document topic")
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    embedded_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        app_label = 'zelda_api'
        ordering = ['document', 'chunk_index']
        unique_together = [['document', 'chunk_index']]
        verbose_name = "Document Chunk"
        verbose_name_plural = "Document Chunks"
        indexes = [
            models.Index(fields=['document', 'chunk_index']),
            models.Index(fields=['is_key_insight']),
        ]
    
    def get_serialized_data(self):
        return {
            "id": self.id,
            "document_id": self.document.id,
            "chunk_index": self.chunk_index,
            "page_number": self.page_number,
            "section": self.section_title,
            "token_count": self.token_count,
            "is_key_insight": self.is_key_insight,
            "relevance": self.relevance_score,
        }
    
    def __str__(self):
        return f"{self.document.filename} - Chunk {self.chunk_index}"


class IntelligenceInsight(FoundryStandardMixin, models.Model):
    """
    A single AI-derived insight with full source attribution.
    Links back to the specific chunks that informed it.
    """
    source_name = "intelligence_insights"
    
    INSIGHT_TYPES = [
        ('metric', 'Metric Extraction'),
        ('trend', 'Trend Analysis'),
        ('risk', 'Risk Assessment'),
        ('opportunity', 'Opportunity'),
        ('statement', 'Key Statement'),
        ('assumption', 'Assumption'),
        ('recommendation', 'Recommendation'),
        ('other', 'Other'),
    ]
    
    document = models.ForeignKey(DocumentSource, on_delete=models.CASCADE, related_name='insights')
    insight_type = models.CharField(max_length=20, choices=INSIGHT_TYPES, default='statement')
    
    # The insight itself
    category = models.CharField(max_length=100, help_text="e.g., 'TAM', 'Team Size', 'Risk'")
    insight_text = models.TextField(help_text="The actual insight extracted")
    
    # Source chunks (many-to-many with attribution)
    source_chunks = models.ManyToManyField(DocumentChunk, related_name='insights', help_text="Chunks this insight was derived from")
    
    # Confidence & validation
    confidence_score = models.FloatField(default=0.7, help_text="0.0-1.0 confidence in this insight")
    source_attribution = models.CharField(max_length=255, blank=True, help_text="e.g., 'Slide 5', 'Page 3, paragraph 2'")
    # The source the deck itself gives for this statement ("Source: Pallet Ledger survey of 40 warehouse operators, May
    # 2026" under the figure), read at extraction from the line under it (deck_lines.stated_source).
    # db_default too (0050): code that predates 0048 inserts insights without this column, so the database supplies
    # '' for it. That keeps the release before this one able to write insights (rollback) and keeps any write between
    # 0048 and 0050 from failing. Python code still sets default='' itself.
    stated_source = models.CharField(max_length=255, blank=True, default='', db_default='')
    
    # Quantified metrics (if applicable)
    metric_value = models.CharField(max_length=100, blank=True, help_text="e.g., '$5M', '50 employees'")
    metric_unit = models.CharField(max_length=50, blank=True, help_text="e.g., 'USD', 'headcount'")
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        app_label = 'zelda_api'
        ordering = ['-confidence_score', '-created_at']
        verbose_name = "Intelligence Insight"
        verbose_name_plural = "Intelligence Insights"
        indexes = [
            models.Index(fields=['document', 'insight_type']),
            models.Index(fields=['category']),
            models.Index(fields=['-confidence_score']),
        ]
    
    def get_serialized_data(self):
        return {
            "id": self.id,
            "document_id": self.document.id,
            "type": self.insight_type,
            "category": self.category,
            "insight": self.insight_text,
            "confidence": self.confidence_score,
            "metric": f"{self.metric_value} {self.metric_unit}".strip() if self.metric_value else None,
            "source_attribution": self.source_attribution,
        }
    
    def __str__(self):
        return f"{self.document.filename} - {self.category}: {self.insight_text[:50]}"


class IntelligenceMemo(FoundryStandardMixin, models.Model):
    """
    A compiled executive intelligence memo built from retrieved insights.
    This is what founders/investors see: highly contextual, source-cited, structured.
    """
    source_name = "intelligence_memos"
    
    document = models.OneToOneField(DocumentSource, on_delete=models.CASCADE, related_name='memo')
    
    # Memo content (markdown formatted)
    executive_summary = models.TextField(help_text="High-level overview with key metrics")
    problem_solution = models.TextField(blank=True, help_text="Problem statement and proposed solution")
    market_analysis = models.TextField(blank=True, help_text="TAM, SAM, SOM with sources")
    team_assessment = models.TextField(blank=True, help_text="Team experience, background, gaps")
    financial_analysis = models.TextField(blank=True, help_text="Revenue, burn, runway, unit economics")
    risk_assessment = models.TextField(blank=True, help_text="Key risks and mitigation strategies")
    business_model_analysis = models.TextField(
        help_text="How the company makes money, who its customers are, what drives growth, "
                  "and what evidence supports each — no conclusion about what to do about it",
    )
    information_readiness = models.TextField(
        blank=True,
        help_text="0-100 score for how complete and reviewable the information is — not an assessment of whether an investment should be made",
    )

    # Zelda Lite section additions — evidence-grounded, same "insufficient
    # data" discipline as every section above, not free-associated summary
    # text. Deliberately separate fields (not sub-bullets of an existing
    # section) so the Lite/AI template split (zelda_api/ic_memo.py's
    # LITE_MEMO_SECTION_KEYS) can address each independently.
    supported_points = models.TextField(blank=True, help_text="2-4 points the disclosed evidence supports, each cited")
    open_concerns = models.TextField(blank=True, help_text="2-4 gaps, omissions or contradictions that remain unresolved, each cited")
    what_would_change_the_picture = models.TextField(blank=True, help_text="The single most important missing piece of evidence")

    # Zelda AI-only additions (see LITE_MEMO_SECTION_KEYS) — scenario analysis,
    # framed as what would have to be true rather than a case for or against a
    # transaction, and an honest note on what evidence-grounding actually added
    # here, not marketing copy about the platform in general.
    upside_scenario = models.TextField(blank=True, help_text="What would have to be true for the favourable reading, and what evidence bears on it")
    base_scenario = models.TextField(blank=True, help_text="What follows if the disclosed facts and current trajectory hold")
    downside_scenario = models.TextField(blank=True, help_text="What would have to be true for the unfavourable reading, and what evidence bears on it")
    zelda_advantage = models.TextField(blank=True, help_text="What this evidence-grounded pass surfaced that a generic AI summary would likely miss")

    questions_for_management = models.TextField(blank=True, help_text="Open questions the deck does not answer")

    # Source tracking
    insights_used = models.ManyToManyField(IntelligenceInsight, related_name='memos')
    retrieved_context = models.TextField(help_text="Raw context assembled from retrieval")
    
    # Quality metrics
    completeness_score = models.FloatField(default=0.0, help_text="0.0-1.0 memo completeness")
    citations_count = models.IntegerField(default=0, help_text="Number of source citations")
    
    # Evidence level, not a verdict. This field used to hold a four-value
    # buy-or-decline verdict generated by Claude and shown to paying investors
    # on the same page as a disclaimer saying the report is not investment
    # advice. Interlink Foundry reports what the evidence shows and leaves the
    # decision to the reader, so the field itself was replaced — renaming the
    # labels alone would have left the verdict underneath. Migration 0023 does
    # the rename and resets existing rows to NOT_CLASSIFIED, because an old
    # verdict cannot be honestly translated into an evidence rating.
    evidence_level = models.CharField(
        max_length=20,
        choices=[
            ('WELL_EVIDENCED', 'Well evidenced'),
            ('PARTLY_EVIDENCED', 'Partly evidenced'),
            ('LIMITED_EVIDENCE', 'Limited evidence'),
            ('LITTLE_EVIDENCE', 'Little evidence found'),
            ('NOT_CLASSIFIED', 'Not classified'),
        ],
        default='NOT_CLASSIFIED',
        help_text="How much of what the company states is supported by evidence Zelda "
                  "could find. Never a view on whether to invest.",
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        app_label = 'zelda_api'
        ordering = ['-created_at']
        verbose_name = "Intelligence Memo"
        verbose_name_plural = "Intelligence Memos"
    
    def get_serialized_data(self):
        return {
            "id": self.id,
            "document_id": self.document.id,
            "executive_summary": self.executive_summary[:500],
            "evidence_level": self.evidence_level,
            "completeness": self.completeness_score,
            "citations": self.citations_count,
            "created_at": self.created_at.isoformat(),
        }

    @property
    def readiness_score(self):
        """
        information_readiness is free text (Claude is prompted to format it
        as "Score: XX/100\n..."), not a clean numeric field — this parses
        that out for anything that needs a plain number (e.g. the public
        readiness badge). Returns None rather than guessing when the text
        doesn't match the expected format.
        """
        import re
        match = re.search(r'Score:\s*(\d{1,3})', self.information_readiness or '')
        if not match:
            return None
        score = int(match.group(1))
        return min(score, 100)

    def __str__(self):
        return f"Memo: {self.document.filename}"


class BusinessValuationReport(FoundryStandardMixin, models.Model):
    """
    Business memo + risk report + valuation summary for a
    document_type='business_valuation' DocumentSource. A parallel output
    to IntelligenceMemo (which is fundraising-shaped and OneToOne to
    DocumentSource, so it can't also hold a valuation report) — generated
    by ZeldaIntelligencePipelineV2.process_valuation_document() instead of
    the standard memo path.
    """
    source_name = "business_valuation_reports"

    document = models.OneToOneField(DocumentSource, on_delete=models.CASCADE, related_name='valuation_report')

    business_overview = models.TextField(blank=True)
    financial_summary = models.TextField(blank=True)
    risk_report = models.TextField(blank=True)
    valuation_summary = models.TextField(blank=True)
    valuation_low = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    valuation_high = models.DecimalField(max_digits=15, decimal_places=2, null=True, blank=True)
    confidence_score = models.FloatField(default=0.0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = 'zelda_api'
        verbose_name = "Business Valuation Report"
        verbose_name_plural = "Business Valuation Reports"

    @property
    def range_basis_label(self):
        """'Estimated enterprise value (EV/Revenue)' for a range the gate computed, else ''."""
        from .valuation_gate import range_basis_label
        return range_basis_label(self.valuation_summary)

    def get_serialized_data(self):
        return {
            "id": self.id,
            "document_id": self.document.id,
            "valuation_summary": self.valuation_summary[:500],
            "valuation_low": str(self.valuation_low) if self.valuation_low is not None else None,
            "valuation_high": str(self.valuation_high) if self.valuation_high is not None else None,
            "confidence_score": self.confidence_score,
            "created_at": self.created_at.isoformat(),
        }

    def __str__(self):
        return f"Valuation: {self.document.filename}"
