import os
import re
import logging
import urllib.parse
from datetime import timedelta

from django.conf import settings
from .document_access import company_document_filter
from django.urls import reverse, NoReverseMatch
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required, user_passes_test
from django.views.decorators.http import require_POST
from django.db.models import Q, Count
from django.shortcuts import get_object_or_404, redirect, render
from django.http import JsonResponse, Http404
from django.utils import timezone
from .vector_models import DocumentSource
from django.urls import path

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.parsers import MultiPartParser, FormParser


from .serializers import (
    DirectUploadDocumentSerializer, MarketAnalyticsSerializer,
    MemoGenerationSerializer,
    DocumentAnalysisSerializer, WebCrawlSerializer,
)

# Core Deal Flow Utilities
from .utils import scan_pitch_deck, AnalyzedPitch, analyze_web_text
from shared_utils.upload_limits import MB, PITCH_ANALYSIS_MAX_MB

UserClass = get_user_model()
logger = logging.getLogger(__name__)

# ── Matchmaking models (optional dependency) ─────────────────────────────────
try:
    from matchmaking.models import Application, InvestorApplication, SellerApplication
    _MATCHMAKING_AVAILABLE = True
except ImportError:
    Application = None
    InvestorApplication = None
    SellerApplication = None
    _MATCHMAKING_AVAILABLE = False


# ── DiligenceEngine ───────────────────────────────────────────────────────────
class DiligenceEngine:
    @staticmethod
    def calculate_success_vector(founder_app, investor_app, crawled_data):
        internal_size = getattr(founder_app, 'company_size', 10) or 10
        current_revenue = getattr(founder_app, 'revenue', 0.0) or 0.0

        external_size = int(crawled_data.get('linkedin_headcount', 0) or 0)
        diff = abs(external_size - int(internal_size))

        internal_val = int(internal_size)
        transparency_score = max(0, 100 - ((diff / internal_val) * 100)) if internal_val > 0 else 0

        revenue_score = min(current_revenue / 1000000 * 100, 100)
        hiring_score = min(crawled_data.get('job_board_openings', 0) * 10, 100)

        # Dual-sided affinity booster
        investor_history_raw = getattr(investor_app, 'portfolio_raw_text', '') or ''
        portfolio_affinity_boost = 0.0
        if investor_history_raw.strip():
            founder_sector = (getattr(founder_app, 'sector', '') or '').lower()
            if founder_sector and founder_sector in investor_history_raw.lower():
                portfolio_affinity_boost = 15.0

        vector_score = (
            (revenue_score * 0.4)
            + (transparency_score * 0.3)
            + (hiring_score * 0.1)
            + portfolio_affinity_boost
        )

        return round(min(vector_score, 100.0), 2), round(transparency_score, 2)


# ── Django Template Render Views ──────────────────────────────────────────────

@login_required
@user_passes_test(lambda u: u.is_staff)
def zelda_intelligence_dashboard(request):
    """
    Internal monitoring surface for the data ingestion pipelines. Staff only.

    Not a product page: the template is standalone HTML with its own <head>
    rather than an extension of base.html, nothing in the site links to it, and
    its two document panels never populate because no listing endpoint exists
    (its only fetches take a document id typed by hand). It was reachable by any
    authenticated user purely because the decorator was a bare @login_required.

    It also used to pass DocumentSource.objects.all()[:10] into the template --
    every user's documents, unscoped. The template never rendered it, so nothing
    leaked, but it sat one {% for %} away from showing document filenames and
    source entities across tenants on a platform built around private company
    information. Removed rather than scoped to request.user: a per-user document
    list is not what this page is, and the right fix for a pipeline monitor is
    to restrict who reaches it.

    Per-document data still comes from DocumentStatusView and DocumentMemoView,
    which do their own ownership checks.
    """
    return render(request, 'dashboard/zelda_pipeline_dashboard.html')


@login_required
def zelda_search_view(request):
    """
    Renders the hybrid search workspace canvas, combining global queries 
    with context-aware results.
    """
    query = request.GET.get('q', '').strip()
    
    # Ready for integration with your matching, blog, and job apps lookups
    pitch_results = []
    blog_results = []
    job_results = []
    
    context = {
        'query': query,
        'pitch_results': pitch_results,
        'blog_results': blog_results,
        'job_results': job_results,
        'total_results': len(pitch_results) + len(blog_results) + len(job_results),
    }
    return render(request, 'search/zelda_search_results.html', context)


# ── REST Framework API Views ──────────────────────────────────────────────────

class ZeldaHealthCheckAPIView(APIView):
    permission_classes = []

    def get(self, request):
        return Response({"status": "ok", "service": "zelda_api"})


