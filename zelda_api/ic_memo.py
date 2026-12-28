"""
Investment Committee (IC) Memo Generator — synthesizes existing AI-generated
content (IntelligenceMemo, TruthDeltaReport, BusinessValuationReport) plus
pitch-deck engagement analytics and financials into one shareable document.

Deliberately NOT a new generation pipeline: no new Celery task, no new
persisted model. The memo is assembled fresh from whatever already exists
for the founder every time it's requested, so it can never go stale the
way a cached/persisted snapshot would.
"""
import re

from .vector_models import DocumentSource, IntelligenceMemo, BusinessValuationReport
from .document_access import company_document_filter
from .truth_delta_models import TruthDeltaReport
from .work_done import work_done_summary
from .memo_lists import memo_list_items, memo_text
from .report_timeline import document_milestones, timeline
from .report_visuals import ic_memo_chart

# Same ordered section list as loadMemo() in
# templates/includes/zelda_ai_assistant_enhanced.html (~line 1199) — kept in
# sync deliberately so the IC memo and the in-app sidebar preview never
# show different section labels for the same underlying data.
MEMO_SECTIONS = [
    ('executive_summary', 'Executive Summary'),
    ('problem_solution', 'Problem & Solution'),
    ('market_analysis', 'Market Analysis'),
    ('team_assessment', 'Team Assessment'),
    ('financial_analysis', 'Financial Analysis'),
    ('risk_assessment', 'Risk Assessment'),
    ('business_model_analysis', 'Business Model & Growth Analysis'),
    ('information_readiness', 'Information Readiness'),
    ('supported_points', 'Supported Points'),
    ('open_concerns', 'Open Concerns'),
    ('what_would_change_the_picture', 'What Would Change the Picture'),
    ('upside_scenario', 'Upside Scenario'),
    ('base_scenario', 'Base Scenario'),
    ('downside_scenario', 'Downside Scenario'),
    ('zelda_advantage', 'Zelda Advantage'),
    ('questions_for_management', 'Questions for Management'),
]


def can_view_ic_memo(request_user, founder_application):
    """
    Owner + staff always. Otherwise only an investor with an ACCEPTED
    Connection to this founder — deliberately tighter than the existing
    DocumentMemoView, which lets any authenticated investor view any
    founder's memo with no connection check. A generated, forwardable IC
    memo is a bigger surface than an in-app preview, so it's scoped to
    investors who've actually been introduced.
    """
    if not request_user or not request_user.is_authenticated:
        return False
    if request_user == founder_application.user or request_user.is_staff:
        return True

    investor_profile = getattr(request_user, 'match_investor_profile', None)
    if not investor_profile:
        return False

    from matchmaking.models import Connection
    return Connection.objects.filter(
        investor=investor_profile, founder=founder_application, status='ACCEPTED'
    ).exists()


def ic_memo_unlocked(request_user, founder_application):
    """
    Separate from can_view_ic_memo's access gate: whether the FULL Zelda AI
    memo is unlocked, vs. Zelda Lite. Gated on the FOUNDER's own Premium,
    not the investor's — this is a founder-controlled asset (their
    investor report to share), so gating it on the investor's premium
    instead would let a founder ask to be connected and have investors
    keep viewing it for free with no one ever paying. Staff bypass for
    support purposes.
    """
    if request_user.is_staff:
        return True
    return founder_application.is_premium


# Zelda Lite shows the sections that answer "would an investment committee
# want to look closer?" — thesis, readiness, and the evidence-cited
# strengths/concerns/decision-changer that came out of the same structured-
# fields pass. Everything else (financial/market/team/risk detail, bull/
# base/bear scenario analysis, the Zelda Advantage note, Truth Delta,
# valuation, deck engagement) is the "what would they actually say and why"
# depth reserved for Zelda AI.
LITE_MEMO_SECTION_KEYS = {
    'business_model_analysis', 'information_readiness',
    'supported_points', 'open_concerns', 'what_would_change_the_picture',
}

# The Zelda Intelligence Report is the *orientation* layer — "what is this
# company, why did it surface, what did Zelda notice, where to look next."
# It no longer reproduces any of the memo's descriptive sections
# (problem/market/team/financial/risk); those live once, in the IC Memo.
# See zelda_report_observations() for the synthesis it shows instead.


