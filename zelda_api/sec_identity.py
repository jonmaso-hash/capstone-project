# zelda_api/sec_identity.py
"""
SEC EDGAR and Form D evidence for Entity Integrity.

A company's name is looked up with no form-type filter. The older Truth Delta
resolver (truth_delta_sources.SECFilingsIntegration) searches only 10-K filers,
which misses a private company whose only filing is a Form D -- the notice
most startups raising a private round file. The lookup has two steps:

1. EDGAR company search, with the exact name and then without its legal
   suffix. When exactly one company matches, EDGAR returns its record with the
   real name. When several match, it garbles their names, so step 1 can't
   choose between them.
2. EDGAR full-text search, which keeps filer names intact. On its own it
   misses widely mentioned companies: a search for "Apple" returns other
   companies' filings that mention Apple, which is why step 1 comes first.

When exactly one filer's name matches (legal suffixes like Inc. and LLC
ignored), its company record and Form D filings add rows through the same
`add` function the website checks use:

- sec_filer          Matches / Not found / Couldn't check (shared name, SEC down)
- sec_incorporation  Public record: entity type, jurisdiction, year formed
- sec_person         Matches / Not found against the Form D's related persons
- sec_founding_year  Matches / Doesn't match against the year formed
- sec_offering       Public record, one per financing event (sec_financing.py)
- sec_capital_raised Public record: the fundraising total beside the profile's claim
- sec_revenue        the newest Form D revenue bracket, or a 10-K filer's revenue

Filings also carry street addresses and phone numbers; nothing here reads them.
Every request declares Interlink's user agent, has a timeout, and waits at
least MIN_INTERVAL_SECONDS after the previous one, per SEC's fair-access policy
(at most 10 requests a second). Form D XML is parsed with entity resolution,
DTD loading and network access all off.
"""
import logging
import re
import threading
import time
from dataclasses import dataclass, field

import requests
from lxml import etree

from . import sec_financing

logger = logging.getLogger(__name__)

COMPANY_SEARCH_URL = 'https://www.sec.gov/cgi-bin/browse-edgar'
SEARCH_URL = 'https://efts.sec.gov/LATEST/search-index'
COMPANY_RECORD_URL = 'https://data.sec.gov/submissions/CIK{cik}.json'
COMPANY_FACTS_URL = 'https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json'
FILING_FOLDER_URL = 'https://www.sec.gov/Archives/edgar/data/{cik_number}/{accession_digits}/'
COMPANY_PAGE_URL = 'https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}'
# Row reasons for a completed EDGAR search that found no filing of the kind a check needs.
NO_FORM_D_FOUND = 'no_form_d_found'
NO_SEC_FILING_FOUND = 'no_sec_filing_found'
USER_AGENT = 'Interlink Foundry Entity Integrity (contact: admin@interlinkfoundry.com)'
TIMEOUT_SECONDS = 10
MIN_INTERVAL_SECONDS = 0.12
MAX_FILING_BYTES = 2 * 1024 * 1024
FORM_D_TYPES = {'D', 'D/A'}
ANNUAL_REPORT_TYPES = {'10-K'}
# Each Form D is its own request; a company with a long filing history is read from its newest filings,
# then from the earlier filings their amendment chains point back to, up to MAX_FORM_D_FETCHES in all.
MAX_FORM_D_FILINGS = 20
MAX_FORM_D_FETCHES = 40

UNREACHABLE = "SEC EDGAR couldn't be reached."

_request_lock = threading.Lock()
_last_request_at = 0.0

_DISPLAY_NAME_CIK = re.compile(r'\s*\(CIK\s*\d+\)\s*$', re.IGNORECASE)
_TRAILING_LEGAL_SUFFIX = re.compile(
    r'[\s,]+(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|plc|lp|llp|pllc)\.?\s*$',
    re.IGNORECASE,
)
_XML_PARSER = etree.XMLParser(
    resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False, remove_comments=True,
)

