# zelda_api/truth_delta_sources.py
"""
Data source integrations for Truth Delta verification.
Pulls observed data from: Crunchbase, SEC EDGAR, News.

Deliberately does NOT integrate LinkedIn (or scrape it directly) — the
official LinkedIn API requires partner approval most projects can't get,
and scraping linkedin.com directly violates its Terms of Service. SEC
EDGAR and Crunchbase/NewsAPI (with a legitimate key) are the sources kept
here on purpose.
"""
import logging
import re
import requests
from datetime import date
from typing import Dict, List, Optional, Tuple
from django.conf import settings
from .source_capabilities import capability_for, may_store, origin_for
from .truth_delta_models import ObservedDatapoint, ExternalDataSource
from .financial_metrics import currency_code

logger = logging.getLogger(__name__)


def _full_year(fact):
    """A fact covering one fiscal year: 52/53-week years run 357-371 days."""
    try:
        days = (date.fromisoformat(fact['end']) - date.fromisoformat(fact['start'])).days
    except (KeyError, TypeError, ValueError):
        return False
    return 350 <= days <= 380


class DataSourceIntegration:
    """Base class for all data source integrations"""

    source_type = None

    # Why this source's last fetch came back empty, when it did: one of
    # 'timeout' / 'request_error' (the attempt failed) or 'not_found' /
    # 'ambiguous' / 'name_mismatch' (the source answered, and this is what it
    # said). None means the fetch succeeded or the source never ran. The
    # report's grounding reads this to tell an absence from an outage.
    last_failure_reason = None
    source_name = None

    def extract_currency(self, data: Dict, category: str) -> str:
        """Only the source's explicit currency metadata can fill this code."""
        return ''

    def authenticate(self) -> bool:
        """Check if API credentials are valid"""
        raise NotImplementedError

    def fetch_company_data(self, company_name: str, domain: str = None) -> Dict:
        """Fetch company data from this source"""
        raise NotImplementedError

    def extract_revenue(self, data: Dict) -> Optional[Tuple[float, str]]:
        """Extract revenue figure (value, unit)"""
        raise NotImplementedError

    def extract_customers(self, data: Dict) -> Optional[int]:
        """Extract customer count"""
        raise NotImplementedError

    def extract_employees(self, data: Dict) -> Optional[int]:
        """Extract employee count"""
        raise NotImplementedError

    def extract_funding(self, data: Dict) -> Optional[float]:
        """Extract total funding raised"""
        raise NotImplementedError

    def extract_growth_rate(self, data: Dict) -> Optional[float]:
        """Extract YoY growth rate"""
        raise NotImplementedError

    def extract_time_period(self, data: Dict) -> Optional[str]:
        """
        Best-effort label for when the observed data is from (e.g. 'FY2025
        10-K'), so a stale figure doesn't get compared against a fresh
        pitch-deck claim without context. Optional — sources that don't
        know return None.
        """
        return None