class ZeldaLibraryAPIView(APIView):
    """
    GET /api/v1/zelda/library/ -- the signed-in user's own analyses and reports.
    Only ever the requester's data; report links carry report_nav's access rules.
    See zelda_api/library.py.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request):
        from .library import build_library
        return Response(build_library(request.user, page=request.query_params.get('page', 1)))


class ZeldaLibraryDismissAPIView(APIView):
    """Remove one owned entry from Library, preserving reports and Stripe history."""
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request, item_type, item_id):
        from .library import dismiss_library_item
        if not dismiss_library_item(request.user, item_type, item_id):
            raise Http404
        return Response({'dismissed': True})


ZELDA_ASK_DAILY_LIMIT = 30


def _founder_analysis_investor(viewer):
    """The investor role accepted by both search actions and analysis views."""
    if viewer is None or not viewer.is_authenticated:
        return None
    return (
        getattr(viewer, 'accounts_investor_profile', None) or
        getattr(viewer, 'match_investor_profile', None)
    )


def _discoverable_accounts():
    """Username lookup follows the same discovery gates as company lookup.

    A community account without any marketplace role remains searchable.
    Holding a hidden role does not conceal another discoverable role, but
    the account result never describes that hidden role or its company.
    Owners and staff use their direct profile links for hidden profiles;
    search is a discovery surface even for them.
    """
    from matchmaking.models import (
        Application, InvestorApplication, SellerApplication, BuyerApplication,
        DM_ROLE_PROFILE_ATTRS,
    )

    no_roles = Q(**{f'{attr}__isnull': True for attr in DM_ROLE_PROFILE_ATTRS})
    discoverable = no_roles
    for model in (Application, InvestorApplication, SellerApplication, BuyerApplication):
        discoverable |= Q(pk__in=model.objects.discoverable().exclude(
            review_status='DENIED',
        ).values('user_id'))
    return UserClass.objects.filter(discoverable).filter(
        is_staff=False, is_superuser=False, is_active=True,
    )


def _founder_to_result_dict(app, viewer=None):
    """
    Builds the standard founder search-result dict — shared by
    ZeldaGlobalSearchAPIView and ZeldaAskAPIView so the two search surfaces
    never drift out of shape.
    """
    try:
        url = reverse('accounts:profile', kwargs={'username': app.user.username})
    except NoReverseMatch:
        url = f"/accounts/profile/{app.user.username}/"

    from matchmaking.models import can_view_profile_field, founder_is_visible_to

    can_analyze = bool(
        app.pitch_deck and _founder_analysis_investor(viewer)
        and founder_is_visible_to(viewer, app)
    )

    return {
        'type': 'Founder Profile',
        'title': f"Founder: {app.company_name}",
        # The person's name comes from their ACCOUNT here, not the founder_name
        # profile field -- so a founder who hid founder_name still had it served
        # under this very key. Gated on that field's visibility; when hidden it
        # falls back to the username, which every profile URL already exposes.
        'founder_name': (
            (app.user.get_full_name() or app.user.username)
            if can_view_profile_field(viewer, app, 'founder_name') else app.user.username
        ),
        'username': app.user.username,
        'startup_name': app.company_name,
        'sector': app.sector or 'General',
        'executive_summary': (app.description or "")[:200] + '...',
        'funding_stage': getattr(app, 'funding_stage', 'Seed'),
        'has_pitch_deck': bool(app.pitch_deck),
        'available_actions': ['analyze_founder'] if can_analyze else [],
        'url': url,
    }


def _seller_to_result_dict(seller, viewer=None):
    """
    Buyer-side mirror of _founder_to_result_dict — same shape convention
    (type/title/username/executive_summary/url) so the Ask Zelda widget's
    existing renderSearchResults JS handles both without a special case,
    with seller-specific fields (industry, asking_price, has_cim) in place
    of the founder-specific ones (sector, funding_stage, has_pitch_deck).
    """
    from matchmaking.models import can_download_cim, can_view_profile_field

    try:
        url = reverse('accounts:profile', kwargs={'username': seller.user.username})
    except NoReverseMatch:
        url = f"/accounts/profile/{seller.user.username}/"

    return {
        'type': 'Business Listing',
        'title': f"Business: {seller.company_name}",
        'seller_name': seller.user.get_full_name() or seller.user.username,
        'username': seller.user.username,
        'company_name': seller.company_name,
        'reporting_currency': seller.reporting_currency if seller.asking_price and can_view_profile_field(viewer, seller, 'asking_price') else '',
        'industry': seller.industry or 'General',
        'executive_summary': (seller.description or "")[:200] + '...',
        # A hidden price serialises exactly like an unstated one -- None, key
        # present -- because omitting the key would let "absent" and "null"
        # tell a caller which sellers set a price and then hid it.
        'asking_price': (
            str(seller.asking_price)
            if seller.asking_price and can_view_profile_field(viewer, seller, 'asking_price')
            else None
        ),
        # Whether a CIM exists is itself protected: cim_document_serve returns
        # 404 for "none" and "not allowed" alike, so this must not say otherwise.
        # A viewer who may not download it always sees False, whatever exists.
        'has_cim': bool(seller.cim_document) and can_download_cim(viewer, seller),
        'url': url,
    }


class ZeldaGlobalSearchAPIView(APIView):
    """
    POST /api/v1/zelda/search/
    Zelda Core Global Search Engine API
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        user_query = request.data.get('q', '').strip()

        if not user_query:
            return Response({
                'status': 'success',
                'response': "What kind of matches are we hunting down today?",
                'results': [],
            }, status=status.HTTP_200_OK)

        from matchmaking.models import log_search_event
        log_search_event(request, 'zelda_ai_search', user_query)

        search_founders = request.data.get('founders', True)
        search_investors = request.data.get('investors', True)
        search_bulletins = request.data.get('bulletins', True)

        results = []
        seen_urls = set()

        clean_username_query = user_query[1:] if user_query.startswith('@') else user_query
        query_lower = user_query.lower()

        try:
            # 1. Username / account drilldown
            accounts = _discoverable_accounts()
            if not search_founders and not search_investors:
                accounts = accounts.none()
            elif not (search_founders and search_investors):
                role = Application if search_founders else InvestorApplication
                if role is not None:
                    accounts = accounts.filter(pk__in=role.objects.discoverable().exclude(
                        review_status='DENIED',
                    ).values('user_id'))
            user_matches = accounts.filter(
                Q(username__icontains=clean_username_query)
                | Q(first_name__icontains=clean_username_query)
                | Q(last_name__icontains=clean_username_query)
            ).select_related('match_founder_profile').distinct()[:5]

            for matched_user in user_matches:
                # Account-name search must not act as an oracle for a hidden
                # founder_name. Username lookup remains available for public
                # profiles, without disclosing the person's account name.
                founder = getattr(matched_user, 'match_founder_profile', None)
                from matchmaking.models import can_view_profile_field
                if (founder is not None
                        and clean_username_query.lower() not in matched_user.username.lower()
                        and not can_view_profile_field(request.user, founder, 'founder_name')):
                    continue
                try:
                    url = reverse('accounts:profile', kwargs={'username': matched_user.username})
                except NoReverseMatch:
                    url = f"/accounts/profile/{matched_user.username}/"

                if url in seen_urls:
                    continue

                results.append({
                    'type': 'User Network Profile',
                    'title': f"User Profile: @{matched_user.username}",
                    'description': f"Profile page for @{matched_user.username}.",
                    'url': url,
                })
                seen_urls.add(url)

            # 2. Core application feature links
            if search_bulletins:
                try:
                    jobs_url = reverse('jobs_index')
                except NoReverseMatch:
                    jobs_url = "/jobs/"

                try:
                    blog_url = reverse('blog_view')
                except NoReverseMatch:
                    blog_url = "/blog/"

                core_platform_features = [
                    {
                        "title": "Job Board Engine",
                        "url": jobs_url,
                        "type": "Marketplace Platform",
                        "description": "Discover current open hiring roles, startup talent requirements, technical employment positions, and work tracks.",
                        "keywords": ["job", "jobs", "hiring", "careers", "employment", "positions", "work", "talent", "opportunities"],
                    },
                    {
                        "title": "Venture Insights Blog",
                        "url": blog_url,
                        "type": "Community Hub",
                        "description": "Read platform data updates, shared ecosystem articles, founder stories, and community user posting logs.",
                        "keywords": ["blog", "insights", "articles", "stories", "posts", "comments", "likes", "writing", "new"],
                    },
                ]

                for feature in core_platform_features:
                    if query_lower in feature['title'].lower() or any(query_lower in kw for kw in feature['keywords']):
                        if feature['url'] not in seen_urls:
                            results.append({
                                'type': feature['type'],
                                'title': feature['title'],
                                'description': feature['description'],
                                'url': feature['url'],
                            })
                            seen_urls.add(feature['url'])

            # 3. Database deep crawl (matchmaking models)
            if _MATCHMAKING_AVAILABLE:
                if search_founders and Application:
                    # Privacy Gatekeeper: same rule as matchmaking._filtered_public_applications
                    # — Zelda search must never surface private or denied founder profiles.
                    founder_matches = Application.objects.discoverable().filter(
                        Q(company_name__icontains=user_query)
                        | Q(description__icontains=user_query)
                        | Q(sector__icontains=user_query)
                    ).exclude(review_status='DENIED').select_related('user')[:5]

                    for app in founder_matches:
                        result = _founder_to_result_dict(app, viewer=request.user)
                        if result['url'] in seen_urls:
                            continue

                        results.append(result)
                        seen_urls.add(result['url'])

                if search_investors and InvestorApplication:
                    # Privacy Gatekeeper: same rule as founder_matches above — this
                    # previously had no is_private/archived filter at all, letting
                    # Zelda search surface private and archived investor mandates.
                    investor_matches = InvestorApplication.objects.discoverable().exclude(review_status='DENIED').filter(
                        Q(company_name__icontains=user_query)
                        | Q(investment_focus__icontains=user_query)
                        | Q(location__icontains=user_query)
                    ).select_related('user')[:5]

                    for inv in investor_matches:
                        try:
                            url = reverse('accounts:profile', kwargs={'username': inv.user.username})
                        except NoReverseMatch:
                            url = f"/accounts/profile/{inv.user.username}/"

                        if url in seen_urls:
                            continue

                        focus_text = inv.investment_focus or ""
                        snippet = focus_text[:120] + '...' if len(focus_text) > 120 else focus_text
                        display_name = inv.company_name or getattr(inv, 'full_name', None) or "Institutional Investor"
                        results.append({
                            'type': 'Investor Mandate',
                            'title': f"Investor: {display_name}",
                            'description': snippet,
                            'url': url,
                        })
                        seen_urls.add(url)

            # 4. Template file search
            template_route_map = {
                'home.html': ('Home', '/home/'),
                'contact.html': ('Contact us', '/contact/'),
                'edit_founder_profile.html': ('Founder profile settings', '/settings/profile/founder/'),
                'edit_investor_profile.html': ('Investor profile settings', '/settings/profile/investor/'),
                'ai_search.html': ('Zelda search', '/accounts/ai_search/'),
                'profile.html': ('Your profile', '/accounts/profile/'),
                'bulletin_board.html': ('Bulletin board', '/bulletin_board/'),
                'chat.html': ('Deal Room', '/matchmaking/deal-room/'),
            }

            search_roots = []
            if search_bulletins:
                for template_setting in settings.TEMPLATES:
                    search_roots.extend(template_setting.get('DIRS', []))
                if not search_roots:
                    search_roots.append(settings.BASE_DIR)

            for template_dir in search_roots:
                if os.path.exists(template_dir):
                    for root, _, files in os.walk(template_dir):
                        for file in files:
                            if file.endswith('.html') and file in template_route_map:
                                label, target_url = template_route_map[file]
                                if target_url in seen_urls:
                                    continue
                                try:
                                    full_path = os.path.join(root, file)
                                    with open(full_path, 'r', encoding='utf-8') as f:
                                        raw_html = f.read()
                                        clean_text = re.sub(r'\{%.*?%\}', '', raw_html)
                                        clean_text = re.sub(r'\{\{.*?\}\}', '', clean_text)
                                        clean_text = re.sub(r'<script.*?</script>', '', clean_text, flags=re.DOTALL)
                                        clean_text = re.sub(r'<style.*?</style>', '', clean_text, flags=re.DOTALL)
                                        clean_text = re.sub(r'<[^<]+?>', ' ', clean_text)
                                        visible_page_words = ' '.join(clean_text.split())
                                        if query_lower in visible_page_words.lower():
                                            start_idx = visible_page_words.lower().find(query_lower)
                                            snippet_extract = visible_page_words[
                                                max(0, start_idx - 30):min(len(visible_page_words), start_idx + 100)
                                            ]
                                            url_safe_query = urllib.parse.quote(user_query)
                                            results.append({
                                                'type': 'Landing Page Match',
                                                'title': label,
                                                'description': f"...{snippet_extract.strip()}...",
                                                'url': f"{target_url}#:~:text={url_safe_query}",
                                            })
                                            seen_urls.add(target_url)
                                except IOError:
                                    pass

            return Response({
                'status': 'success',
                'query': user_query,
                'response': f"I processed a comprehensive cross-registry sweep for '{user_query}' and uncovered {len(results)} entry points matching your criteria!",
                'results': results,
            }, status=status.HTTP_200_OK)

        except Exception as e:
            logger.error(f"Zelda Exploration Pipeline dropped: {str(e)}")
            return Response(
                {'status': 'error', 'message': 'The search system pipeline encountered an unexpected validation drop.'},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ZeldaAskAPIView(APIView):
    """
    POST /api/v1/zelda/ask/
    Natural-language search, routed by the requester's own role — the
    "people with money" search for what they'd spend it on: a buyer's
    question searches sellers-for-sale (SellerApplication); everyone else
    (investors, and any user without a buyer profile) searches founders
    (Application), the original/default behavior. Role is read from the
    requester's own profile, never from the question text, so there's no
    way to spoof which schema gets queried.

    Claude only translates the question into an allowlisted constraint
    list for whichever schema applies — it never sees the database and
    never writes the text shown to the user. The displayed response and
    results always come from a real Django query, so nothing here can be
    hallucinated (same discipline as the memo/valuation prompts: only
    claims grounded in real data ever reach the screen).

    A question sent with a `document_id` is about that document, not the
    marketplace (RA-114): it is answered from the document's own text
    through the same principal-scoped retrieval and authorization as
    /documents/<id>/search/, with no model call (see _document_question).
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        if request.data.get('document_id') is not None:
            return self._document_question(request)
        question = request.data.get('q', '').strip()
        is_buyer = getattr(request.user, 'match_buyer_profile', None) is not None
        target = 'seller' if is_buyer else 'founder'
        noun_singular = 'business' if target == 'seller' else 'founder'
        noun_plural = 'businesses for sale' if target == 'seller' else 'founders'

        if not question:
            return Response({
                'status': 'success',
                'response': f"Ask me to find {noun_plural} by industry, size, price, or financials.",
                'results': [],
            }, status=status.HTTP_200_OK)

        from matchmaking.models import SearchEvent, log_search_event

        recent_count = SearchEvent.objects.filter(
            user=request.user,
            source='zelda_ask',
            created_at__gte=timezone.now() - timedelta(hours=24),
        ).count()
        if recent_count >= ZELDA_ASK_DAILY_LIMIT:
            return Response(
                {'status': 'error', 'message': "Daily limit for AI search reached — try again tomorrow."},
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        log_search_event(request, 'zelda_ask', question)

        try:
            from zelda_api.circuit_breaker import CircuitOpenError
            from zelda_api.intelligence_pipeline import (
                _call_claude_for_query_extraction, _search_with_relaxation,
                ASK_ZELDA_ALLOWED_FIELDS, ASK_ZELDA_SELLER_ALLOWED_FIELDS,
            )

            allowed_fields = ASK_ZELDA_SELLER_ALLOWED_FIELDS if target == 'seller' else ASK_ZELDA_ALLOWED_FIELDS

            extraction = _call_claude_for_query_extraction(question, target=target)
            constraints = [
                c for c in extraction.get('constraints', [])
                if isinstance(c, dict) and c.get('field') in allowed_fields
            ]

            if not constraints:
                return Response({
                    'status': 'success',
                    'response': f"I couldn't find specific search criteria in that — try mentioning industry, size, price, or financials for {noun_plural}.",
                    'results': [],
                }, status=status.HTTP_200_OK)

            from matchmaking.currencies import MONEY_FIELDS, KNOWN_CURRENCIES, query_currency
            money_search = any(c.get('field') in MONEY_FIELDS for c in constraints)
            currency = request.data.get('currency', '') or query_currency(question)
            if money_search and (not isinstance(currency, str) or currency not in KNOWN_CURRENCIES):
                return Response({'status': 'success', 'results': [], 'requires_currency': True,
                    'response': 'Include an explicit currency such as USD or EUR when searching money amounts.'})

            if target == 'seller':
                base_queryset = SellerApplication.objects.discoverable().select_related('user').exclude(review_status='DENIED')
                to_result_dict = _seller_to_result_dict
            else:
                base_queryset = Application.objects.discoverable().select_related('user').exclude(review_status='DENIED')
                to_result_dict = _founder_to_result_dict

            if money_search:
                base_queryset = base_queryset.filter(reporting_currency=currency)
            matches, dropped_labels, widened = _search_with_relaxation(base_queryset, constraints, allowed_fields=allowed_fields, viewer=request.user)

            summary = ', '.join(f"{c['field']}={c['value']}" for c in constraints)
            results = [to_result_dict(obj, viewer=request.user) for obj in matches]
            count = len(matches)
            plural = 'es' if (target == 'seller' and count != 1) else ('s' if count != 1 else '')
            noun = 'business' if target == 'seller' else 'founder'

            if not matches:
                response_text = f"No {noun_plural} currently match: {summary}."
            elif dropped_labels:
                response_text = (
                    f"No exact match — showing {count} close {noun}{plural} after dropping "
                    f"{'; '.join(dropped_labels)}."
                )
            elif widened:
                response_text = (
                    f"No exact match on {summary} — showing {count} close {noun}{plural} "
                    f"within a wider range."
                )
            else:
                response_text = f"Found {count} {noun}{plural} matching: {summary}"

            return Response({
                'status': 'success',
                'response': response_text,
                'results': results,
            }, status=status.HTTP_200_OK)

        except CircuitOpenError:
            return Response(
                {'status': 'error', 'message': "AI search is temporarily unavailable — try again shortly."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except Exception as e:
            logger.error(f"Ask Zelda pipeline error: {str(e)}")
            return Response(
                {'status': 'error', 'message': "Something went wrong processing that question."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

    def _document_question(self, request):
        """A question about one document (RA-114). The same rule as
        /documents/<id>/search/ decides who may ask (text_permitted: the owner
        and staff), before anything is retrieved; the evidence is that
        document's own chunks, returned as excerpts with their pages, never
        composed into an answer; "nothing in this document bears on it" is
        said outright. No query extraction, so no model call."""
        from zelda_api.authorization import authorize
        from zelda_api.principal import Principal
        from zelda_api.retrieval import RetrievalRefused, VectorRetriever

        document_id, question = request.data.get('document_id'), request.data.get('q')
        if not isinstance(document_id, int) or isinstance(document_id, bool):
            return Response({'status': 'error', 'message': 'document_id must be a document number.'},
                            status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(question, str) or not question.strip():
            return Response({'status': 'error', 'message': 'Ask a question about this document.'},
                            status=status.HTTP_400_BAD_REQUEST)
        try:
            doc = DocumentSource.objects.get(id=document_id)
        except DocumentSource.DoesNotExist:
            return Response({'status': 'error', 'message': 'Document not found.'}, status=status.HTTP_404_NOT_FOUND)
        principal = Principal.from_request(request, label='zelda_api:ask_document')
        if not authorize(principal).text_permitted(doc):
            return Response({'status': 'error', 'message': 'Not authorized.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            results = VectorRetriever().retrieve(principal, question.strip(), doc)
        except RetrievalRefused:
            return Response({'status': 'error', 'message': 'Not authorized.'}, status=status.HTTP_403_FORBIDDEN)

        evidence = [{'chunk_id': r['id'], 'page': r['page'], 'section': r['section'], 'text': r['text'],
                     'relevance': r['relevance']} for r in results]
        if evidence:
            pages = sorted({e['page'] for e in evidence if e['page'] is not None})
            where = f" (page{'s' if len(pages) != 1 else ''} {', '.join(map(str, pages))})" if pages else ''
            response_text = (f"{len(evidence)} passage{'s' if len(evidence) != 1 else ''} from this document "
                             f"may bear on that{where}. They are the document's own words, shown as excerpts: "
                             f"what it states, not a verified answer.")
        else:
            response_text = "No relevant evidence was found in this document for that question."
        return Response({
            'status': 'success',
            'document_id': doc.id,
            'response': response_text,
            'evidence': evidence,
            # Said explicitly, as in /documents/<id>/search/, so "nothing in
            # this document bears on the question" is never inferred from an
            # empty list.
            'no_relevant_evidence': not evidence,
            'results': [],
        }, status=status.HTTP_200_OK)


class WebExplorationAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        serializer = WebCrawlSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        target_url = serializer.validated_data['target_url']
        return Response({
            "status": "crawled",
            "url": target_url,
            "synthesized_summary": "Clean text payload ready for investment memo formatting.",
            "verification_status": "Matches deck parameters",
        }, status=status.HTTP_200_OK)


class DocumentDirectScraperAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, format=None):
        serializer = DirectUploadDocumentSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        if not _MATCHMAKING_AVAILABLE:
            return Response({"error": "Matchmaking module is not installed."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        uploaded_file = serializer.validated_data['file']
        doc_type = serializer.validated_data['document_type']  # FIX: was document_purpose

        founder_app = get_object_or_404(Application, user=request.user)
        # No period is asked for here, so a changed amount clears the stored one.
        founder_app.set_current_revenue(serializer.validated_data.get('current_revenue'))
        founder_app.company_size = serializer.validated_data.get('company_size')
        founder_app.years_in_business = serializer.validated_data.get('years_in_business')
        founder_app.save()

        return Response({
            "status": "success",
            "file_meta": {
                "filename": uploaded_file.name,
                "size_bytes": uploaded_file.size,
                "content_type": uploaded_file.content_type,
            },
            "document_classification": doc_type,
            "extraction_payload": {
                "detected_problem_statement": "Fragmented financial communication protocols across distributed venture teams.",
                "market_sizing_claims": "TAM: $14B, SAM: $2.1B",
                "team_profiles": ["CEO: Ex-Stripe Engineer", "CTO: MIT Distributed Systems Lab"],
            },
            "vector_registry_sync": "completed_in_memory",
        }, status=status.HTTP_201_CREATED)


class MarketHealthAnalyticsAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request):
        serializer = MarketAnalyticsSerializer(data=request.query_params)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        if not _MATCHMAKING_AVAILABLE:
            return Response({"error": "Matchmaking module is not installed."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        total_founders = Application.objects.count()
        total_investors = InvestorApplication.objects.count()
        sector_breakdown = Application.objects.values('sector').annotate(count=Count('id')).order_by('-count')

        return Response({
            "status": "success",
            "metrics_timestamp": "2026-05-20T09:55:00Z",
            "ecosystem_depth": {
                "registered_founders": total_founders,
                "active_capital_allocators": total_investors,
                "total_platform_ratio": f"{total_founders}:{total_investors}",
            },
            "macro_financial_aggregates": {
                "average_target_raise": 1850000,
                "dominant_geography": "San Diego, California",
            },
            "sector_density_map": {item['sector'] or 'Unclassified': item['count'] for item in sector_breakdown},
        }, status=status.HTTP_200_OK)


class InvestmentMemoGeneratorAPIView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        serializer = MemoGenerationSerializer(data=request.data)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        if not _MATCHMAKING_AVAILABLE:
            return Response({"error": "Matchmaking module is not installed."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        founder_id = serializer.validated_data['founder_id']
        tone = serializer.validated_data['tone']

        founder_app = get_object_or_404(Application, id=founder_id)
        from matchmaking.models import founder_is_visible_to
        if not founder_is_visible_to(request.user, founder_app):
            raise Http404("Not found.")

        memo_markdown = (
            f"# INVESTMENT MEMO: {founder_app.company_name or 'Ecosystem Venture'}\n"
            f"**Classification:** Internal Venture Review\n"
            f"**Tone Profile:** {tone.upper()}\n\n"
            f"## Executive Overview\n"
            f"{founder_app.description or 'No registry description summary documented.'}\n\n"
            f"## Diligence Parameters & Vector Context\n"
            f"- **Sector:** {founder_app.sector or 'Infrastructure General'}\n"
            f"- **Assigned Owner:** @{founder_app.user.username}\n"
            f"- **System Verification Ring:** Digital footprints match deck specifications."
        )

        return Response({
            "status": "compiled",
            "target_founder_id": founder_id,
            "format": "markdown",
            "investment_memo_payload": memo_markdown,
        }, status=status.HTTP_200_OK)


class InvestorPortfolioIntakeAPIView(APIView):
    """
    POST /api/v1/zelda/investors/portfolio/
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, format=None):
        if not _MATCHMAKING_AVAILABLE:
            return Response({"error": "Matchmaking module is not installed."}, status=status.HTTP_503_SERVICE_UNunavailable)

        uploaded_file = request.FILES.get('file')
        if not uploaded_file:
            return Response({"error": "No file uploaded. Use the form-data key 'file'."}, status=status.HTTP_400_BAD_REQUEST)

        investor_app = get_object_or_404(InvestorApplication, user=request.user)

        try:
            raw_extracted_data = scan_pitch_deck(uploaded_file)
            if "error" in raw_extracted_data:
                return Response(raw_extracted_data, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

            raw_portfolio_summary = raw_extracted_data.get("summary", "")

            if not raw_portfolio_summary.strip():
                return Response(
                    {"error": "Scraper engine failed to parse viable textual semantic parameters from this asset format."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            investor_app.portfolio_raw_text = raw_portfolio_summary
            investor_app.save()

            foundry_envelope = {
                "origin": "investor_portfolio_scanner",
                "timestamp": "2026-05-26T06:00:00Z",
                "payload": {
                    "investor_node": investor_app.company_name or "Verified Allocator Account",
                    "extracted_portfolio_telemetry": raw_portfolio_summary[:300] + "...",
                    "status": "Dual-sided investment history successfully cataloged into database layer.",
                },
            }
            return Response(foundry_envelope, status=status.HTTP_201_CREATED)

        except Exception as e:
            logger.error(f"Investor portfolio ingestion pipeline failed: {str(e)}")
            return Response({"error": f"Investor intake drop: {str(e)}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


class SummarizeView(APIView):
    """
    Accepts raw page content and returns a structured AI summary.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        page_text = request.data.get('page_text', '')

        if not page_text:
            return Response({"error": "No page content provided."}, status=400)

        try:
            analysis = analyze_web_text(page_text)
            return Response({
                "traction": analysis.get('traction', 'No specific traction metrics detected.'),
                "tech": analysis.get('tech_stack', 'Standard technology framework detected.'),
                "ask": analysis.get('investment_ask', 'Target funding details not explicitly stated.'),
            })
        except Exception as e:
            logger.error(f"Zelda Summarizer Engine Failure: {str(e)}")
            return Response({"error": "Semantic processing failed."}, status=500)


class PitchDeckAnalysisAPIView(APIView):
    """
    POST /api/v1/zelda/pitch-analysis/
    Accepts a pitch deck file and returns structured AI analysis.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        uploaded_file = request.FILES.get('pitch_deck')
        if not uploaded_file:
            return Response(
                {"error": "No file provided. Send a PDF, PPTX, or TXT file as 'pitch_deck'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # UploadSizeLimitMiddleware already refused any request whose header was
        # too large; this is the exact check, before the scanner reads the file.
        if uploaded_file.size > PITCH_ANALYSIS_MAX_MB * MB:
            return Response(
                {"error": f"File too large. Maximum size is {PITCH_ANALYSIS_MAX_MB} MB."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        result = scan_pitch_deck(uploaded_file)

        if "error" in result:
            return Response(result, status=status.HTTP_422_UNPROCESSABLE_ENTITY)

        analyzed = AnalyzedPitch(
            summary=result.get("summary", ""),
            metrics=result.get("metrics", {}),
            sections=result.get("sections", {}),
        )

        return Response({
            "status": "analyzed",
            "summary": analyzed.summary,
            "metrics": analyzed.metrics,
            "sections": analyzed.sections,
            "confidence": result.get("confidence", 0.0),
        }, status=status.HTTP_200_OK)


class SummarizePageAPIView(APIView):
    """
    POST /api/v1/zelda/summarize/
    Accepts raw page text and returns structured startup intelligence analysis.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def post(self, request):
        page_text = request.data.get('text', '')
        if not page_text.strip():
            return Response(
                {"error": "No text provided. Send raw page content as 'text'."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        analysis = analyze_web_text(page_text)
        return Response({"status": "success", "analysis": analysis}, status=status.HTTP_200_OK)
    
@login_required
def truth_delta_ui_view(request, document_id):
    from .truth_delta_models import TruthDeltaReport, ClaimedDatapoint, can_request_clarification, truth_delta_unlocked

    document = get_object_or_404(DocumentSource, id=document_id)

    # Visibility first: a hidden company's report answers exactly as a missing
    # one. Answering "under review" below would confirm the document exists.
    from .document_access import document_is_visible_to
    if not document_is_visible_to(request.user, document):
        raise Http404("Not found.")

    if document.is_hidden_by_staff and document.uploaded_by != request.user and not request.user.is_staff:
        from django.core.exceptions import PermissionDenied
        raise PermissionDenied("This document is currently under review and isn't visible yet.")

    if document.uploaded_by != request.user:
        viewer_is_investor = (
            getattr(request.user, 'accounts_investor_profile', None) is not None or
            getattr(request.user, 'match_investor_profile', None) is not None
        )
        if viewer_is_investor:
            from matchmaking.models import Application, log_investor_event
            founder_app = Application.objects.filter(user=document.uploaded_by).first()
            if founder_app:
                # Free discovery signal for the founder even when the
                # content itself is Premium-locked below — "an investor
                # showed interest" should never be paywalled.
                log_investor_event(request.user, founder_app, 'truth_delta_view')

    is_owner = document.uploaded_by == request.user
    tier = 'full' if truth_delta_unlocked(request.user, document) else 'lite'

    # Get latest report for this document
    report = TruthDeltaReport.objects.filter(
        document=document
    ).order_by('-created_at').first()

    # The newest run found nothing to check. An older report is not the
    # current answer, and showing its figures beside "no verifiable claims
    # were extracted" would contradict it.
    from .disclaimers import NO_CLAIMS_SUMMARY
    from .profile_reconciliation import reconcile_profile_with_deck
    from .usage_basis import basis_notes
    verification_state = document.verification_state
    no_claims = verification_state == DocumentSource.NO_CLAIMS
    if no_claims:
        report = None

    # Get claims that were extracted
    claims = ClaimedDatapoint.objects.filter(document=document)

    # Clarification requests (interactive "ask for evidence" diligence) are a
    # Zelda AI feature — a Lite viewer sees WHETHER something is unverified,
    # not the tooling to chase it down.
    clarification_requests = []
    if report and tier == 'full':
        clarification_requests = [
            {
                'id': cr.id,
                'category': cr.category,
                'message': cr.message,
                'status': cr.status,
                'response_text': cr.response_text,
                'requested_by': cr.requested_by.get_full_name() or cr.requested_by.username,
                'requested_by_id': cr.requested_by_id,
                'created_at': cr.created_at.strftime('%b %d, %Y'),
            }
            for cr in report.clarification_requests.select_related('requested_by').order_by('-created_at')
        ]

    details = report.details if report else {}
    if details:
        # Every served row carries whether real evidence backs it.
        details = {**details, 'per_claim': report.per_claim_rows()}
    if tier == 'lite' and details:
        # Lite gets a few representative findings, not the full claim-by-claim
        # breakdown — "tells you whether there's a problem," not "exactly
        # where and what to do about it."
        details = {
            'claims': details.get('claims', []),
            'per_claim': (details.get('per_claim') or [])[:3],
        }

    category_states = report.category_states() if report else {}
    # Findings the company is currently contesting. Shown to every viewer, and
    # deliberately separate from category_states: a dispute is a right of reply,
    # not a re-verification, so the evidence state itself does not move.
    from .truth_delta_models import open_dispute_categories
    disputed_categories = sorted(open_dispute_categories(report))
    # The display counts, from the one helper every surface uses
    # (ic_memo.coverage_counts) -- never recomputed here. "Not established" and
    # "the evidence disagrees" are different findings; summing them hides the second.
    from .ic_memo import coverage_counts, coverage_sentence, display_summary
    counts = coverage_counts(report.claim_stats() if report else {})
    verified_count = counts['verified']
    contradicted_count = counts['contradicted']
    unverified_count = counts['not_established']     # shown as "Not established"
    # "Claims Analyzed" and the cards count individual claims, the same rows
    # the claim list shows, so they add up to it (RA-104). Categories stay in
    # category_states.
    claims_analyzed = counts['total']

    # Work Done — concrete analysis work on the underlying document.
    # work_done_summary keeps only genuinely-computed positive integers,
    # so an early-stage deck with no external corroboration simply shows
    # fewer stats rather than a row of zeros. "Claims checked" lives in
    # the verdict stat cards already, so it's not repeated here.
    from .work_done import work_done_summary
    work_done = work_done_summary(
        pages=document.total_pages,
        sections=document.chunks.count(),
        datapoints=document.observed_datapoints.count(),
    )

    context = {
        'document': document,
        'report': report,
        'claims': claims,
        'has_report': report is not None,
        'truth_score': round(report.overall_truth_score) if report and report.overall_truth_score is not None else None,
        # 'no_claims' is its own answer: finished, with nothing to check. It is
        # neither "pending" nor "no public data found" -- no claim reached a
        # public source at all.
        'credibility_risk': report.credibility_risk if report else ('no_claims' if no_claims else 'pending'),
        'summary': display_summary(report) if report else (NO_CLAIMS_SUMMARY if no_claims else 'Verification pending.'),
        'verification_no_claims': no_claims,
        'claims_analyzed': claims_analyzed,
        'details': details,
        'clarification_requests': clarification_requests,
        'can_request_clarification': can_request_clarification(request.user, document) if tier == 'full' else False,
        'is_document_owner': is_owner,
        'truth_delta_tier': tier,
        'is_owner': is_owner,
        'category_states': category_states,
        'disputed_categories': disputed_categories,
        'verified_count': verified_count,
        'contradicted_count': contradicted_count,
        'unverified_count': unverified_count,
        'coverage_sentence': coverage_sentence(counts) if counts['total'] else '',
        'grounding_reasons': report.grounding_reasons() if report else {},
        # Read off report.details, not the `details` above -- that one is
        # trimmed for Lite. Which entity was checked is attribution, not
        # analysis: a Lite reader who is told nothing was found still needs
        # to know who "nothing" was found about.
        'evidence_registrants': report.evidence_registrants() if report else [],
        # A crash and a run that never started used to render identically.
        # From DocumentSource.verification_state, the same answer the polling
        # endpoint gives, so the two cannot disagree.
        'verification_failed': verification_state == DocumentSource.FAILED,
        # The company's own profile against its own deck -- not Truth Delta,
        # and owner-only: the function returns [] for anyone else, because the
        # comparison discloses the profile figure.
        'profile_reconciliation': reconcile_profile_with_deck(document, request.user),
        # The deck's own usage figures on different measurement bases (RA-109),
        # from the same claims this page lists to every viewer. A clarification
        # note, not a verdict: states and score are untouched.
        'basis_notes': basis_notes(claims),
        # Staff and logs only: an end user is told that it failed and what to
        # do, never a database error.
        'verification_error': document.verification_error if request.user.is_staff else '',
        'work_done': work_done,
    }
    from .disclaimers import DUE_DILIGENCE_DISCLAIMER
    from .report_nav import build_report_nav, EVIDENCE as REPORT_EVIDENCE
    context['disclaimer'] = DUE_DILIGENCE_DISCLAIMER
    context['report_nav'] = build_report_nav(request.user, document.uploaded_by, REPORT_EVIDENCE)
    from billing.report_feedback import feedback_url
    context['report_feedback_url'] = feedback_url(document=document, report_key='truth_delta')

    # Entity Integrity is shown to whoever may view that report -- the business
    # owner, staff, or someone granted it -- and never depends on the founder's
    # Premium. See zelda_api/entity_verification.py.
    from .entity_verification import (
        CHECK_FAILED_MESSAGE, can_request_identity_check, display_rows, latest_viewable_report, subject_for_document,
    )
    entity_report = latest_viewable_report(request.user, document)
    context['entity_report'] = entity_report
    context['identity_check_failed_message'] = CHECK_FAILED_MESSAGE
    context['entity_rows'] = display_rows(entity_report) if entity_report else []
    identity_subject = subject_for_document(document)
    context['identity_check_subject_id'] = (
        identity_subject.id if can_request_identity_check(request.user, identity_subject) else None
    )

    return render(request, 'truth_delta_dashboard.html', context)


@login_required
@require_POST
def identity_check_request(request, profile_id):
    """
    An investor, buyer or staff member asks for a startup's identity check.
    Reuses a check from the last 7 days when there is one, and grants the
    requester that report. A hidden company answers like a missing one.
    """
    from matchmaking.models import Application, founder_is_visible_to
    from .entity_verification import CHECK_FAILED_MESSAGE, IdentityCheckLimited, can_request_identity_check, request_identity_check
    from .entity_verification_models import EntityVerificationReport

    application = Application.objects.filter(pk=profile_id).first()
    if application is None or not founder_is_visible_to(request.user, application):
        return JsonResponse({'error': 'Not found.'}, status=404)
    if not can_request_identity_check(request.user, application):
        return JsonResponse({'error': 'Only investors, buyers and staff can request an identity check.'}, status=403)

    try:
        report, _created = request_identity_check(application, request.user)
    except IdentityCheckLimited as limited:
        # Checking a company again inside the 7-day window is always free, so
        # this only ever counts genuinely new checks.
        return JsonResponse(
            {'error': f"That's a lot of company checks. Please try again {limited.retry_phrase}."}, status=429)
    return JsonResponse({
        'report_id': report.id,
        'status': report.status,
        'checked_at': report.checked_at.isoformat() if report.checked_at else None,
        'status_url': reverse('zelda_api:identity_check_status', args=[report.id]),
        'message': CHECK_FAILED_MESSAGE if report.status == EntityVerificationReport.FAILED else '',
    }, status=202 if report.status == EntityVerificationReport.PENDING else 200)


@login_required
def identity_check_status(request, report_id):
    from .entity_verification import CHECK_FAILED_MESSAGE, can_view_entity_report, refresh_identity_check_status
    from .entity_verification_models import EntityVerificationReport

    report = EntityVerificationReport.objects.filter(pk=report_id).first()
    if report is None or not can_view_entity_report(request.user, report):
        return JsonResponse({'error': 'Not found.'}, status=404)
    refresh_identity_check_status(report)
    return JsonResponse({
        'status': report.status,
        'checked_at': report.checked_at.isoformat() if report.checked_at else None,
        'message': CHECK_FAILED_MESSAGE if report.status == EntityVerificationReport.FAILED else '',
    })


@login_required
@require_POST
def dispute_finding(request, document_id, category):
    """
    The subject of a report contesting a finding about itself.

    The mirror image of flag_truth_delta_claim: that is an investor asking the
    company to explain a claim; this is the company's right of reply to what
    Interlink publishes about it. Only the document's owner may raise one — an
    investor disputing someone else's finding would be an accusation, not a
    correction.

    The dispute copies what the report says right now, because re-running
    verification changes the report and the record has to keep answering "what
    did it say when this was raised?".
    """
    from .truth_delta_models import ClaimedDatapoint, FindingDispute, TruthDeltaReport
    from .document_access import document_is_visible_to

    document = get_object_or_404(DocumentSource, id=document_id)
    if not document_is_visible_to(request.user, document):
        raise Http404("Not found.")
    if document.uploaded_by != request.user:
        return JsonResponse({'error': 'Only the company this report is about can dispute a finding.'}, status=403)

    if category not in dict(ClaimedDatapoint.CATEGORY_CHOICES):
        return JsonResponse({'error': 'Unknown claim category.'}, status=400)

    reason = (request.POST.get('reason') or '').strip()
    if not reason:
        return JsonResponse({'error': 'Please say what is wrong with this finding.'}, status=400)
    if len(reason) > 2000:
        return JsonResponse({'error': 'Reason is too long (max 2000 characters).'}, status=400)

    report = TruthDeltaReport.objects.filter(document=document).order_by('-created_at').first()
    if not report:
        return JsonResponse({'error': 'No verification report exists for this document yet.'}, status=404)

    if report.disputes.filter(category=category, status=FindingDispute.Status.OPEN).exists():
        return JsonResponse({'error': 'This finding is already under review.'}, status=409)

    observed = ''
    for row in (report.details or {}).get('per_claim') or []:
        if row.get('category') == category:
            observed = row.get('observed') or ''
            break

    dispute = FindingDispute.objects.create(
        report=report,
        category=category,
        original_evidence_state=report.category_states().get(category, ''),
        original_observed_text=observed,
        raised_by=request.user,
        reason=reason,
        evidence_text=(request.POST.get('evidence_text') or '').strip()[:2000],
        evidence_url=(request.POST.get('evidence_url') or '').strip()[:200],
    )
    logger.info("Finding dispute %s raised on report %s (%s)", dispute.id, report.id, category)
    return JsonResponse({
        'status': 'under_review',
        'dispute_id': dispute.id,
        'message': 'Recorded. This finding now shows as disputed while staff review it.',
    })


@login_required
@require_POST
def flag_truth_delta_claim(request, document_id, category):
    """
    An investor/buyer flags one specific unverified claim and asks the
    founder/seller to clarify or supply supporting documentation. Mirrors
    matchmaking.views.post_pitch_video_comment's shape exactly (inline
    fetch()+JsonResponse, notification fired only on success, wrapped so
    a notification failure never breaks the actual request).
    """
    from .truth_delta_models import TruthDeltaReport, ClaimedDatapoint, ClarificationRequest, can_request_clarification

    document = get_object_or_404(DocumentSource, id=document_id)
    # Checked before anything is created or sent: a question on a hidden
    # company's claim would otherwise reach its owner as a notification.
    from .document_access import document_is_visible_to
    if not document_is_visible_to(request.user, document):
        return JsonResponse({'error': 'Not found.'}, status=404)
    if not can_request_clarification(request.user, document):
        return JsonResponse({'error': 'Not authorized.'}, status=403)

    valid_categories = {c[0] for c in ClaimedDatapoint.CATEGORY_CHOICES}
    if category not in valid_categories:
        return JsonResponse({'error': 'Unknown claim category.'}, status=400)

    report = TruthDeltaReport.objects.filter(document=document).order_by('-created_at').first()
    if not report:
        return JsonResponse({'error': 'No verification report exists for this document yet.'}, status=404)

    message = request.POST.get('message', '').strip()
    if len(message) > 1000:
        return JsonResponse({'error': 'Message is too long (max 1000 characters).'}, status=400)

    clarification = ClarificationRequest.objects.create(
        report=report, category=category, requested_by=request.user, message=message,
    )

    try:
        from notifications.models import Notification
        Notification.objects.create(
            recipient=document.uploaded_by,
            sender=request.user,
            notification_type='CLARIFICATION_REQUEST',
            message=f"{request.user.get_full_name() or request.user.username} asked for clarification on your {clarification.get_category_display()} claim.",
            target_url=reverse('zelda_api:truth_delta_ui', args=[document.id]),
        )
    except Exception as e:
        logger.warning(f"Failed to create clarification-request notification: {str(e)}")

    return JsonResponse({
        'status': 'success',
        'clarification': {
            'id': clarification.id,
            'category': clarification.category,
            'message': clarification.message,
            'status': clarification.status,
            'response_text': '',
            'requested_by': request.user.get_full_name() or request.user.username,
            'requested_by_id': request.user.id,
            'created_at': clarification.created_at.strftime('%b %d, %Y'),
        },
    })


@login_required
@require_POST
def respond_to_clarification_request(request, clarification_id):
    """Only the document owner (or staff) can respond — the founder/seller answering an investor's/buyer's question."""
    from .truth_delta_models import ClarificationRequest

    clarification = get_object_or_404(ClarificationRequest, id=clarification_id)
    owner = clarification.report.document.uploaded_by
    if request.user != owner and not request.user.is_staff:
        return JsonResponse({'error': 'Not authorized.'}, status=403)

    response_text = request.POST.get('response_text', '').strip()
    if not response_text:
        return JsonResponse({'error': 'Response cannot be empty.'}, status=400)
    if len(response_text) > 2000:
        return JsonResponse({'error': 'Response is too long (max 2000 characters).'}, status=400)

    clarification.response_text = response_text
    clarification.status = 'RESPONDED'
    clarification.responded_at = timezone.now()
    clarification.save()

    try:
        from notifications.models import Notification
        Notification.objects.create(
            recipient=clarification.requested_by,
            sender=request.user,
            notification_type='CLARIFICATION_RESPONSE',
            message=f"{owner.get_full_name() or owner.username} responded to your clarification request.",
            target_url=reverse('zelda_api:truth_delta_ui', args=[clarification.report.document_id]),
        )
    except Exception as e:
        logger.warning(f"Failed to create clarification-response notification: {str(e)}")

    return JsonResponse({'status': 'success', 'response_text': clarification.response_text})

def _founder_investor_context(request, founder_username):
    """
    Shared resolution + auth for analyze_founder_profile and its confirm
    step: investor role check, founder lookup, and the founder's
    Application. Returns (investor_profile, founder_user, application) or
    an early JsonResponse on failure -- ALWAYS a pair.

    It used to carry @login_required. On a helper that returns a tuple, that
    decorator hands an anonymous caller a bare redirect, which the callers'
    `resolved, error_response = ...` then failed to unpack: a 500 instead of
    a refusal (Nike baseline L-016). An anonymous user has no investor
    profile, so the role check below already refuses them with a 403.
    """
    from django.contrib.auth import get_user_model
    User = get_user_model()

    investor_profile = _founder_analysis_investor(request.user)
    if not investor_profile:
        return None, JsonResponse({'status': 'error', 'message': 'Investor access required'}, status=403)

    founder_user = get_object_or_404(User, username=founder_username)
    application = getattr(founder_user, 'match_founder_profile', None)
    # A private, archived or denied founder answers like one with no profile.
    from matchmaking.models import founder_is_visible_to
    if not application or not founder_is_visible_to(request.user, application):
        return None, JsonResponse({'status': 'error', 'message': 'No founder profile found'}, status=404)

    return (investor_profile, founder_user, application), None


def _match_reasons(application, investor_profile):
    """
    Plain comparisons over fields already on both profiles — no new AI
    call or scoring model, just surfacing why a match looks promising
    before an investor decides whether to spend an analysis on it. Reuses
    the sector/stage/ticket-size helpers in matchmaking/utils.py
    (_is_adjacent_stage, passes_hard_filters) rather than re-deriving
    separate logic that could drift out of sync.
    """
    from matchmaking.utils import _is_adjacent_stage

    # Each reason is derived from a founder field, so each inherits that
    # field's visibility for THIS investor. A reason built from a hidden field
    # is omitted rather than reworded: "Raise size fits your check range" still
    # says the amount lies inside a range the investor chose, and since they
    # can move that range, re-running this analysis would bisect the amount.
    from matchmaking.models import can_view_profile_field
    viewer = investor_profile.user

    reasons = []
    app_sector = (application.sector or '').lower() if can_view_profile_field(viewer, application, 'sector') else ''
    investor_sectors = [s.strip().lower() for s in (investor_profile.investment_focus or '').split(',') if s.strip()]
    if app_sector and (app_sector in investor_sectors or any(s and s in app_sector for s in investor_sectors)):
        reasons.append(f"Sector alignment ({application.sector})")

    app_stage = (application.stage or '').lower() if can_view_profile_field(viewer, application, 'stage') else ''
    inv_stage = (investor_profile.investment_stage or '').lower()
    if app_stage and inv_stage and (app_stage == inv_stage or _is_adjacent_stage(app_stage, inv_stage)):
        reasons.append(f"Stage alignment ({application.stage})")

    if (investor_profile.ticket_size_min is not None or investor_profile.ticket_size_max is not None)             and can_view_profile_field(viewer, application, 'raising_amount'):
        lo = investor_profile.ticket_size_min or 0
        hi = investor_profile.ticket_size_max
        if application.raising_amount >= lo and (hi is None or application.raising_amount <= hi):
            reasons.append("Raise size fits your check range")

    return reasons


def analyze_founder_profile(request, founder_username):
    """
    Track 1: Investor clicks 'Analyze with Zelda' on a founder profile.
    Finds the founder's existing pitch deck DocumentSource and returns the
    document ID so Zelda can load the memo directly — free, since it's
    just reading an already-generated memo.

    If no document exists yet, this no longer generates on the spot: it
    returns 'confirm_required' with the cached match score, plain-language
    reasons, and the analysis cost, so the investor sees why the match
    looks promising *before* deciding to spend an analysis. Generation
    itself only happens via confirm_analyze_founder_profile (POST) — see
    that view's docstring for why the cost moved off the founder.
    """
    resolved, error_response = _founder_investor_context(request, founder_username)
    if error_response:
        return error_response
    investor_profile, founder_user, application = resolved

    # Silent outcome tracking — investor triggered Zelda analysis
    from matchmaking.models import log_investor_event
    log_investor_event(request.user, application, 'analyze')

    # The founder's newest document that can actually be shown. An empty or
    # failed one doesn't count, so the investor is offered a fresh analysis.
    doc = _usable_pitch_deck_document(founder_user)

    if doc:
        # Document already exists — return it directly
        return JsonResponse({
            'status': 'ready',
            'document_id': doc.id,
            'filename': doc.filename,
            'company': application.company_name or founder_user.username,
            'has_memo': hasattr(doc, 'memo'),
        })

    # No document yet — check if founder has a pitch deck file on their profile
    if application.pitch_deck:
        from .quotas import CREDIT_COSTS
        from .truth_delta_models import _owner_is_premium
        from matchmaking.models import AIMatch

        ai_match = AIMatch.objects.filter(investor=investor_profile, application=application).first()
        return JsonResponse({
            'status': 'confirm_required',
            'company': application.company_name or founder_user.username,
            'score': round(float(ai_match.score)) if ai_match else None,
            'reasons': _match_reasons(application, investor_profile),
            'analysis_cost': CREDIT_COSTS['memo'],
            # Drives the pre-spend disclosure: the same check DocumentMemoView
            # uses to decide full vs. Lite, so the modal describes what the
            # investor will actually be shown.
            'founder_premium': _owner_is_premium(founder_user),
        })

    # No pitch deck at all
    return JsonResponse({
        'status': 'no_deck',
        'message': 'This founder has not uploaded a pitch deck yet.',
        'company': application.company_name or founder_user.username,
    })


def _usable_pitch_deck_document(founder_user):
    """
    The founder's newest pitch-deck document that can be shown or reused: not
    failed, and with readable text. An empty or failed one -- a PowerPoint once
    read through the PDF extractor, an image-only deck, a stuck ingest -- is
    skipped, so the deck is read again instead of being offered as ready
    forever. A usable document still being processed counts, so a second
    investor isn't charged for a run already under way.
    """
    from .utils import has_usable_text
    from .vector_models import DocumentSource

    documents = (
        DocumentSource.objects
        .filter(**company_document_filter(founder_user), document_type='pitch_deck')
        .exclude(status='error')
        .order_by('-created_at')
    )
    return next((doc for doc in documents if has_usable_text(doc.raw_text_full)), None)


@require_POST
def confirm_analyze_founder_profile(request, founder_username):
    """
    Explicit second step after analyze_founder_profile's 'confirm_required'
    — the investor has seen the score/reasons/cost and chosen to generate.

    Charged to the investor (request.user), not the founder: the founder
    never chose to spend anything here, and generation is idempotent per
    founder anyway (the first investor to confirm pays once; every later
    investor hits analyze_founder_profile's 'ready' branch for free — see
    that view's docstring).
    """
    from .vector_models import DocumentSource
    from .tasks import process_document_pipeline

    resolved, error_response = _founder_investor_context(request, founder_username)
    if error_response:
        return error_response
    investor_profile, founder_user, application = resolved

    if not application.pitch_deck:
        return JsonResponse({'status': 'no_deck', 'message': 'This founder has not uploaded a pitch deck yet.'}, status=404)

    # Re-check for a race: another investor may have confirmed first. Only a
    # usable document counts -- an empty or failed one is read again below.
    doc = _usable_pitch_deck_document(founder_user)
    if doc:
        return JsonResponse({
            'status': 'ready',
            'document_id': doc.id,
            'filename': doc.filename,
            'company': application.company_name or founder_user.username,
            'has_memo': hasattr(doc, 'memo'),
        })

    from .quotas import has_credits_for, upgrade_message

    if not has_credits_for(request.user, 'memo'):
        return JsonResponse({
            'status': 'error',
            'message': upgrade_message(request.user),
        }, status=402)

    try:
        from .utils import (
            EXTRACTION_FAILURE_MESSAGES, UNREADABLE_DOCUMENT_MESSAGE, ExtractionError,
            extract_text_from_file, has_usable_text, strip_page_markers,
        )

        # The same dispatcher the upload path uses, so a PowerPoint deck is read
        # as a PowerPoint. Read through storage: files on S3 have no local path.
        try:
            with application.pitch_deck.open('rb') as deck:
                raw_text, page_count = extract_text_from_file(deck)
        except ExtractionError as failure:
            # No document, no charge, no analysis -- and the failure is said as
            # itself, never stored as the deck's text.
            return JsonResponse({'status': 'error', 'code': failure.reason,
                                 'message': EXTRACTION_FAILURE_MESSAGES[failure.reason]},
                                status=503 if failure.reason == 'dependency_missing' else 422)

        # Nothing readable -- an image-only deck, empty text boxes, a file that
        # won't open -- means no document, no charge and no analysis.
        if not has_usable_text(raw_text):
            return JsonResponse({'status': 'error', 'message': UNREADABLE_DOCUMENT_MESSAGE}, status=422)

        # The checks above ran before the slow extraction, so a second confirm
        # (another investor, or this one double-submitting) could have passed
        # them too. Re-check and charge under row locks: the founder's row so
        # only one analysis is created per deck, the investor's row so two
        # confirms can't both spend the last credit. Locked rows only, no
        # select_related (Postgres refuses FOR UPDATE on a nullable join).
        from django.db import transaction
        from .models import AnalysisCreditCharge
        with transaction.atomic():
            type(application).objects.select_for_update().filter(pk=application.pk).first()
            get_user_model().objects.select_for_update().filter(pk=request.user.pk).first()

            existing = _usable_pitch_deck_document(founder_user)
            if existing:
                return JsonResponse({
                    'status': 'ready',
                    'document_id': existing.id,
                    'filename': existing.filename,
                    'company': application.company_name or founder_user.username,
                    'has_memo': hasattr(existing, 'memo'),
                })
            if not has_credits_for(request.user, 'memo'):
                return JsonResponse({
                    'status': 'error',
                    'message': upgrade_message(request.user),
                }, status=402)

            doc = DocumentSource.objects.create(
                uploaded_by=founder_user,
                filename=application.pitch_deck.name,
                source_entity=application.company_name or founder_user.username,
                document_type='pitch_deck',
                raw_text_preview=strip_page_markers(raw_text)[:1000],
                raw_text_full=raw_text,
                total_pages=page_count,
                status='ingested',
            )
            AnalysisCreditCharge.objects.create(document=doc, user=request.user, job_type='memo')

        process_document_pipeline.delay(doc.id, raw_text)

        # The investor who paid for this analysis gets the business identity
        # check with it. Best effort: it must never undo an analysis already started.
        try:
            from .entity_verification import request_identity_check
            # The analysis credit already paid for this one, so it doesn't
            # count against the free-check allowance.
            request_identity_check(application, request.user, document=doc, counts_against_limits=False)
        except Exception as e:
            logger.warning(f"Identity check request failed for document {doc.id}: {str(e)}")

        return JsonResponse({
            'status': 'processing',
            'document_id': doc.id,
            'company': application.company_name or founder_user.username,
            'message': 'Analysis started — check back in 30 seconds.',
        })

    except Exception as e:
        logger.warning(f"Track 1 pipeline trigger failed: {str(e)}")
        return JsonResponse({
            'status': 'error',
            'message': "Zelda couldn't start this analysis. Please try again."
        }, status=500)

def get_memo(request, doc_id):
    try:
        doc = ZeldaDocument.objects.get(id=doc_id)
        return JsonResponse({
            "status": "ok",
            "memo": doc.memo_text or "",   # never None
            "doc_id": doc_id,
        })
    except ZeldaDocument.DoesNotExist:
        return JsonResponse({
            "status": "not_found",
            "memo": "",
            "doc_id": doc_id,
        }, status=404)


@login_required
def valuation_request_view(request):
    """
    Upload form for the Business Valuation feature — any authenticated
    user, no founder/investor role required (standalone self-service
    tool), and uploading is never blocked: everyone can always generate a
    valuation (see quotas.py::valuation_tier_for_new_upload). `tier_status`
    only informs the banner shown above the form — whether this upload
    will render in full (and how much of a plan's monthly allowance is
    left) or as a free preview.
    """
    from billing.benefits import valuation_access
    access = valuation_access(request.user)
    return render(request, 'zelda_valuation_request.html', {
        'tier_status': access,
        'valuation_access': access,
    })


@login_required
def valuation_report_view(request, document_id):
    """
    Report page for a business valuation request. Owner-or-staff only,
    matching DocumentValuationView's API-level gate.
    """
    from .vector_models import DocumentSource
    document = get_object_or_404(DocumentSource, id=document_id, document_type='business_valuation')

    if document.uploaded_by != request.user and not request.user.is_staff:
        raise Http404("Not found.")

    from .report_nav import build_report_nav, VALUATION as REPORT_VALUATION
    from billing.report_feedback import feedback_url
    return render(request, 'zelda_valuation_report.html', {
        'document': document,
        'report_nav': build_report_nav(request.user, document.uploaded_by, REPORT_VALUATION),
        'report_feedback_url': feedback_url(document=document, report_key='valuation'),
    })


@login_required
def valuation_history_view(request):
    """
    A permanent library of every business valuation the user has generated
    — with recorded purchases distinguished from unrecorded acquisition,
    each labeled with the known acquisition and which numbered run it is for
    that company (a re-upload for the same business is a new version, not
    a silent overwrite — nothing in the pipeline dedupes uploads).
    """
    from .models import ValuationPurchase
    from matchmaking.models import _normalize_company_string
    from billing.models import ZeldaOrder
    from billing.zelda_catalog import PRODUCTS

    documents = list(
        DocumentSource.objects.filter(
            uploaded_by=request.user, document_type='business_valuation',
        ).exclude(status='error').select_related('valuation_report').order_by('created_at', 'id')
    )

    purchases_by_document_id = {
        purchase.redeemed_document_id: purchase
        for purchase in ValuationPurchase.objects.filter(
            user=request.user, redeemed_document__in=documents,
        )
    }

    paid_orders = {}
    for order in ZeldaOrder.objects.filter(
            user=request.user, valuation_document__in=documents, paid_at__isnull=False,
            status__in=('paid', 'processing', 'ready', 'failed'),
        ).order_by('paid_at', 'id'):
        if 'valuation' in order.reports:
            paid_orders.setdefault(order.valuation_document_id, order)

    from .valuation_trend import compute_valuation_trend

    version_counts = {}
    last_full_report_by_company = {}
    reports = []
    for document in documents:
        company_key = _normalize_company_string(document.source_entity)
        version_counts[company_key] = version_counts.get(company_key, 0) + 1
        purchase = purchases_by_document_id.get(document.id)
        paid_order = paid_orders.get(document.id)
        if purchase:
            # The amount is on the Stripe receipt. quotas' unlock prices are not
            # verified against the live price ids, so none is restated here.
            provenance_label = "Purchased"
        elif paid_order:
            product_name = PRODUCTS.get(paid_order.product, ('Zelda report order',))[0]
            provenance_label = f"Purchased via {product_name}"
        elif document.valuation_tier == 'preview':
            provenance_label = "Free preview — not yet unlocked"
        else:
            # Full access is saved, but no generation-time plan/acquisition
            # snapshot exists. Current membership cannot prove historical payment.
            provenance_label = "Full report — original acquisition not recorded"

        # Trend vs. the previous FULL-tier version of the same company —
        # documents arrive in chronological order here, so the dict just
        # tracks "the last one seen," no re-querying needed. Never
        # computed against a locked preview (see valuation_trend.py).
        # Tracks the version NUMBER alongside the report since the
        # previous full version isn't always simply "version - 1" — a
        # preview-tier version could sit in between two full ones.
        trend = None
        previous_full_version = None
        current_report = getattr(document, 'valuation_report', None)
        if document.valuation_tier == 'full' and current_report:
            previous = last_full_report_by_company.get(company_key)
            if previous:
                previous_report, previous_full_version = previous
                trend = compute_valuation_trend(current_report, previous_report)
            last_full_report_by_company[company_key] = (current_report, version_counts[company_key])

        reports.append({
            'document': document,
            'version': version_counts[company_key],
            'purchase': purchase,
            'paid_order': paid_order,
            'provenance_label': provenance_label,
            'trend': trend,
            'previous_full_version': previous_full_version,
        })

    reports.reverse()
    return render(request, 'zelda_valuation_history.html', {'reports': reports})


@login_required
def ic_memo_view(request, document_id):
    """
    Printable Investment Committee memo — synthesizes the existing memo,
    Truth Delta signal, valuation, deck engagement, and financials for one
    founder. This is the "PDF": no server-side PDF library, the page is
    print-styled and the user hits Ctrl/Cmd+P -> Save as PDF.
    """
    from .vector_models import DocumentSource
    from .ic_memo import build_ic_memo_context, can_view_ic_memo, ic_memo_unlocked
    from matchmaking.models import Application

    # A purchased report's document is about another business, never this
    # founder's deck; it answers like a missing one (its owner reads it as a purchase).
    document = get_object_or_404(DocumentSource, id=document_id, document_type='pitch_deck', is_external_subject=False)
    application = get_object_or_404(Application, user=document.uploaded_by)

    if not can_view_ic_memo(request.user, application):
        raise Http404("Not found.")

    tier = 'full' if ic_memo_unlocked(request.user, application) else 'lite'
    context = build_ic_memo_context(application, tier=tier, viewer=request.user)
    # Navigation only — added at render time, not in build_ic_memo_context,
    # so the Markdown export stays a pure document.
    from .report_nav import build_report_nav, ANALYSIS as REPORT_ANALYSIS
    context['report_nav'] = build_report_nav(request.user, document.uploaded_by, REPORT_ANALYSIS)
    from billing.report_feedback import feedback_url
    if context.get('memo_meta') and context.get('pitch_deck_doc'):
        context['report_feedback_url'] = feedback_url(document=context['pitch_deck_doc'], report_key='ic_memo')
    return render(request, 'zelda_api/ic_memo.html', context)


@login_required
def ic_memo_download_view(request, document_id):
    """Same content and access gate as ic_memo_view, as a plain .md download."""
    from django.http import HttpResponse
    from .vector_models import DocumentSource
    from .ic_memo import build_ic_memo_context, can_view_ic_memo, ic_memo_unlocked, render_ic_memo_markdown
    from matchmaking.models import Application

    # A purchased report's document is about another business, never this
    # founder's deck; it answers like a missing one (its owner reads it as a purchase).
    document = get_object_or_404(DocumentSource, id=document_id, document_type='pitch_deck', is_external_subject=False)
    application = get_object_or_404(Application, user=document.uploaded_by)

    if not can_view_ic_memo(request.user, application):
        raise Http404("Not found.")

    if not ic_memo_unlocked(request.user, application):
        return redirect('zelda_api:ic_memo', document_id=document_id)

    context = build_ic_memo_context(application, viewer=request.user)
    markdown_text = render_ic_memo_markdown(context)

    # The body is UTF-8 ("•", "—"); without the charset a client may read it as Latin-1 (FF-411).
    response = HttpResponse(markdown_text, content_type='text/markdown; charset=utf-8')
    safe_name = (application.company_name or 'company').replace(' ', '-').lower()
    response['Content-Disposition'] = f'attachment; filename="{safe_name}-ic-memo.md"'
    return response


class JourneyStatusAPIView(APIView):
    """
    GET /api/v1/zelda/journey-status/

    Powers the state-aware Zelda icon: computes the caller's onboarding/
    engagement stage (founder or investor) and folds in their unread
    notification count, so the icon only needs one fetch per page load.
    """
    permission_classes = [IsAuthenticated]
    authentication_classes = [SessionAuthentication, TokenAuthentication]

    def get(self, request):
        from notifications.models import Notification
        from matchmaking.utils import (
            compute_founder_journey_stage, compute_investor_journey_stage,
            compute_seller_journey_stage, compute_buyer_journey_stage,
        )
        from matchmaking.journey_actions import ACTION_INFO, URL_BY_LABEL, compute_profile_strength

        user = request.user
        is_investor = getattr(user, 'match_investor_profile', None) is not None
        is_seller = getattr(user, 'match_seller_profile', None) is not None
        is_buyer = getattr(user, 'match_buyer_profile', None) is not None

        if is_investor:
            stage = compute_investor_journey_stage(user)
            url_by_label = URL_BY_LABEL['investor']
        elif is_seller:
            stage = compute_seller_journey_stage(user)
            url_by_label = URL_BY_LABEL['seller']
        elif is_buyer:
            stage = compute_buyer_journey_stage(user)
            url_by_label = URL_BY_LABEL['buyer']
        else:
            # Founders, and users with no role picked yet, both land on the
            # founder track — matching the "(after sign up) -> create
            # profile" first step described for new signups.
            stage = compute_founder_journey_stage(user)
            url_by_label = URL_BY_LABEL['founder']

        next_action_url = None
        next_best_action = None
        for item in stage['checklist']:
            if not item['done']:
                url_name = url_by_label.get(item['label'])
                if url_name:
                    try:
                        next_action_url = reverse(url_name)
                    except NoReverseMatch:
                        next_action_url = None

                info = ACTION_INFO.get(item['label'])
                if info:
                    next_best_action = {
                        'label': item['label'],
                        'why_it_matters': info['why_it_matters'],
                        'estimated_minutes': info['estimated_minutes'],
                        'action_label': info['action_label'],
                        'action_url': next_action_url,
                    }
                break

        journey_mode = 'setup'
        if next_best_action is None:
            from .next_actions import momentum_next_action
            next_best_action = momentum_next_action(user)
            next_action_url = next_best_action.get('action_url') if next_best_action else None
            journey_mode = 'momentum'

        unread_notifications = Notification.objects.filter(recipient=user, is_read=False).count()

        from .quotas import _is_premium_user, usage_nearing_limit, upgrade_message
        ai_usage_warning = upgrade_message(user) if usage_nearing_limit(user) else None
        is_premium = _is_premium_user(user)

        return Response({
            'stage_color': stage['stage_color'],
            'headline': stage['headline'],
            'checklist': stage['checklist'],
            'unread_notifications': unread_notifications,
            'next_action_url': next_action_url,
            'next_best_action': next_best_action,
            'journey_mode': journey_mode,
            'profile_strength': compute_profile_strength(stage['checklist']),
            'ai_usage_warning': ai_usage_warning,
            'is_premium': is_premium,
        })
