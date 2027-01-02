"""Public web leads for Zelda reports. A search hit has no verification authority."""
import logging
import re
from urllib.parse import urlsplit, urlunsplit

import requests
from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

SEARCH_URL = 'https://api.firecrawl.dev/v2/search'
RESULT_LIMIT = 5
SOURCE_LIMIT = 3
DOMAIN = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}', re.I)


def _words(value):
    return ' '.join(re.findall(r'[^\W_]+', value.casefold()))


def _source_url(value):
    if (not isinstance(value, str) or len(value) > 1500
            or any(char.isspace() or ord(char) < 32 or char == '\\' for char in value)):
        return ''
    try:
        parts = urlsplit(value)
        host = parts.hostname or ''
        if (parts.scheme not in ('http', 'https') or not DOMAIN.fullmatch(host)
                or parts.username is not None or parts.port is not None
                or host.endswith(('.localhost', '.local', '.internal', '.test', '.invalid'))):
            return ''
    except ValueError:
        return ''
    return urlunsplit((parts.scheme, host, parts.path or '/', parts.query, ''))


def _text(value, limit):
    return ' '.join(value.split())[:limit] if isinstance(value, str) else ''


def search_company(company):
    """Send the chosen public name only, and retain a small set of publisher links."""
    checked_at = timezone.now().isoformat()
    snapshot = {'provider': 'Firecrawl', 'checked_at': checked_at, 'status': 'unavailable'}
    key = settings.FIRECRAWL_API_KEY
    if not key:
        return snapshot

    # Quoting literal words prevents a name from adding search operators.
    # A bare email, URL, or numeric identifier is not a company search.
    name = _words(company)
    if not name or len(name) < 3 or not any(char.isalpha() for char in name) or '@' in company or '://' in company:
        return {**snapshot, 'status': 'no_results'}

    try:
        response = requests.post(
            SEARCH_URL,
            headers={'Authorization': f'Bearer {key}'},
            json={'query': f'"{name}"', 'limit': RESULT_LIMIT, 'sources': ['web'], 'timeout': 8000},
            timeout=(3, 10),
            allow_redirects=False,
        )
        if response.status_code != 200:
            logger.warning('Firecrawl search returned HTTP %s', response.status_code)
            return snapshot
        payload = response.json()
    except (requests.RequestException, ValueError) as error:
        logger.warning('Firecrawl search unavailable (%s)', type(error).__name__)
        return snapshot

    data = payload.get('data') if isinstance(payload, dict) and payload.get('success') is True else None
    results = data.get('web', []) if isinstance(data, dict) else None
    if not isinstance(results, list):
        logger.warning('Firecrawl search returned an unexpected response')
        return snapshot

    sources = []
    seen = set()
    for result in results[:RESULT_LIMIT]:
        if not isinstance(result, dict):
            continue
        url = _source_url(result.get('url'))
        title = _text(result.get('title'), 180)
        snippet = _text(result.get('description'), 240)
        if not url or url in seen or not title:
            continue
        if not any(f' {name} ' in f' {_words(text)} ' for text in (title, snippet)):
            continue
        seen.add(url)
        sources.append({'url': url, 'title': title, 'snippet': snippet, 'publisher': urlsplit(url).hostname})
        if len(sources) == SOURCE_LIMIT:
            break

    return {**snapshot, 'status': 'found' if sources else 'no_results', 'sources': sources}


def report_section(snapshot):
    status = snapshot.get('status')
    if status == 'found':
        text = 'Firecrawl found these pages by company name. Review the publisher and company identity before relying on a match.'
    elif status == 'no_results':
        text = 'The public web search returned no suitable links for this company name.'
    elif status == 'unavailable':
        text = 'The public web search could not be completed when this report was generated.'
    else:
        return None
    return {
        'title': 'Public web context', 'text': text, 'sources': snapshot.get('sources', []),
        'searched_on': (snapshot.get('checked_at') or '').partition('T')[0],
    }