class CrunchbaseIntegration(DataSourceIntegration):
    """Integration with Crunchbase API for company data"""

    source_type = 'crunchbase'
    source_name = 'Crunchbase'

    def extract_currency(self, data: Dict, category: str) -> str:
        # annual_revenue is unqualified; total_funding_usd names its currency.
        return 'USD' if category == 'funding_raised' and data.get('total_funding_usd') is not None else ''

    def __init__(self):
        self.api_key = getattr(settings, 'CRUNCHBASE_API_KEY', None)
        self.base_url = 'https://api.crunchbase.com/v4'
        self.session = requests.Session()
        if self.api_key:
            self.session.headers.update({'X-Cb-User-Key': self.api_key})

    def authenticate(self) -> bool:
        """Verify API key is valid"""
        if not self.api_key:
            logger.info("No Crunchbase API key configured — skipping this source.")
            return False

        try:
            response = self.session.get(f"{self.base_url}/entities/companies", params={'limit': 1}, timeout=10)
            return response.status_code == 200
        except Exception as e:
            logger.error(f"Crunchbase auth failed: {e}")
            return False

    def fetch_company_data(self, company_name: str, domain: str = None) -> Dict:
        """Fetch company data from Crunchbase"""
        if not self.api_key:
            return {}

        try:
            # Search by domain first (most reliable)
            if domain:
                response = self.session.get(
                    f"{self.base_url}/entities/companies",
                    params={'domain_name': domain, 'sort_order': 'desc', 'sort_by': 'founded_on'},
                    timeout=10,
                )
                if response.status_code == 200:
                    data = response.json()
                    if data.get('entities'):
                        return data['entities'][0]

            # Fallback to name search
            response = self.session.get(
                f"{self.base_url}/entities/companies",
                params={'name': company_name, 'limit': 1},
                timeout=10,
            )

            if response.status_code == 200:
                data = response.json()
                if data.get('entities'):
                    return data['entities'][0]

            return {}

        except Exception as e:
            logger.error(f"Crunchbase fetch failed for {company_name}: {e}")
            return {}

    def extract_revenue(self, data: Dict) -> Optional[Tuple[float, str]]:
        if not data:
            return None
        annual_revenue = data.get('annual_revenue')
        if annual_revenue and isinstance(annual_revenue, (int, float)):
            return float(annual_revenue), '$'
        return None

    def extract_customers(self, data: Dict) -> Optional[int]:
        if not data:
            return None
        customers = data.get('num_customers')
        if customers:
            return int(customers)
        return None

    def extract_employees(self, data: Dict) -> Optional[int]:
        if not data:
            return None
        employees = data.get('num_employees_max') or data.get('num_employees_min')
        if employees:
            return int(employees)
        return None

    def extract_funding(self, data: Dict) -> Optional[float]:
        if not data:
            return None
        funding = data.get('total_funding_usd')
        if funding:
            return float(funding)
        return None

    def extract_growth_rate(self, data: Dict) -> Optional[float]:
        return None


