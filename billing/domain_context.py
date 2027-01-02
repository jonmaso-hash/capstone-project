"""Order-scoped, registry-sourced website evidence shared by Zelda reports."""
import logging
import re

from django.conf import settings

from zelda_api import rdap, sec_identity

from .company_context import public_domain

logger = logging.getLogger(__name__)
SECTION_TITLE = 'Digital Presence & Domain Integrity'
WEBSITE_LINE = re.compile(r'^\s*(?:official\s+|company\s+)?website\s*[:–—-]\s*(\S+)\s*$', re.I | re.M)


def requested_snapshot(document, data):
    if not settings.ZELDA_RDAP_ENABLED:
        return None
    domain = public_domain(data.get('company_website'))
    source = 'Website supplied for this report'
    if not domain:
        stated = {parsed for match in WEBSITE_LINE.finditer(document.raw_text_full or '')
                  if (parsed := public_domain(match[1]))}
        if len(stated) == 1:
            domain, source = stated.pop(), 'Website named in the submitted document'
    if not domain and not document.external_cik:
        return None
    return {'status': 'requested', 'website': domain, 'website_source': source}


def collect_snapshot(document, request):
    if not settings.ZELDA_RDAP_ENABLED:
        return request
    website, source = request['website'], request['website_source']
    try:
        if document.external_cik:
            try:
                record = sec_identity.company_record(document.external_cik)
            except sec_identity.SecUnavailable:
                record = {}
            official = public_domain(record.get('website'))
            if official:
                website, source = official, 'Website listed in the SEC company record'
        if not website:
            return {'status': 'no_domain'}
        domain, error = rdap.registrable_domain(website)
        if error:
            return {'status': 'no_domain', 'reason': error}
        record = rdap.lookup_registration(domain)
    except Exception as error:
        logger.warning('Zelda RDAP context unavailable (%s)', type(error).__name__)
        return {'status': 'unavailable'}
    if record is None:
        return {'status': 'unavailable', 'domain': domain}

    details = rdap.registration_details(record)
    if {'client hold', 'server hold', 'pending delete', 'redemption period'}.intersection(record.statuses):
        details.append('The registry status warrants a check on domain continuity')
    if record.expires and record.retrieved_at:
        remaining = (record.expires - record.retrieved_at.date()).days
        if 0 <= remaining <= 30:
            details.append(f'The registry showed expiry within {remaining} days when checked')
        elif remaining < 0:
            details.append('The registry listed an expiry date that had already passed when checked')
    return {
        'status': 'found', 'domain': record.domain, 'website_source': source,
        'registered': record.registered.isoformat() if record.registered else '',
        'retrieved_at': record.retrieved_at.isoformat() if record.retrieved_at else '',
        'source_url': record.source_url, 'details': details,
        'events': [[label, value.isoformat()] for label, value in record.history],
    }


def _same_domain(value, domain):
    host = public_domain(value)
    return host == domain or host.endswith(f'.{domain}')


def _cross_references(order, domain):
    context = order.public_web_context
    notes = []
    if any(_same_domain(item.get('url'), domain) for item in context.get('sources', [])):
        notes.append('A Firecrawl source in this report points to this domain.')
    if order.entity_report_id and any(
        row.get('check') == 'business_registration' and row.get('result') == order.entity_report.PUBLIC_RECORD
        for row in order.entity_report.findings
    ):
        notes.append('This order also contains a state registration finding retrieved through Filed.dev.')
    return notes


def report_evidence(order, history, *, include_companyenrich=False):
    snapshot = order.public_web_context.get('rdap', {})
    domain = snapshot.get('domain')
    if snapshot.get('status') == 'unavailable' and domain:
        return ({
            'title': SECTION_TITLE,
            'text': f'An authoritative RDAP record for {domain} could not be included in this report.',
        }, [])
    if snapshot.get('status') != 'found':
        return None, []

    lines = [f"Business domain: {domain} ({snapshot['website_source']})"]
    registered = snapshot.get('registered')
    if registered:
        lines.append(f'Domain registered: {registered}')
        claimed = {str(value)[:4] for label, value, *_source in history
                   if label.startswith('Founded') and re.fullmatch(r'[0-9]{4}', str(value)[:4])}
        if len(claimed) == 1:
            founding = int(claimed.pop())
            lines.append(f'Founding year stated in the evidence: {founding}')
            gap = int(registered[:4]) - founding
            if gap >= 2:
                lines.append(f'The registry date is {gap} calendar years after the stated founding year. '
                             'A business can adopt a domain after it starts. Corroborate its history separately.')
    lines.extend(snapshot['details'])
    lines.extend(_cross_references(order, domain))
    company = order.public_web_context.get('companyenrich', {})
    lines.append('The registry describes the domain. Business ownership requires separate evidence.')
    section = {
        'title': SECTION_TITLE, 'text': '\n'.join(lines),
        'sources': [{'url': snapshot['source_url'], 'title': 'Authoritative RDAP registry record',
                     'publisher': 'Domain registry'}],
    }
    if include_companyenrich and company.get('status') == 'found' and _same_domain(company.get('domain'), domain):
        section['screen_note'] = 'The CompanyEnrich profile in this report also references this domain.'
    milestones = [(label, when, 'Domain registration') for label, when in snapshot['events']]
    return section, milestones