def latest_analyzed_pitch_deck_and_memo(founder_user):
    """
    The most recent *analyzed* pitch-deck DocumentSource for a founder and
    its IntelligenceMemo — or (doc_or_None, None). One lookup, shared by
    the IC Memo and the Zelda Intelligence Report so the two can never
    disagree about which memo is "the" memo for a founder.
    """
    doc = (
        DocumentSource.objects.filter(
            **company_document_filter(founder_user), document_type='pitch_deck', status='analyzed'
        )
        .order_by('-created_at')
        .first()
    )
    return doc, (doc.memo if (doc and hasattr(doc, 'memo')) else None)


def truth_delta_signal(pitch_deck_doc):
    """
    A read-only, embeddable view of a deck's existing TruthDeltaReport:
    score, summary, and the verified / no-external-data coverage split
    (straight from TruthDeltaReport.verifiability_stats() — nothing is
    recomputed here). Returns None when no report exists. Shared by the IC
    Memo's Truth Delta section and the Zelda Report's verification card so
    both embed the *same* numbers and neither duplicates the engine.
    """
    report = pitch_deck_doc.truthdeltareport_set.first() if pitch_deck_doc else None
    if not report or (pitch_deck_doc.verification_no_claims_at and
                      pitch_deck_doc.verification_no_claims_at > report.created_at):
        return None
    # Claim counts (RA-104): "Claims checked" and "(of N)" count the same rows.
    counts = coverage_counts(report.claim_stats())
    return {
        'overall_truth_score': report.overall_truth_score,
        'summary': display_summary(report),
        'claims_checked': counts['total'],
        # THE display counts. Templates read these and do no arithmetic of
        # their own: `total - verified` here once filed contradicted claims
        # under "No external data" and hid them.
        'counts': counts,
        'coverage_line': coverage_line(counts),
        'coverage_sentence': coverage_sentence(counts),
        'document_id': pitch_deck_doc.id,
    }


def coverage_counts(stats):
    """
    The one source of every displayed coverage count, from
    TruthDeltaReport.verifiability_stats():

        {'verified', 'contradicted', 'not_established', 'total', 'scoreable'}

    Every surface reads these exact values, and none reconstructs them.
    `not_established` is the `no_data` count and NEVER includes a contradicted
    claim; `scoreable` (verified + contradicted) is the R-003b denominator.
    Counts only -- there is deliberately no percentage here. A share of claims
    verified reads as a grade, and for a private company with little public
    evidence it is a punitive 0%. The only percentage-like number on a report
    is the Evidence Credibility score, and only when canonical_score() has one.
    """
    stats = stats or {}
    total = stats.get('total') or 0
    verified = stats.get('verified') or 0
    contradicted = stats.get('contradicted') or 0
    not_established = stats.get('no_data')
    if not_established is None:         # a partial dict, e.g. from a caller's test
        not_established = total - verified - contradicted
    return {'verified': verified, 'contradicted': contradicted, 'not_established': not_established,
            'total': total, 'scoreable': verified + contradicted}


def coverage_line(counts):
    """`1 verified · 1 contradicted · 1 not established (of 3)` -- counts, never a percentage."""
    return (f"{counts['verified']} verified · {counts['contradicted']} contradicted · "
            f"{counts['not_established']} not established (of {counts['total']})")


def coverage_sentence(stats):
    """
    What the verification established, in words, from the canonical counts.

    With nothing scoreable it says so plainly -- "Limited public evidence" --
    rather than opening on a zero. It used to read "0 of 3 checkable claims
    verified": a private company's claims with no public source were never
    checkable, and the zero read as a failed check. Replaced, in turn, fixed
    copy that said "Zelda found external support for several of the deck's
    checkable claims" whatever the counts were (Nike baseline L-008).
    """
    counts = coverage_counts(stats)
    total = counts['total']
    if not total:
        return "None of the deck's claims had a public source to check against."
    if not counts['scoreable']:
        which = 'the claim' if total == 1 else f'none of the {total} claims'
        verb = 'could not' if total == 1 else 'could'
        return (f"Limited public evidence: {which} {verb} be verified or contradicted "
                f"against a public source.")
    return coverage_line(counts) + '.'