class SECFilingsIntegration(DataSourceIntegration):
    """
    Integration with SEC EDGAR's public XBRL "company facts" API. Needs no
    API key — only applies to companies that file with the SEC (public
    companies, or private ones with registered securities), so it will
    correctly find nothing for most venture-stage founders. When it does
    find a filer, the numbers are the company's own audited/reported
    figures, not an estimate.
    """

    source_type = 'sec'
    source_name = 'SEC EDGAR'

    # SEC's fair-access policy requires a descriptive User-Agent with a
    # real contact — a generic/missing one gets rate-limited or blocked.
    # Deployers should replace the email with their own if this integration
    # gets meaningful production traffic.
    USER_AGENT = 'Interlink Foundry Truth Delta (contact: admin@interlinkfoundry.com)'

    REVENUE_TAGS = [
        'Revenues',
        'RevenueFromContractWithCustomerExcludingAssessedTax',
        'RevenueFromContractWithCustomerIncludingAssessedTax',
    ]

    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({'User-Agent': self.USER_AGENT})

    def authenticate(self) -> bool:
        """SEC EDGAR is public, always available."""
        return True

    # SEC's company-search does a PREFIX match against its internal
    # "conformed name," which uses abbreviated legal suffixes ("MICROSOFT
    # CORP", "STARBUCKS CORP", "COSTCO WHOLESALE CORP /NEW") — a search
    # for the full legal name ("Microsoft Corporation") returns nothing
    # at all, since "Corporation" never prefix-matches "CORP". Confirmed
    # live: only 2 of 6 real companies resolved before this fix.
    _LEADING_THE_RE = re.compile(r'^the\s+', re.IGNORECASE)
    _TRAILING_LEGAL_SUFFIXES = [
        'incorporated', 'inc', 'corporation', 'corp', 'company', 'co',
        'l\\.l\\.c', 'llc', 'limited', 'ltd', 'l\\.p', 'plc',
    ]

    @classmethod
    def _normalize_company_name_for_search(cls, company_name: str) -> str:
        """
        Strips a leading "The " and one trailing legal-entity suffix, so
        the search targets just the distinctive core name — which SEC's
        prefix match reliably finds regardless of which exact suffix
        abbreviation ("Corp" vs "Corporation" vs "Inc" vs "Incorporated")
        the filer's conformed name actually uses.
        """
        name = cls._LEADING_THE_RE.sub('', company_name.strip())
        for suffix in cls._TRAILING_LEGAL_SUFFIXES:
            pattern = re.compile(rf',?\s*{suffix}\.?\s*$', re.IGNORECASE)
            if pattern.search(name):
                name = pattern.sub('', name).strip()
                break
        return name or company_name.strip()

    # Brand names that don't share a root with their SEC-registered legal
    # name at all — suffix-stripping can't fix these since the mismatch
    # isn't a legal suffix, it's a genuinely different name. Deliberately
    # small and hand-curated (only cases actually confirmed against SEC),
    # not a general-purpose company-name database.
    KNOWN_ALIASES = {
        'meta': 'Meta Platforms',
        'facebook': 'Meta Platforms',
        'google': 'Alphabet',
        'alphabet inc': 'Alphabet',
    }

    # CIKs are stable, permanent identifiers — safe to cache for a long
    # time once found. A "not found" result gets a much shorter TTL,
    # since it's more likely to reflect a transient SEC issue or a
    # resolvable gap (e.g. an alias not yet added) than a fact that will
    # never change.
    _CACHE_TTL_FOUND = 60 * 60 * 24 * 7
    _CACHE_TTL_NOT_FOUND = 60 * 60 * 6

    # Reasons that describe the ATTEMPT rather than the company. A successful
    # query that matched nothing is evidence; an unreachable source is not.
    TRANSIENT_REASONS = ('timeout', 'request_error')

    def _find_cik(self, company_name: str) -> Optional[str]:
        """Thin wrapper over resolve_with_diagnostics for callers that only need the CIK."""
        cik, _reason = self.resolve_with_diagnostics(company_name)
        return cik

    def resolve_with_diagnostics(self, company_name: str,
                                 selected_cik: str = None) -> Tuple[Optional[str], Optional[str]]:
        """
        Which SEC registrant this company is, and WHY when there isn't one:
        'not_found' | 'ambiguous' | 'timeout' | 'request_error'.

        Identity is not decided here. It is decided once, in
        sec_company_identity, and every SEC-consuming subsystem receives that
        decision -- because when Truth Delta and Entity Integrity each
        resolved names independently they disagreed live on 2026-09-26,
        0000887557 against 0000829224, and presented findings about two
        registrants as facts about one company.

        Truth Delta happened to be right that day only because its own search
        passed `type=10-K`, which excluded the dormant registrant by luck of a
        query parameter. That search is gone with the filter: it would also
        drop foreign private issuers filing 20-F or 40-F, and newly public
        companies with no annual report yet.

        What remains Truth Delta's question is CAPABILITY -- whether that
        registrant can supply revenue evidence. Identity and capability are
        different questions, and conflating them broke every Form D-only
        private company once already.

        The distinction the reason preserves is still #98's: a company that is
        genuinely private and has no SEC filings, versus a transient outage.
        See evaluate_claim_extraction's --check-external-evidence reporting,
        which cross-references 'not_found' against the corpus's own
        is_real_public_company annotation.
        """
        from .sec_company_identity import (
            AMBIGUOUS, FOUND, resolve_company_identity, resolve_selected_identity,
        )
        from .sec_identity import SecUnavailable

        try:
            # A user-selected registrant is the identity; searching the name
            # again would be a second decision (see resolve_selected_identity).
            if selected_cik:
                identity = resolve_selected_identity(selected_cik)
            else:
                identity = resolve_company_identity(company_name)
        except SecUnavailable as unreachable:
            # An unreachable source is a statement about the attempt, never an
            # absence of a registrant -- and never cached, so the next attempt
            # sees recovery rather than a six-hour-old failure.
            return (None, getattr(unreachable, 'reason', 'request_error'))

        if identity.status == FOUND:
            return (identity.cik, None)
        if identity.status == AMBIGUOUS:
            return (None, 'ambiguous')
        return (None, 'not_found')


    def fetch_company_data(self, company_name: str, domain: str = None,
                           selected_cik: str = None) -> Dict:
        """
        Resolves the company to a CIK, then pulls its full XBRL company
        facts payload (all tagged financial figures it has ever filed).

        Records WHY on `last_failure_reason` when it comes back empty, so the
        caller can tell "SEC answered and this company isn't there" from "SEC
        never answered". Returning a bare {} for both made a ten-second
        outage indistinguishable from an absence of evidence about the
        company, which is the distinction the report's grounding depends on.
        """
        self.last_failure_reason = None

        cik, reason = self.resolve_with_diagnostics(company_name, selected_cik=selected_cik)
        if not cik:
            self.last_failure_reason = reason
            return {}

        try:
            response = self.session.get(
                f'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json',
                timeout=15,
            )
            if response.status_code != 200:
                self.last_failure_reason = 'request_error'
                return {}
            payload = response.json()
            payload['_cik'] = cik
            return payload
        except requests.exceptions.Timeout:
            # The company resolved, so this is squarely the attempt failing,
            # not the company being absent.
            logger.error(f"SEC companyfacts timed out for {company_name} (CIK {cik})")
            self.last_failure_reason = 'timeout'
            return {}
        except Exception as e:
            logger.error(f"SEC companyfacts fetch failed for {company_name} (CIK {cik}): {e}")
            self.last_failure_reason = 'request_error'
            return {}

    def _latest_annual_fact(self, data: Dict, tags: List[str]) -> Optional[Dict]:
        """
        Given a companyfacts payload and a list of candidate XBRL concept
        names, returns the single most recent 10-K-form USD fact across
        ALL of them — not just whichever tag is listed first. Filers
        change which concept they tag over time (e.g. most switched from
        the old 'Revenues' to 'RevenueFromContractWithCustomerExcluding...'
        around ASC 606 adoption in 2018), so a tag that merely has *some*
        data isn't necessarily the one with the *current* data; picking
        the first non-empty tag returned several-year-stale figures for
        real companies during live testing.
        """
        facts = (data or {}).get('facts', {}).get('us-gaap', {})
        all_annual = []
        for tag in tags:
            concept = facts.get(tag)
            if not concept:
                continue
            usd_facts = concept.get('units', {}).get('USD', [])
            # A 10-K can also tag a 90-day Q4 that ends on the same day as the
            # year (Apple FY2020). Only a full fiscal year may be chosen, never
            # whichever row happens to be listed first.
            all_annual.extend(f for f in usd_facts if f.get('form') == '10-K' and f.get('val') is not None
                              and _full_year(f))

        if not all_annual:
            return None
        all_annual.sort(key=lambda f: f.get('end', ''), reverse=True)
        return all_annual[0]

    def extract_revenue(self, data: Dict) -> Optional[Tuple[float, str]]:
        fact = self._latest_annual_fact(data, self.REVENUE_TAGS)
        if not fact:
            return None
        return float(fact['val']), '$'

    def extract_currency(self, data: Dict, category: str) -> str:
        # _latest_annual_fact selects the XBRL USD unit, not a formatter's $.
        return 'USD' if category == 'revenue' and self._latest_annual_fact(data, self.REVENUE_TAGS) else ''

    def revenue_filing_date(self, data: Dict) -> str:
        fact = self._latest_annual_fact(data, self.REVENUE_TAGS)
        return (fact.get('filed') or '') if fact else ''

    def extract_employees(self, data: Dict) -> Optional[int]:
        dei = (data or {}).get('facts', {}).get('dei', {})
        concept = dei.get('EntityNumberOfEmployees')
        if not concept:
            return None
        pure_facts = concept.get('units', {}).get('pure', [])
        if not pure_facts:
            return None
        pure_facts.sort(key=lambda f: f.get('end', ''), reverse=True)
        val = pure_facts[0].get('val')
        return int(val) if val is not None else None

    def extract_customers(self, data: Dict) -> Optional[int]:
        return None  # Not a standard XBRL concept — SEC filings rarely disclose this in structured form.

    def extract_funding(self, data: Dict) -> Optional[float]:
        return None  # SEC filers are typically past the "funding raised" framing pitch decks use.

    def extract_growth_rate(self, data: Dict) -> Optional[float]:
        return None

    def extract_period(self, data: Dict) -> Optional[Dict]:
        """
        The revenue figure's structured period: an annual period ending on
        the fact's own end date, labelled with the FILER'S fiscal year.

        `fy` on a fact is the fiscal year of the filing that carried it, so a
        prior year restated in a later 10-K carries the later year (Nike's
        FY2025 also appears with fy 2026). The original filing's label is the
        lowest fy among 10-K rows for exactly that period.
        """
        fact = self._latest_annual_fact(data, self.REVENUE_TAGS)
        if not fact:
            return None
        facts = (data or {}).get('facts', {}).get('us-gaap', {})
        labels = [
            row.get('fy') for tag in self.REVENUE_TAGS
            for row in facts.get(tag, {}).get('units', {}).get('USD', [])
            if row.get('form') == '10-K' and row.get('start') == fact.get('start')
            and row.get('end') == fact.get('end') and isinstance(row.get('fy'), int)
        ]
        return {'kind': 'annual', 'fiscal_year': min(labels) if labels else None,
                'period_end': date.fromisoformat(fact['end'])}

    def extract_time_period(self, data: Dict) -> Optional[str]:
        fact = self._latest_annual_fact(data, self.REVENUE_TAGS)
        if not fact:
            return None
        fy = fact.get('fy')
        end = fact.get('end', '')
        return f"FY{fy} 10-K (period ending {end})" if fy else f"10-K (period ending {end})"


