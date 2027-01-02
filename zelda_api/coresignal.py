"""Company-level workforce signals from the Coresignal Company API."""

import hashlib
import logging

import requests
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

ENDPOINT = 'https://api.coresignal.com/cdapi/v2/company_multi_source/enrich'
CACHE_SECONDS = 24 * 60 * 60
FIELDS = (
    'website_domain', 'website', 'company_name', 'company_legal_name',
    'company_name_alias', 'is_deleted', 'employees_count', 'active_job_postings_count',
)


def company_workforce(domain):
    """Return (status, selected company fields) for a validated public domain."""
    key = settings.CORESIGNAL_API_KEY
    if not key:
        return 'unavailable', {}
    digest = hashlib.sha256(domain.encode('ascii')).hexdigest()
    cache_key = f'coresignal-workforce:v1:{digest}'
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        response = requests.get(
            ENDPOINT,
            params={'website': domain, 'bundle': 'company_intelligence', 'fields': FIELDS},
            headers={'apikey': key, 'Accept': 'application/json'},
            timeout=(2, 4),
            allow_redirects=False,
        )
        if response.status_code == 404:
            result = ('no_data', {})
        elif response.status_code == 200:
            record = response.json()
            if not isinstance(record, dict) or not record:
                return 'unavailable', {}
            result = ('found', {field: record[field] for field in FIELDS if field in record})
        else:
            logger.warning('Coresignal workforce lookup returned HTTP %s', response.status_code)
            return 'unavailable', {}
    except (requests.RequestException, ValueError) as exc:
        logger.warning('Coresignal workforce lookup unavailable (%s)', type(exc).__name__)
        return 'unavailable', {}

    cache.set(cache_key, result, CACHE_SECONDS)
    return result