# The count sentence narrative.summary() opens a stored summary with, in each
# wording it has had: the current coverage line, the current "limited public
# evidence" sentence, and the "N of M checkable claims" wording stored between
# 2b0e895 and 4a3d465. Older summaries counted categories (RA-104).
_SAVED_COUNT_SENTENCE = re.compile(
    r"\s*(?:"
    r"\d+ verified · \d+ contradicted · \d+ not established \(of \d+\)\."
    r"|Limited public evidence: (?:the claim could not|none of the \d+ claims could) be verified "
    r"or contradicted against a public source\."
    r"|\d+ of \d+ checkable claims? verified against a public source"
    r"(?:; \d+ contradicted)?(?:; \d+ could not be confirmed)?\."
    r")"
)


def display_summary(report):
    """
    The report's stored summary as it should be shown: when it opens with one of
    the deterministic count sentences above, that sentence is rewritten from
    claim_stats() so it agrees with the claim rows beside it. Only a recognized
    sentence at the very start is touched -- the narrative after it, and any
    number inside it, is left as stored -- and report.summary itself is never
    changed.
    """
    summary = report.summary or ''
    counts = coverage_counts(report.claim_stats())
    match = _SAVED_COUNT_SENTENCE.match(summary)
    if not match or not counts['total']:
        return summary
    return summary[:match.start()] + coverage_sentence(counts) + summary[match.end():]


# Why a category could not be established, for "What Zelda noticed".
NO_DATA_PHRASES = {
    'currency_unknown': 'the monetary currencies for {cats} are not explicitly known on both sides',
    'currency_mismatch': 'the claim and external figure for {cats} use different currencies and were not compared',
    'period_unknown': 'an external figure was found for {cats}, but its period could not be confirmed as comparable',
    'period_mismatch': 'the claim and external figure for {cats} describe different periods and were not compared',
    'period_unresolved': 'an external figure was found for {cats}, but the exact period could not be confirmed on both sides',
    'corroboration_only': 'only lower-authority (LinkedIn-derived) data was found for {cats}',
    'source_unavailable': 'the public source could not be reached to check {cats}',
}


def _humanize_list(items):
    items = [str(i).replace('_', ' ') for i in items]
    if not items:
        return ''
    if len(items) == 1:
        return items[0]
    return ', '.join(items[:-1]) + ' and ' + items[-1]


def _first_points(text, limit):
    """
    Split a free-text memo section (sentences or bullets) into short
    topic phrases — deterministic: split on sentence enders and newlines,
    strip list markers, drop fragments, trim long ones. No summarising.
    """
    import re
    if not (text or '').strip():
        return []
    parts = re.split(r'(?<=[.?!])\s+|\n+', text.strip())
    out = []
    for p in parts:
        p = re.sub(r'^\s*(?:\d+[.)]|[-•*])\s*', '', p.strip()).rstrip('.').strip()
        if len(p) < 15:
            continue
        out.append(p if len(p) <= 90 else p[:87].rstrip() + '…')
        if len(out) >= limit:
            break
    return out