# Form D Item 9, in the form's order.
_SECURITY_TYPES = [
    ('isEquityType', 'Equity'),
    ('isDebtType', 'Debt'),
    ('isOptionToAcquireType', 'Option, warrant or other right to acquire another security'),
    ('isSecurityToBeAcquiredType', 'Security to be acquired upon exercise of an option, warrant or other right'),
    ('isPooledInvestmentFundType', 'Pooled investment fund interests'),
    ('isTenantInCommonType', 'Tenant-in-common securities'),
    ('isMineralPropertyType', 'Mineral property securities'),
    ('isOtherType', 'Other'),
]


class SecUnavailable(Exception):
    """
    SEC couldn't answer usefully. The message is safe to show a user.

    `reason` distinguishes a slow source from a broken one -- 'timeout' or
    'request_error'. Both are transient and both surface as
    `source_unavailable`, so the difference is invisible to a reader; it
    matters operationally, and collapsing it would lose the diagnostic #98
    was written to preserve.
    """

    def __init__(self, message, reason='request_error'):
        super().__init__(message)
        self.reason = reason


@dataclass
class FilerLookup:
    status: str  # 'found' | 'not_found' | 'ambiguous'
    cik: str = None
    name: str = None


@dataclass
class FormD:
    entity_name: str = None
    entity_type: str = None
    jurisdiction: str = None
    year_of_incorporation: int = None
    over_five_years: bool = False
    people: list = field(default_factory=list)  # [(first + last name, [relationships])]
    # The offering, as this filing states it.
    is_amendment: bool = False
    previous_accession: str = None
    date_of_first_sale: str = None
    total_offering_amount: int = None
    offering_amount_indefinite: bool = False
    total_amount_sold: int = None
    sales_clarification: str = None
    investor_count: int = None
    security_types: list = field(default_factory=list)
    is_business_combination: bool = False
    industry_group: str = None
    fund_type: str = None
    revenue_range: str = None
    net_asset_value_range: str = None


def _get(url, params=None):
    global _last_request_at
    with _request_lock:
        wait = _last_request_at + MIN_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request_at = time.monotonic()
    try:
        response = requests.get(url, params=params, headers={'User-Agent': USER_AGENT}, timeout=TIMEOUT_SECONDS)
    except requests.exceptions.Timeout as error:
        logger.warning(f"SEC request timed out for {url}: {error}")
        raise SecUnavailable(UNREACHABLE, reason='timeout')
    except requests.exceptions.RequestException as error:
        logger.warning(f"SEC request failed for {url}: {error}")
        raise SecUnavailable(UNREACHABLE, reason='request_error')
    if response.status_code != 200:
        logger.warning(f"SEC request to {url} answered {response.status_code}")
        raise SecUnavailable(UNREACHABLE)
    return response


def _json(response):
    try:
        return response.json()
    except ValueError:
        raise SecUnavailable(UNREACHABLE)


def _search_phrase(company_name):
    phrase = (company_name or '').replace('"', ' ').strip()
    while True:
        shorter = _TRAILING_LEGAL_SUFFIX.sub('', phrase).strip()
        if shorter == phrase or not shorter:
            return phrase
        phrase = shorter


def _single_company(name):
    """EDGAR company search: (cik, conformed name) when exactly one company comes back, otherwise None."""
    response = _get(COMPANY_SEARCH_URL, params={
        'action': 'getcompany', 'company': name, 'owner': 'include', 'count': '10', 'output': 'atom',
    })
    try:
        root = etree.fromstring(response.content, parser=_XML_PARSER)
    except (etree.XMLSyntaxError, ValueError):
        return None
    # One company: a top-level company-info. Several: entries, whose names EDGAR garbles.
    info = root.find('{*}company-info')
    if info is None:
        return None
    cik = (info.findtext('{*}cik') or '').strip()
    conformed_name = (info.findtext('{*}conformed-name') or '').strip()
    return (cik.zfill(10), conformed_name) if cik and conformed_name else None


