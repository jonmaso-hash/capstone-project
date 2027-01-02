"""Company-domain context for paid Zelda reports."""
import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from zelda_api import companyenrich, sec_identity

logger = logging.getLogger(__name__)
DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}', re.I)
TERMS_VERSION = '2027-01-02'


def public_domain(value):
    """Keep a public DNS host and discard private URLs, paths, and parameters."""
    if not isinstance(value, str):
        return ''
    value = value.strip()
    if not value or len(value) > 1000 or any(char.isspace() or char == '\\' for char in value):
        return ''
    try:
        parts = urlsplit(value if '://' in value else f'https://{value}')
        host = (parts.hostname or '').removeprefix('www.').rstrip('.')
        if (parts.scheme not in ('http', 'https') or parts.username is not None or parts.port is not None
                or not DOMAIN.fullmatch(host) or len(host) > 253
                or host.endswith(('.local', '.localhost', '.internal', '.test', '.invalid', '.onion'))):
            return ''
    except ValueError:
        return ''
    return host


def requested_snapshot(document, data):
    if not settings.ZELDA_COMPANYENRICH_REPORTS_ENABLED or data.get('companyenrich_terms') != TERMS_VERSION:
        return None
    domain = public_domain(data.get('company_website'))
    if not domain and not document.external_cik:
        return None
    return {'status': 'requested', 'domain': domain, 'terms': TERMS_VERSION}


def collect_snapshot(document, request):
    if not settings.ZELDA_COMPANYENRICH_REPORTS_ENABLED:
        return request
    domain = request['domain']
    source = 'Website supplied for this report'
    snapshot = {'status': 'unavailable', 'terms': request['terms']}
    try:
        if document.external_cik:
            try:
                record = sec_identity.company_record(document.external_cik)
            except sec_identity.SecUnavailable:
                record = {}
            official_domain = public_domain(record.get('website'))
            if official_domain:
                domain, source = official_domain, 'Website listed in the SEC company record'
        if not domain:
            return {**snapshot, 'status': 'no_domain'}
        footprint = companyenrich.company_footprint(domain)
    except Exception as error:
        # Commercial enrichment is supplemental and must never fail a paid report.
        logger.warning('CompanyEnrich report context unavailable (%s)', type(error).__name__)
        return snapshot
    if not footprint:
        return {**snapshot, 'status': 'no_data'}

    footprint_domain = public_domain(footprint.get('domain'))
    website_domain = public_domain(footprint.get('website'))
    if (footprint_domain or website_domain) != domain or (website_domain and website_domain != domain):
        return {**snapshot, 'status': 'no_data'}

    checked_on = timezone.localdate()
    found = {
        **snapshot, 'status': 'found', 'domain': domain, 'domain_source': source, 'checked_on': checked_on.isoformat(),
    }
    industry = footprint.get('industry')
    if isinstance(industry, str) and industry.strip():
        found['industry'] = ' '.join(industry.split())[:160]
    year = str(footprint.get('founded_year', ''))
    if re.fullmatch(r'[0-9]{4}', year) and 1000 <= int(year) <= checked_on.year:
        found['founded_year'] = year
    return found


def report_section(snapshot):
    if not settings.ZELDA_COMPANYENRICH_REPORTS_ENABLED or snapshot.get('status') != 'found':
        return None
    detail = [
        f"Website domain: {snapshot['domain']} ({snapshot['domain_source']})",
    ]
    for key, label in (('industry', 'Industry'), ('founded_year', 'Reported founding year')):
        if snapshot.get(key):
            detail.append(f"{label}: {snapshot[key]}")
    detail.append(
        'Source: CompanyEnrich, ' + snapshot['checked_on'] +
        '. These commercial data support company research. Use them for internal business purposes.'
    )
    return {'title': 'Company profile from CompanyEnrich', 'text': '\n'.join(detail), 'companyenrich': True}