def zelda_report_observations(memo, pitch_deck_doc):
    """
    Deterministic, presentation-layer synthesis for the Zelda Intelligence
    Report's "What Zelda noticed" and "Worth investigating" sections.

    Built ONLY from the existing IntelligenceMemo and TruthDeltaReport —
    no LLM call, no new score, no new field, no inference beyond what the
    stored data plainly states. Returns
    {'noticed': [str, ...], 'worth_investigating': [{'topic', 'target'}]}
    where target is 'truth_delta' | 'ic_memo' | None (the view resolves it
    to a URL, honouring IC-memo permissions). Either list is [] when the
    data can't support a real observation — the caller then omits that
    section rather than showing an empty one.
    """
    from .intelligence_pipeline import ZeldaIntelligencePipelineV2

    noticed = []
    worth = []

    report = pitch_deck_doc.truthdeltareport_set.first() if pitch_deck_doc else None

    # 1. Verification coverage — straight from the Truth Delta report.
    if report:
        counts = coverage_counts(report.claim_stats())   # claims, as the sentences say
        states = report.category_states()          # {category: 'verified'|'contradicted'|'no_data'}
        if counts['total']:
            verified_cats = sorted(c for c, s in states.items() if s == 'verified')
            contradicted_cats = sorted(c for c, s in states.items() if s == 'contradicted')
            no_data_cats = sorted(c for c, s in states.items() if s == 'no_data')
            reasons = report.grounding_reasons()
            if contradicted_cats:
                # First, and never folded into "not established": a real
                # contradiction must stay visible. This section used to name
                # only verified and no_data categories, so one vanished here.
                sentence = (f"{_humanize_list(contradicted_cats)}: the public figure differs "
                            f"for a comparable period.")
                noticed.append(sentence[0].upper() + sentence[1:])
                for c in contradicted_cats:
                    worth.append({
                        'topic': f"{str(c).replace('_', ' ').capitalize()} — contradicted by a public source",
                        'target': 'truth_delta',
                    })
            if counts['verified']:
                noticed.append(
                    f"External data backs {counts['verified']} of {counts['total']} "
                    f"claim{'s' if counts['total'] != 1 else ''}"
                    + (f" ({_humanize_list(verified_cats)})." if verified_cats else ".")
                )
            if no_data_cats:
                # Grouped by WHY, so "an SEC figure exists but the period is
                # unconfirmed" is never reported as "no public source was found".
                by_phrase = {}
                for c in no_data_cats:
                    phrase = NO_DATA_PHRASES.get(reasons.get(c), 'no public source was found to check {cats}')
                    by_phrase.setdefault(phrase, []).append(c)
                for phrase, cats in by_phrase.items():
                    sentence = phrase.format(cats=_humanize_list(cats))
                    noticed.append(sentence[0].upper() + sentence[1:] + '.')
                for c in no_data_cats[:2]:
                    worth.append({
                        'topic': f"{str(c).replace('_', ' ').capitalize()} — not established",
                        'target': 'truth_delta',
                    })
        elif not states:
            noticed.append("None of the deck's claims had a public source to check against.")

    # 2. Analysis depth — from the memo's own extracted insights.
    if memo is not None:
        # Highest confidence per category: a numeric category may carry more
        # than one insight now, and a dict comprehension would keep whichever
        # one happened to come last rather than the strongest.
        by_cat = {}
        for i in memo.insights_used.all():
            by_cat[i.category] = max(by_cat.get(i.category, 0), i.confidence_score)
        canonical = list(ZeldaIntelligencePipelineV2.ANALYSIS_CATEGORIES)
        strong = [c for c in canonical if by_cat.get(c, 0) >= 85]
        light = [c for c in canonical if by_cat.get(c, 0) < 60]
        if strong and light:
            noticed.append(
                f"The materials are specific on {_humanize_list(strong)}; "
                f"{_humanize_list(light)} {'is' if len(light) == 1 else 'are'} only lightly covered."
            )

    # 3. Worth investigating — the memo's own concern lines, verbatim, as
    #    clickable topics; the full treatment lives in the IC Memo.
    if memo is not None:
        for point in _first_points(memo_text(memo.open_concerns), 2):
            worth.append({'topic': point, 'target': 'ic_memo'})
        if not any(w['target'] == 'ic_memo' for w in worth) and (memo.questions_for_management or '').strip():
            worth.append({'topic': "Open questions the deck doesn't answer", 'target': 'ic_memo'})

    # dedupe by topic, preserve order
    seen = set()
    deduped = []
    for w in worth:
        key = w['topic'].lower()
        if key not in seen:
            seen.add(key)
            deduped.append(w)

    return {'noticed': noticed[:3], 'worth_investigating': deduped[:4]}


# What the memo says in place of a valuation the founder has not unlocked.
# States the fact, names no price, and never hints at the number.
VALUATION_LOCKED_NOTE = (
    'The valuation range and methodology are in the full valuation report, '
    'which has not been unlocked.'
)