def find_sec_filer(company_name, selected_cik=None):
    """
    The one EDGAR registrant that is this company, or why there isn't one.

    Delegates to sec_company_identity, which is the single place a name
    becomes a registrant. Before this, Entity Integrity resolved names
    independently of Truth Delta and the two disagreed live on 2026-09-26 --
    0000887557 against 0000829224, both named "STARBUCKS CORP", findings from
    each shown as facts about one company.

    The shell won because its FORMER name matched the search string exactly
    while the operating company's conformed name abbreviates. No name rule
    could have caught that; what separates them is that one files periodic
    reports and the other has not filed anything since 2014.

    Resolution does not require periodic filings: a private company that has
    filed only a Form D is its own registrant, and Entity Integrity's Form D
    pathway depends on finding it. Whether that registrant can support a
    revenue figure is a separate question the identity answers separately.

    `selected_cik` is a registrant the user already chose; it is used as the
    identity and the name is never searched (see resolve_selected_identity).
    """
    from .sec_company_identity import (
        AMBIGUOUS, FOUND, resolve_company_identity, resolve_selected_identity,
    )

    if selected_cik:
        identity = resolve_selected_identity(selected_cik)
    else:
        identity = resolve_company_identity(company_name)
    if identity.status == FOUND:
        return FilerLookup('found', cik=identity.cik, name=identity.name)
    if identity.status == AMBIGUOUS:
        return FilerLookup('ambiguous')
    return FilerLookup('not_found')


def company_record(cik):
    return _json(_get(COMPANY_RECORD_URL.format(cik=str(cik).zfill(10))))


def company_facts(cik):
    return _json(_get(COMPANY_FACTS_URL.format(cik=str(cik).zfill(10))))


def _recent_filings(record):
    recent = ((record or {}).get('filings') or {}).get('recent') or {}
    return zip(recent.get('accessionNumber') or [], recent.get('filingDate') or [], recent.get('form') or [])


def form_d_filings(record):
    """Every Form D and amendment in the company record's recent filings, newest first."""
    filings = [{'accession': accession, 'filing_date': filing_date, 'form': form}
               for accession, filing_date, form in _recent_filings(record) if form in FORM_D_TYPES]
    filings.sort(key=lambda filing: (filing['filing_date'], filing['accession']), reverse=True)
    return filings


def files_annual_reports(record):
    return any(form in ANNUAL_REPORT_TYPES for _accession, _date, form in _recent_filings(record))


def latest_form_d(record):
    """{'accession', 'filing_date'} for the newest Form D or amendment, or None."""
    filings = form_d_filings(record)
    return {'accession': filings[0]['accession'], 'filing_date': filings[0]['filing_date']} if filings else None


def _filing_folder(cik, accession):
    return FILING_FOLDER_URL.format(cik_number=int(cik), accession_digits=accession.replace('-', ''))


def filing_index_url(cik, accession):
    return f'{_filing_folder(cik, accession)}{accession}-index.htm'


def fetch_form_d(cik, accession):
    response = _get(f'{_filing_folder(cik, accession)}primary_doc.xml')
    if len(response.text or '') > MAX_FILING_BYTES:
        raise SecUnavailable("The Form D filing couldn't be read.")
    return parse_form_d(response.text)


def _whole_dollars(value):
    return int(value) if value and re.fullmatch(r'\d+', value) else None


