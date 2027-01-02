"""Domain registration data from the registry published in IANA's RDAP bootstrap."""
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urlsplit

from django.core.cache import cache
import tldextract

from .safe_fetch import FetchError, fetch_public_json

logger = logging.getLogger(__name__)

BOOTSTRAP_URL = 'https://data.iana.org/rdap/dns.json'
CACHE_SECONDS = 24 * 60 * 60
BOOTSTRAP_KEY = 'zelda:rdap:bootstrap:v1'
RECORD_KEY = 'zelda:rdap:record:v1:'
LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
PUBLIC_SUFFIX = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)


@dataclass(frozen=True)
class DomainRegistration:
    domain: str
    registered: date | None = None
    error: str = ''
    protocol: str = 'WHOIS'
    source_url: str = ''
    registrar: str = ''
    expires: date | None = None
    changed: date | None = None


def _ascii_domain(value):
    if not isinstance(value, str):
        return ''
    try:
        host = value.rstrip('.').encode('idna').decode('ascii').lower()
    except UnicodeError:
        return ''
    if len(host) > 253 or not all(LABEL.fullmatch(label) for label in host.split('.')):
        return ''
    return host


def registrable_domain(host):
    name = _ascii_domain(host)
    if not name:
        return '', 'No public registration domain was found for this website.'
    parts = PUBLIC_SUFFIX(name)
    if parts.is_private:
        return '', 'A shared-hosting address has no separate domain registration date.'
    if not parts.suffix or not parts.domain:
        return '', 'No public registration domain was found for this website.'
    return parts.top_domain_under_public_suffix, ''


def _registry_base(candidate):
    if not isinstance(candidate, str) or any(char.isspace() or char == '\\' for char in candidate):
        return ''
    try:
        url = urlsplit(candidate)
        if (url.scheme != 'https' or not url.hostname or url.username is not None
                or url.port not in (None, 443) or url.query or url.fragment):
            return ''
    except ValueError:
        return ''
    return candidate.rstrip('/') + '/'


def _registry_services():
    services = cache.get(BOOTSTRAP_KEY)
    if services is not None:
        return services

    _url, payload = fetch_public_json(BOOTSTRAP_URL)
    entries = payload.get('services') if isinstance(payload, dict) else None
    if not isinstance(entries, list):
        return {}

    services = {}
    for entry in entries:
        if (not isinstance(entry, list) or len(entry) != 2
                or not all(isinstance(items, list) for items in entry)):
            continue
        suffixes, candidates = entry
        base = next((safe for candidate in candidates if (safe := _registry_base(candidate))), '')
        if base:
            for suffix in suffixes:
                name = _ascii_domain(suffix)
                if name:
                    services.setdefault(name, base)
    if services:
        cache.set(BOOTSTRAP_KEY, services, CACHE_SECONDS)
    return services


def _date(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


def _event_dates(events):
    dates = {}
    for event in events if isinstance(events, list) else ():
        if not isinstance(event, dict):
            continue
        action = event.get('eventAction')
        if action in ('registration', 'expiration', 'last changed'):
            value = _date(event.get('eventDate'))
            if value is not None:
                dates.setdefault(action, value)
    return dates


def _registrar_name(entities):
    for entity in entities if isinstance(entities, list) else ():
        roles = entity.get('roles') if isinstance(entity, dict) else None
        if not isinstance(roles, list) or 'registrar' not in roles:
            continue
        card = entity.get('vcardArray')
        if not isinstance(card, list) or len(card) != 2 or not isinstance(card[1], list):
            continue
        for entry in card[1]:
            if (isinstance(entry, list) and len(entry) == 4 and entry[0] == 'fn'
                    and isinstance(entry[3], str)):
                return ' '.join(entry[3].split())[:160]
    return ''


def _parse(domain, url, payload):
    if not isinstance(payload, dict) or payload.get('objectClassName') != 'domain':
        return None
    if _ascii_domain(payload.get('ldhName') or payload.get('unicodeName')) != domain:
        return None
    dates = _event_dates(payload.get('events'))
    registered = dates.get('registration')
    today = date.today()
    if registered is None or registered > today:
        return None
    change = dates.get('last changed')
    return DomainRegistration(
        domain=domain, registered=registered, protocol='RDAP', source_url=url,
        registrar=_registrar_name(payload.get('entities')), expires=dates.get('expiration'),
        changed=change if change and registered <= change <= today else None,
    )


def lookup_registration(domain):
    """Return a dated, matching registry record. Cache successful results for a day."""
    key = RECORD_KEY + domain
    cached = cache.get(key)
    if cached is not None:
        return cached
    try:
        services = _registry_services()
        labels = domain.split('.')
        base = next((services[name] for i in range(len(labels)) if (name := '.'.join(labels[i:])) in services), None)
        if not base:
            return None
        url, payload = fetch_public_json(f'{base}domain/{domain}')
    except FetchError as error:
        logger.debug('RDAP lookup for %s did not complete: %s', domain, error.reason)
        return None
    record = _parse(domain, url, payload)
    if record is not None:
        cache.set(key, record, CACHE_SECONDS)
    return record