def build_ic_memo_context(founder_application, tier='full', viewer=None, principal=None):
    """
    Assembles everything an IC memo needs for one founder. Every piece is
    optional and independently None-able — a founder with no valuation
    request, no Truth Delta run yet, or no deck views at all still gets a
    memo, just with those sections omitted rather than faked.

    tier='lite' restricts memo_sections to LITE_MEMO_SECTION_KEYS and omits
    truth_delta/valuation/deck_engagement/financials entirely (None) rather
    than partially redacting them — those are each already Premium-gated
    reports in their own right, so showing a partial version of them here
    would be a second, inconsistent paywall for the same content.
    """
    from matchmaking.growth_metrics import get_deck_engagement_stats

    founder_user = founder_application.user

    pitch_deck_doc, _ = latest_analyzed_pitch_deck_and_memo(founder_user)
    valuation_doc = (
        DocumentSource.objects.filter(
            **company_document_filter(founder_user), document_type='business_valuation', status='analyzed'
        )
        .order_by('-created_at')
        .first()
    )

    memo_sections = None
    memo_meta = None
    truth_delta = None
    work_done = []
    if pitch_deck_doc and hasattr(pitch_deck_doc, 'memo'):
        memo = pitch_deck_doc.memo
        section_keys = MEMO_SECTIONS if tier == 'full' else [
            (key, label) for key, label in MEMO_SECTIONS if key in LITE_MEMO_SECTION_KEYS
        ]
        # Saved rows may hold a list as JSON text or a Python repr (RA-002,
        # RA-107); they are read as lists here, never rewritten.
        memo_sections = []
        for key, label in section_keys:
            value = getattr(memo, key, '')
            bullets = memo_list_items(value)
            text = memo_text(value)
            if bullets or (bullets is None and text.strip()):
                memo_sections.append({'label': label, 'text': text, 'bullets': bullets})
        memo_meta = {
            'evidence_level': memo.get_evidence_level_display(),
            # Despite the model field's name, IntelligenceMemo.completeness_score is
            # Claude's own self-reported confidence in its analysis (see
            # intelligence_pipeline.py's `analysis_result.get('confidence', 0)`) — NOT
            # how much of the memo got filled in. Labeling it "completeness" produced
            # exactly the investor confusion flagged in review ("0.0% complete" next to
            # a fully-written memo). Renamed here; section_coverage below is the actual
            # structural completeness metric.
            'analysis_confidence': round(memo.completeness_score * 100, 1),  # 0-1 -> 0-100 for display
            'section_coverage': round(len(memo_sections) / len(MEMO_SECTIONS) * 100, 1) if MEMO_SECTIONS else 0,
            'readiness_score': memo.readiness_score,  # parsed 0-100 from information_readiness text, or None
            'citations_count': memo.citations_count,
            'generated_at': memo.created_at,
        }

        # Work Done — concrete document-analysis counts, positive integers
        # only (work_done_summary drops None/0). Distinct from the memo_meta
        # cards, which report coverage and confidence, not effort.
        work_done = work_done_summary(
            pages=pitch_deck_doc.total_pages,
            sections=pitch_deck_doc.chunks.count(),
            categories=memo.insights_used.values('category').distinct().count(),
        )

        if tier == 'full':
            # Same embeddable Truth Delta view the Zelda Intelligence Report
            # uses — a read of the existing report, not a recomputation.
            truth_delta = truth_delta_signal(pitch_deck_doc)

    valuation = None
    deck_engagement = None
    financials = None
    if tier == 'full':
        if valuation_doc and hasattr(valuation_doc, 'valuation_report'):
            vr = valuation_doc.valuation_report
            # The memo follows the valuation's OWN paywall. A 'preview'-tier
            # valuation hides its range and methodology on the valuation page
            # (valuation_preview.build_valuation_response) until the founder
            # unlocks it, for every viewer including staff. The memo used to
            # copy both straight from the report, so a founder's unpaid range
            # was readable here -- and an IC memo is built to be shared with
            # investors (three-deck audit, A-1). Locked fields are never put in
            # the context, so they cannot leak through the page or the export.
            unlocked = valuation_doc.valuation_tier == 'full'
            valuation = {
                'unlocked': unlocked,
                # "Disclosure Coverage" (was labelled "Analysis confidence"):
                # BusinessValuationReport.confidence_score is stored 0-1
                # (compute_overall_confidence — the average across 8 business
                # dimensions of how explicitly the documents cover each).
                # Present it 0-100 to sit next to the memo's other figures.
                # It measures the founder's documents, not confidence in the
                # valuation. See PR #14. Shown in the free preview too.
                'disclosure_coverage': round((vr.confidence_score or 0) * 100),
            }
            if not unlocked:
                valuation['locked_note'] = VALUATION_LOCKED_NOTE
            else:
                valuation.update({
                    'valuation_low': vr.valuation_low,
                    'valuation_high': vr.valuation_high,
                    'valuation_summary': vr.valuation_summary,
                })

        deck_engagement = get_deck_engagement_stats(founder_application)

        # Application.zelda_score is deliberately NOT surfaced here: it's an
        # internal stability/efficiency/runway composite used for
        # matchmaking, and as a "/99" figure next to the memo's
        # Evidence level, Information Readiness and Truth Delta coverage it
        # read as a fourth, competing verdict. The field stays on the model
        # and in the matching pipeline untouched — this is presentation only.
        # Per-field disclosure the founder controls (matchmaking/models.py).
        # can_view_ic_memo already limits this memo to the owner, staff, or an
        # investor with an ACCEPTED connection, so a CONNECTED field belongs
        # here -- the audience is exactly who the founder authorised. What must
        # not survive is a PRIVATE one.
        #
        # A withheld figure becomes None rather than being removed: the
        # formatters read these keys directly and already print "not disclosed"
        # for a falsy value, which is the right thing to say.
        from matchmaking.models import can_view_profile_field, profile_field_level, FIELD_PRIVATE

        def _disclosed(field, value):
            if viewer is not None:
                return value if can_view_profile_field(viewer, founder_application, field) else None
            # No viewer supplied: strip only what nobody in this audience may
            # see, rather than assuming the most permissive reader.
            return None if profile_field_level(founder_application, field) == FIELD_PRIVATE else value

        from matchmaking.currencies import profile_currency
        financials = {
            'reporting_currency': profile_currency(founder_application),
            'raising_amount': _disclosed('raising_amount', founder_application.raising_amount),
            'current_revenue': _disclosed('current_revenue', founder_application.current_revenue),
            'monthly_burn_rate': _disclosed('monthly_burn_rate', founder_application.monthly_burn_rate),
            'team_size': _disclosed('team_size', founder_application.team_size),
            'years_in_business': _disclosed('years_in_business', founder_application.years_in_business),
            'runway_months': founder_application.runway_months,
        }

    from .disclaimers import DUE_DILIGENCE_DISCLAIMER

    report_chart = None
    report_timeline = []
    if memo_meta:
        report_chart = ic_memo_chart(memo, {key for key, _ in section_keys})
        report_timeline = timeline(*document_milestones(pitch_deck_doc, principal),
                                   ('Memo generated', memo_meta['generated_at']))

    return {
        'application': founder_application,
        'company_name': founder_application.company_name,
        'report_chart': report_chart,
        'report_timeline': report_timeline,
        'pitch_deck_doc': pitch_deck_doc,
        'memo_sections': memo_sections,
        'memo_meta': memo_meta,
        'work_done': work_done,
        'truth_delta': truth_delta,
        'valuation': valuation,
        'deck_engagement': deck_engagement,
        'financials': financials,
        'disclaimer': DUE_DILIGENCE_DISCLAIMER,
        'ic_memo_tier': tier,
    }


