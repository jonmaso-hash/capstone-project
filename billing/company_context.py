"""Company-domain context for paid Zelda reports."""
import logging
import re
from urllib.parse import urlsplit

from django.conf import settings
from django.utils import timezone

from zelda_api import companyenrich, coresignal, sec_identity
from zelda_api.entity_verification import _company_core

logger = logging.getLogger(__name__)
DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}', re.I)
TERMS_VERSION = '2027-01-02'
CORESIGNAL_NOTICE_VERSION = '2027-01-02'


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
    return _request(document, data, TERMS_VERSION)


def requested_workforce_snapshot(document, data):
    if not settings.ZELDA_CORESIGNAL_REPORTS_ENABLED or data.get('coresignal_notice') != CORESIGNAL_NOTICE_VERSION:
        return None
    return _request(document, data, CORESIGNAL_NOTICE_VERSION)


def _request(document, data, notice_version):
    domain = public_domain(data.get('company_website'))
    if not domain and not document.external_cik:
        return None
    return {'status': 'requested', 'domain': domain, 'terms': notice_version}


def _report_domain(document, domain):
    if document.external_cik:
        try:
            record = sec_identity.company_record(document.external_cik)
        except sec_identity.SecUnavailable:
            record = {}
        official_domain = public_domain(record.get('website'))
        if official_domain:
            return official_domain, 'Website listed in the SEC company record'
    return domain, 'Website supplied for this report'


def collect_snapshot(document, request):
    if not settings.ZELDA_COMPANYENRICH_REPORTS_ENABLED:
        return request
    snapshot = {'status': 'unavailable', 'terms': request['terms']}
    try:
        domain, source = _report_domain(document, request['domain'])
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


def collect_workforce_snapshot(document, request):
    if not settings.ZELDA_CORESIGNAL_REPORTS_ENABLED:
        return request
    snapshot = {'status': 'unavailable', 'terms': request['terms']}
    try:
        domain, source = _report_domain(document, public_domain(request['domain']))
        if not domain:
            return {**snapshot, 'status': 'no_domain'}
        status, record = coresignal.company_workforce(domain)
    except Exception as error:
        logger.warning('Coresignal report context unavailable (%s)', type(error).__name__)
        return {**request, **snapshot}
    if status == 'unavailable':
        return {**request, **snapshot}
    if status != 'found':
        return {**snapshot, 'status': status}

    record_domain = public_domain(record.get('website_domain'))
    record_website = public_domain(record.get('website'))
    aliases = record.get('company_name_alias')
    names = [record.get('company_name'), record.get('company_legal_name')]
    if isinstance(aliases, list):
        names.extend(aliases)
    company = _company_core(document.source_entity)
    matched_names = {_company_core(name) for name in names if isinstance(name, str)}
    if (
        record.get('is_deleted') == 1
        or (record_domain or record_website) != domain
        or (record_website and record_website != domain)
        or not company
        or company not in matched_names
    ):
        return {**snapshot, 'status': 'no_data'}

    counts = {}
    for field in ('employees_count', 'active_job_postings_count'):
        value = record.get(field)
        if type(value) is int and value >= 0:
            counts[field] = value
    if not counts:
        return {**snapshot, 'status': 'no_data'}
    return {
        **snapshot, 'status': 'found', 'domain': domain, 'domain_source': source,
        'checked_on': timezone.localdate().isoformat(), **counts,
    }


def workforce_report_section(snapshot):
    if not settings.ZELDA_CORESIGNAL_REPORTS_ENABLED or snapshot.get('status') != 'found':
        return None
    lines = [f"Website domain: {snapshot['domain']} ({snapshot['domain_source']})"]
    if 'employees_count' in snapshot:
        lines.append(f"Professional profiles linked to the company: {snapshot['employees_count']:,}")
    if 'active_job_postings_count' in snapshot:
        lines.append(f"Active job postings tracked by Coresignal: {snapshot['active_job_postings_count']:,}")
    lines.append(f"Source: Coresignal Company API · checked {snapshot['checked_on']}.")
    lines.append(
        'Coverage depends on the profiles and postings Coresignal tracks. Treat these figures as workforce '
        'and hiring indicators.'
    )
    return {'title': 'Workforce and hiring signals', 'text': '\n'.join(lines), 'screen_only': True}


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
    return {'title': 'Company profile from CompanyEnrich', 'text': '\n'.join(detail), 'screen_only': True}