class NewsIntegration(DataSourceIntegration):
    """
    Integration with NewsAPI for recent coverage of the company. Doesn't
    produce a structured numeric datapoint (extracting a reliable dollar
    figure out of free-text headlines needs real NLP, which is out of
    scope) — instead exposes recent headlines as qualitative corroborating
    context for the Claude judgment step in TruthDeltaEngine.
    """

    source_type = 'news'
    source_name = 'News API'

    def __init__(self):
        self.api_key = getattr(settings, 'NEWS_API_KEY', None)
        self.base_url = 'https://newsapi.org/v2'

    def authenticate(self) -> bool:
        if not self.api_key:
            logger.info("No News API key configured — skipping this source.")
            return False
        return True

    def fetch_company_data(self, company_name: str, domain: str = None) -> Dict:
        if not self.api_key:
            return {}

        try:
            response = requests.get(
                f"{self.base_url}/everything",
                params={'q': company_name, 'sortBy': 'publishedAt', 'language': 'en', 'pageSize': 5, 'apiKey': self.api_key},
                timeout=10,
            )
            if response.status_code == 200:
                return response.json()
            return {}
        except Exception as e:
            logger.error(f"News fetch failed for {company_name}: {e}")
            return {}

    def extract_headlines(self, data: Dict) -> List[str]:
        """Recent article titles, for Claude to read as qualitative context — not a claim source itself."""
        articles = (data or {}).get('articles', [])
        return [a['title'] for a in articles if a.get('title')][:5]

    def extract_funding(self, data: Dict) -> Optional[float]:
        return None

    def extract_revenue(self, data: Dict) -> Optional[Tuple[float, str]]:
        return None

    def extract_customers(self, data: Dict) -> Optional[int]:
        return None

    def extract_employees(self, data: Dict) -> Optional[int]:
        return None

    def extract_growth_rate(self, data: Dict) -> Optional[float]:
        return None