def render_ic_memo_markdown(context):
    """Formats the same context dict the HTML view renders, as plain Markdown — one formatter, so the two can't drift apart."""
    lines = [f"# AI Investment Committee Memo — {context['company_name']}", '']

    if context['memo_meta']:
        meta = context['memo_meta']
        lines.append(f"**Evidence level:** {meta['evidence_level']} — how much of what the company states is supported by evidence Zelda could find, not a view on whether to invest  ")
        lines.append(f"**Section Coverage:** {meta['section_coverage']}% of memo sections generated  ")
        lines.append(f"**Analysis Confidence:** {meta['analysis_confidence']}% (how sure Zelda is of its own reading of this deck — not a verification score, not a completeness score)  ")
        if meta['readiness_score'] is not None:
            lines.append(f"**Information Readiness:** {meta['readiness_score']}/100 — how complete the information is for review, not an assessment of whether to invest  ")
        lines.append(f"**Citations:** {meta['citations_count']}  ")
        lines.append(f"**Generated:** {meta['generated_at']:%Y-%m-%d}")
        lines.append('')

    chart = context.get('report_chart')
    if chart:
        lines += [f"## {chart['title']}", '| Outcome | Count |', '| --- | ---: |']
        lines += [f"| {label} | {value} |" for label, value in chart['rows']]
        lines.append('')
    if context.get('report_timeline'):
        lines.append('## Event timeline')
        for event in context['report_timeline']:
            displayed = event['date'].isoformat()
            if event['precision'] in ('year', 'month'):
                displayed = displayed[:4 if event['precision'] == 'year' else 7]
            source = f" ({event['source']})" if event['source'] else ''
            lines.append(f"- **{displayed}** — {event['label']}{source}")
        lines.append('')

    if context['memo_sections']:
        for section in context['memo_sections']:
            lines.append(f"## {section['label']}")
            lines.append(section['text'])
            lines.append('')
    else:
        lines.append('_No intelligence memo has been generated for this founder yet._')
        lines.append('')

    if context['truth_delta']:
        td = context['truth_delta']
        lines.append('## Truth Delta')
        lines.append(
            "_Automated cross-check against SEC EDGAR, Crunchbase, and recent news coverage where "
            "available — a real signal, not a substitute for full diligence, since public data is "
            "sparse or nonexistent for most early-stage private companies._"
        )
        # "Evidence Credibility" — same number and name as the full Truth Delta
        # report's headline; a verification read, not analysis confidence.
        if td['overall_truth_score'] is not None:
            lines.append(f"**Evidence Credibility:** {td['overall_truth_score']}/100 — reflects only the claims Zelda could verify or contradict, not an overall company assessment")
        else:
            lines.append("**Evidence Credibility:** not scored — no claim could be verified or contradicted against a public source")
        if td['summary']:
            lines.append(td['summary'])
        if td['claims_checked']:
            lines.append(f"**Claims checked:** {td['claims_checked']}  ")
        if td['counts']['total']:
            lines.append(f"**Evidence coverage:** {td['coverage_line']}")
        else:
            lines.append("**Evidence coverage:** no verifiable claims were extracted from the deck, so there was nothing to cross-check against public sources")
        lines.append('')

    if context['valuation']:
        v = context['valuation']
        lines.append('## Valuation')
        if not v['unlocked']:
            lines.append(VALUATION_LOCKED_NOTE)
        elif v['valuation_low'] is not None and v['valuation_high'] is not None:
            lines.append(f"**Range:** ${v['valuation_low']:,.0f} – ${v['valuation_high']:,.0f}")
        # "Disclosure Coverage" — how fully the founder's documents cover the
        # 8 business dimensions the valuation uses; a read on the documents,
        # not confidence in the valuation. Matches the full Valuation report.
        lines.append(f"**Disclosure Coverage:** {v['disclosure_coverage']}/100 — how fully the submitted documents cover the dimensions this valuation uses, not confidence in the valuation itself")
        if v.get('valuation_summary'):
            lines.append(v['valuation_summary'])
        lines.append('')

    fin = context['financials']
    currency = fin['reporting_currency'] or '(currency unknown)'
    lines.append('## Financial Snapshot')
    lines.append(f"- Raising: {fin['raising_amount']:,.0f} {currency}" if fin['raising_amount'] else "- Raising: not disclosed")
    lines.append(f"- Current revenue: {fin['current_revenue']:,.0f} {currency}" if fin['current_revenue'] is not None else "- Current revenue: not disclosed")
    lines.append(f"- Monthly burn: {fin['monthly_burn_rate']:,.0f} {currency}" if fin['monthly_burn_rate'] is not None else "- Monthly burn: not disclosed")
    lines.append(f"- Runway: {fin['runway_months']} months" if fin['runway_months'] else "- Runway: not calculated")
    lines.append(f"- Team size: {fin['team_size']}" if fin['team_size'] else "- Team size: not disclosed")
    lines.append('')

    if context['deck_engagement']:
        de = context['deck_engagement']
        lines.append('## Pitch Deck Engagement')
        lines.append(f"- Total viewing sessions: {de['total_sessions']}")
        lines.append(f"- Unique viewers: {de['unique_viewers']}")
        lines.append(f"- Average session time: {de['avg_session_time']}s")
        if de['slides']:
            lines.append('')
            lines.append('| Slide | Avg. Time (s) | Views |')
            lines.append('|---|---|---|')
            for slide in de['slides']:
                lines.append(f"| {slide['slide_number']} | {slide['avg_duration']} | {slide['views']} |")
        lines.append('')

    if context.get('disclaimer'):
        lines.append('---')
        lines.append(f"_{context['disclaimer']}_")
        lines.append('')

    return '\n'.join(lines)