def parse_form_d(xml_text):
    try:
        data = xml_text.encode('utf-8') if isinstance(xml_text, str) else xml_text
        root = etree.fromstring(data, parser=_XML_PARSER)
    except (etree.XMLSyntaxError, ValueError):
        raise SecUnavailable("The Form D filing couldn't be read.")

    def text(parent, path):
        node = parent.find(path) if parent is not None else None
        value = node.text if node is not None else None
        return value.strip() if isinstance(value, str) and value.strip() else None

    def is_true(parent, path):
        return (text(parent, path) or '').lower() == 'true'

    issuer = root.find('{*}primaryIssuer')
    year_block = issuer.find('{*}yearOfInc') if issuer is not None else None
    year_text = text(year_block, '{*}value')

    people = []
    for info in root.iterfind('{*}relatedPersonsList/{*}relatedPersonInfo'):
        name = ' '.join(part for part in (
            text(info, '{*}relatedPersonName/{*}firstName'), text(info, '{*}relatedPersonName/{*}lastName'),
        ) if part)
        if not name:
            continue
        roles = [role.text.strip() for role in info.iterfind('{*}relatedPersonRelationshipList/{*}relationship')
                 if isinstance(role.text, str) and role.text.strip()]
        people.append((name, roles))

    offering = root.find('{*}offeringData')
    securities = offering.find('{*}typesOfSecuritiesOffered') if offering is not None else None
    security_types = []
    for tag, label in _SECURITY_TYPES:
        if is_true(securities, f'{{*}}{tag}'):
            description = text(securities, '{*}descriptionOfOtherType') if tag == 'isOtherType' else None
            security_types.append(f'{label}: {description}' if description else label)
    offering_amount = text(offering, '{*}offeringSalesAmounts/{*}totalOfferingAmount')

    return FormD(
        entity_name=text(issuer, '{*}entityName'),
        entity_type=text(issuer, '{*}entityType'),
        jurisdiction=text(issuer, '{*}jurisdictionOfInc'),
        year_of_incorporation=int(year_text) if year_text and year_text.isdigit() else None,
        over_five_years=(text(year_block, '{*}overFiveYears') or '').lower() == 'true',
        people=people,
        is_amendment=is_true(offering, '{*}typeOfFiling/{*}newOrAmendment/{*}isAmendment'),
        previous_accession=text(offering, '{*}typeOfFiling/{*}newOrAmendment/{*}previousAccessionNumber'),
        date_of_first_sale=text(offering, '{*}typeOfFiling/{*}dateOfFirstSale/{*}value'),
        total_offering_amount=_whole_dollars(offering_amount),
        offering_amount_indefinite=(offering_amount or '').lower() == 'indefinite',
        total_amount_sold=_whole_dollars(text(offering, '{*}offeringSalesAmounts/{*}totalAmountSold')),
        sales_clarification=text(offering, '{*}offeringSalesAmounts/{*}clarificationOfResponse'),
        investor_count=_whole_dollars(text(offering, '{*}investors/{*}totalNumberAlreadyInvested')),
        security_types=security_types,
        is_business_combination=is_true(
            offering, '{*}businessCombinationTransaction/{*}isBusinessCombinationTransaction'),
        industry_group=text(offering, '{*}industryGroup/{*}industryGroupType'),
        fund_type=text(offering, '{*}industryGroup/{*}investmentFundInfo/{*}investmentFundType'),
        revenue_range=text(offering, '{*}issuerSize/{*}revenueRange'),
        net_asset_value_range=text(offering, '{*}issuerSize/{*}aggregateNetAssetValueRange'),
    )