class DataSourceManager:
    """Manages all data source integrations"""

    INTEGRATIONS = {
        'crunchbase': CrunchbaseIntegration,
        'sec': SECFilingsIntegration,
        'news': NewsIntegration,
    }

    @classmethod
    def get_integration(cls, source_type: str) -> Optional[DataSourceIntegration]:
        integration_class = cls.INTEGRATIONS.get(source_type)
        if integration_class:
            return integration_class()
        return None

    @classmethod
    def get_all_active(cls) -> List[DataSourceIntegration]:
        active = []
        for source_type, integration_class in cls.INTEGRATIONS.items():
            integration = integration_class()
            if integration.authenticate():
                active.append(integration)
            else:
                logger.info(f"Skipping {source_type} — not configured or unreachable.")
        return active

    @classmethod
    def fetch_company_data(cls, company_name: str, domain: str = None,
                           diagnostics: dict = None, selected_cik: str = None) -> Dict[str, Dict]:
        """
        Fetch company data from all available sources. Returns {source_type: data}.

        When `diagnostics` is given, each source that came back with nothing
        records WHY under its own source_type. That dict is what the report's
        grounding consults to decide whether a missing comparison means the
        source found nothing about this company, or that the source was never
        reached -- two statements that must not be collapsed into one.
        """
        results = {}
        for integration in cls.get_all_active():
            logger.info(f"Fetching {company_name} from {integration.source_name}")
            try:
                if selected_cik and integration.source_type == 'sec':
                    # Only SEC speaks to registrant identity. The argument is
                    # passed only when present, so integrations and doubles
                    # without it behave exactly as before.
                    data = integration.fetch_company_data(company_name, domain, selected_cik=selected_cik)
                else:
                    data = integration.fetch_company_data(company_name, domain)
                if data:
                    results[integration.source_type] = data
                elif diagnostics is not None and integration.last_failure_reason:
                    diagnostics[integration.source_type] = integration.last_failure_reason
            except Exception as e:
                logger.error(f"Error fetching from {integration.source_name}: {e}")
                if diagnostics is not None:
                    # The source raised on the way out. That is the attempt
                    # failing, and recording nothing here would let it read as
                    # an absence of evidence about the company.
                    diagnostics[integration.source_type] = 'request_error'
        return results

    @classmethod
    def create_observed_datapoints(cls, document, company_name: str, domain: str = None,
                                   diagnostics: dict = None) -> List[ObservedDatapoint]:
        """
        Fetch data from all sources and create ObservedDatapoint records.
        Returns the list of created ObservedDatapoint objects.
        """
        created_points = []
        all_data = cls.fetch_company_data(
            company_name, domain, diagnostics=diagnostics,
            selected_cik=getattr(document, 'external_cik', '') or None,
        )

        if not all_data:
            logger.info(f"No external data found for {company_name}")
            return []

        for source_type, data in all_data.items():
            integration = cls.get_integration(source_type)
            if not integration:
                continue

            external_source, _ = ExternalDataSource.objects.get_or_create(
                source_type=source_type,
                defaults={'source_name': integration.source_name, 'is_active': True},
            )
            # This source answered, so its answer REPLACES what it said last
            # time. Rows used to accumulate on every verification run, so a
            # re-verified document carried its SEC revenue twice. Only this
            # source's rows for this document go: a source that did not answer
            # this run is not in this loop and keeps its earlier evidence, and
            # other providers (e.g. the DataForB2B adapter, which replaces its
            # own) are untouched.
            ObservedDatapoint.objects.filter(document=document, source=external_source).delete()
            time_period = integration.extract_time_period(data) or ''
            # The registrant the identity authority chose, carried on the
            # payload by fetch_company_data. Read once, here, and never
            # re-resolved while building a row: a second lookup can return a
            # different registrant, and the row would then be attributed to a
            # company the authority did not choose.
            registrant = str(data.get('_cik') or '')

            origin = origin_for(source_type)

            read_period = getattr(integration, 'extract_period', None)
            structured = (read_period(data) if callable(read_period) else None) or {}

            def store(category, value_numeric, observed_value, unit, credibility):
                # Stored for every declared role but UNAVAILABLE, stamped with
                # that role: storing is not authority. Only a can_establish row
                # ever decides a claim's state (TruthDeltaEngine._build_comparison).
                if not may_store(source_type, category):
                    return
                read_currency = getattr(integration, 'extract_currency', None)
                currency = currency_code(read_currency(data, category)) if callable(read_currency) else ''
                currency = currency or currency_code(unit)
                created_points.append(ObservedDatapoint.objects.create(
                    document=document, category=category, registrant=registrant,
                    observed_value=observed_value, observed_value_numeric=value_numeric, unit=unit,
                    currency=currency,
                    time_period=time_period, source=external_source, source_credibility=credibility,
                    # The structured period describes the revenue fact only; a
                    # headcount from the same payload is not an annual figure.
                    period_kind=structured.get('kind', '') if category == 'revenue' else '',
                    period_fiscal_year=structured.get('fiscal_year') if category == 'revenue' else None,
                    period_end=structured.get('period_end') if category == 'revenue' else None,
                    extraction_method='api', role=capability_for(source_type, category),
                    evidence_origin=origin,
                ))

            revenue_data = integration.extract_revenue(data)
            if revenue_data:
                value, unit = revenue_data
                store('revenue', float(value), str(value), unit, 0.95)

            customers = integration.extract_customers(data)
            if customers:
                store('customers', float(customers), str(customers), 'customers', 0.9)

            employees = integration.extract_employees(data)
            if employees:
                store('employees', float(employees), str(employees), 'headcount', 0.85)

            funding = integration.extract_funding(data)
            if funding:
                store('funding_raised', float(funding), f"${funding:,.0f}", '$', 0.95)

        logger.info(f"Created {len(created_points)} observed datapoints for {company_name}")
        return created_points

    @classmethod
    def fetch_news_headlines(cls, company_name: str) -> List[str]:
        """Best-effort recent headlines for qualitative context — [] if NewsAPI isn't configured."""
        news = NewsIntegration()
        if not news.authenticate():
            return []
        return news.extract_headlines(news.fetch_company_data(company_name))


# Global manager instance
data_source_manager = DataSourceManager()