def sec_findings(add, *, company_name, company_claim, person_name, person_claim, claimed_year, founding_claim,
                 capital_claim='Prior capital raised: not on the profile', revenue_claim='Revenue: not on the profile',
                 revenue_amount=None, revenue_is_annual=False, selected_cik=None):
    """Adds the SEC rows for one business through entity_verification.collect_findings's `add`."""
    from .entity_verification import _company_core, _normalize
    from .entity_verification_models import EntityVerificationReport as R

    # A selected CIK is not searched by name, so a short name cannot weaken it.
    if not selected_cik and len(_company_core(company_name)) < 3:
        add('sec_filer', company_claim, 'SEC EDGAR',
            'The company name is too short to search SEC filings reliably.', R.NOT_APPLICABLE)
        return
    try:
        filer = find_sec_filer(company_name, selected_cik=selected_cik)
    except SecUnavailable as error:
        add('sec_filer', company_claim, 'SEC EDGAR', str(error), R.COULDNT_CHECK, reason=R.SOURCE_UNAVAILABLE)
        return
    if filer.status == 'not_found':
        add('sec_filer', company_claim, 'SEC EDGAR',
            'No SEC filer with this name was found on EDGAR. Most private companies never file with the SEC.',
            R.NOT_FOUND)
        return
    if filer.status == 'ambiguous':
        add('sec_filer', company_claim, 'SEC EDGAR',
            'More than one SEC filer uses this name, so none was chosen.', R.COULDNT_CHECK)
        return

    company_url = COMPANY_PAGE_URL.format(cik=filer.cik)
    add('sec_filer', company_claim, 'SEC EDGAR', f'SEC lists {filer.name} (CIK {filer.cik}).', R.MATCHES, company_url)

    incorporation_claim = 'Incorporation: not on the profile'
    try:
        record = company_record(filer.cik)
        filings = form_d_filings(record)
        latest = filings[0] if filings else None
        form_d = fetch_form_d(filer.cik, latest['accession']) if latest else None
    except SecUnavailable as error:
        add('sec_incorporation', incorporation_claim, 'SEC EDGAR', str(error), R.COULDNT_CHECK, company_url,
            reason=R.SOURCE_UNAVAILABLE)
        return
    filing_url = filing_index_url(filer.cik, latest['accession']) if latest else company_url

    # Incorporation, as the filings state it.
    if form_d and (form_d.jurisdiction or form_d.year_of_incorporation or form_d.over_five_years):
        where = f' in {form_d.jurisdiction.title()}' if form_d.jurisdiction else ''
        if form_d.year_of_incorporation:
            when = f', {form_d.year_of_incorporation}'
        elif form_d.over_five_years:
            when = ', more than five years before the filing'
        else:
            when = ''
        add('sec_incorporation', incorporation_claim, 'SEC Form D',
            f"{form_d.entity_type or 'The company'} formed{where}{when} (Form D filed {latest['filing_date']}).",
            R.PUBLIC_RECORD, filing_url)
    elif record.get('stateOfIncorporation'):
        add('sec_incorporation', incorporation_claim, 'SEC company record',
            f"Incorporated in {record['stateOfIncorporation']}, according to the SEC company record.",
            R.PUBLIC_RECORD, company_url)

    # The founder or owner, against the people the Form D names.
    person = _normalize(person_name)
    if not form_d:
        # A completed search that found no Form D: the row cites the search, not a Form D.
        add('sec_person', person_claim, 'SEC EDGAR filing search',
            "EDGAR search completed: no Form D was found in this company's recent SEC filings, so there is no "
            "list of its people to compare.",
            R.NOT_APPLICABLE, company_url, reason=NO_FORM_D_FOUND)
    elif len(person.split()) < 2:
        add('sec_person', person_claim, 'SEC Form D',
            'A full name is needed to compare with the people on the Form D.', R.NOT_APPLICABLE, filing_url)
    else:
        listed = next((roles for name, roles in form_d.people if _normalize(name) == person), None)
        if listed is not None:
            add('sec_person', person_claim, 'SEC Form D',
                f"Listed on the Form D as {', '.join(listed) or 'a related person'}.", R.MATCHES, filing_url)
        elif form_d.people:
            named = '; '.join(f"{name} ({', '.join(roles)})" if roles else name for name, roles in form_d.people)
            add('sec_person', person_claim, 'SEC Form D',
                f'Not among the people the Form D lists: {named}.', R.NOT_FOUND, filing_url)
        else:
            add('sec_person', person_claim, 'SEC Form D',
                'The Form D lists no related persons.', R.NOT_FOUND, filing_url)

    # The claimed founding year, against the year the Form D says the company was formed.
    if form_d and form_d.year_of_incorporation and claimed_year:
        year = form_d.year_of_incorporation
        gap = year - claimed_year
        if abs(gap) <= 1:
            add('sec_founding_year', founding_claim, 'SEC Form D',
                f'The Form D gives {year} as the year the company was formed, in line with the claimed founding year.',
                R.MATCHES, filing_url)
        elif gap > 0:
            add('sec_founding_year', founding_claim, 'SEC Form D',
                f'The Form D gives {year} as the year the company was formed, {gap} years after the claimed founding year. '
                'A business can operate before it incorporates, so this is worth asking about.',
                R.DOESNT_MATCH, filing_url)
        else:
            add('sec_founding_year', founding_claim, 'SEC Form D',
                f'The Form D gives {year} as the year the company was formed, {-gap} years before the claimed founding year.',
                R.DOESNT_MATCH, filing_url)

    # Financing history: every recent Form D, grouped into financing events.
    if not form_d:
        add('sec_capital_raised', capital_claim, 'SEC EDGAR filing search',
            "EDGAR search completed: no Form D was found in this company's recent SEC filings, so there is no "
            "offering to compare.",
            R.NOT_APPLICABLE, company_url, reason=NO_FORM_D_FOUND)
    else:
        by_accession = {filing['accession']: filing for filing in filings}
        parsed = {latest['accession']: (latest['accession'], latest['filing_date'], form_d)}

        def read(accession):
            filing = by_accession[accession]
            parsed[accession] = (accession, filing['filing_date'], fetch_form_d(filer.cik, accession))
            return parsed[accession][2]

        try:
            for filing in filings[1:MAX_FORM_D_FILINGS]:
                read(filing['accession'])
            # An amendment near the limit can point past it; follow those links so its chain stays whole.
            pending = [entry[2].previous_accession for entry in list(parsed.values())]
            while pending and len(parsed) < MAX_FORM_D_FETCHES:
                accession = pending.pop(0)
                if accession in by_accession and accession not in parsed:
                    pending.append(read(accession).previous_accession)
        except SecUnavailable as error:
            add('sec_capital_raised', capital_claim, 'SEC Form D', str(error), R.COULDNT_CHECK, company_url,
                reason=R.SOURCE_UNAVAILABLE)
        else:
            sec_financing.add_capital_rows(
                add, sec_financing.financing_events(list(parsed.values())), capital_claim=capital_claim,
                filing_url=lambda accession: filing_index_url(filer.cik, accession), company_url=company_url,
                reviewed_limit=MAX_FORM_D_FILINGS if len(filings) > MAX_FORM_D_FILINGS else None,
            )

    # Revenue, strongest evidence first: a 10-K filer's reported revenue, then the newest Form D's bracket.
    annual_revenue = None
    if files_annual_reports(record):
        try:
            annual_revenue = sec_financing.annual_report_revenue(company_facts(filer.cik))
        except SecUnavailable as error:
            # Annual report data SEC didn't return isn't replaced by a weaker Form D bracket.
            add('sec_revenue', revenue_claim, 'SEC 10-K', str(error), R.COULDNT_CHECK, company_url,
                reason=R.SOURCE_UNAVAILABLE)
            return
    if annual_revenue:
        # Cite the specific 10-K that reported the figure; the company page only when its accession is unknown.
        accession = annual_revenue[2] if len(annual_revenue) > 2 else ''
        sec_financing.add_annual_report_revenue_row(
            add, annual_revenue, revenue_claim=revenue_claim,
            source_url=filing_index_url(filer.cik, accession) if accession else company_url)
    elif form_d:
        sec_financing.add_form_d_revenue_row(
            add, form_d=form_d, filing_date=latest['filing_date'], revenue_claim=revenue_claim,
            revenue_amount=revenue_amount, revenue_is_annual=revenue_is_annual, source_url=filing_url,
        )
    elif files_annual_reports(record):
        add('sec_revenue', revenue_claim, 'SEC 10-K',
            "The company's SEC annual report data has no revenue figure.", R.NOT_APPLICABLE, company_url)
    else:
        add('sec_revenue', revenue_claim, 'SEC EDGAR filing search',
            "EDGAR search completed: no Form D or annual report was found in this company's recent SEC filings, "
            "so there is no revenue figure to compare.", R.NOT_APPLICABLE, company_url, reason=NO_SEC_FILING_FOUND)
