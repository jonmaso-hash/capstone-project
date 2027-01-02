"""Domain registration data from the registry published in IANA's RDAP bootstrap."""
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

from django.core.cache import cache
from django.utils import timezone
import tldextract

from .safe_fetch import FetchError, fetch_public_json

logger = logging.getLogger(__name__)

BOOTSTRAP_URL = 'https://data.iana.org/rdap/dns.json'
CACHE_SECONDS = 24 * 60 * 60
BOOTSTRAP_KEY = 'zelda:rdap:bootstrap:v1'
RECORD_KEY = 'zelda:rdap:record:v2:'
OUTCOMES = {
    'found': 'Records returned',
    'no_record': 'No registry record',
    'unsupported': 'No HTTPS registry',
    'unavailable': 'Registry or bootstrap unavailable',
    'rate_limited': 'Rate limited',
    'invalid': 'Unexpected registry response',
}
HISTORY = {
    'registration': 'Domain registered (RDAP)',
    'reregistration': 'Domain re-registered (RDAP)',
    'transfer': 'Domain transferred (RDAP)',
    'last changed': 'Domain registration record updated (RDAP)',
    'reinstantiation': 'Domain reinstated (RDAP)',
}
REGISTRANT_UNAVAILABLE = 'Unavailable in the public registry response'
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
    statuses: tuple[str, ...] = ()
    nameservers: tuple[str, ...] = ()
    registrant_org: str = ''
    retrieved_at: datetime | None = None
    history: tuple[tuple[str, date], ...] = ()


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
        if isinstance(action, str) and (action in HISTORY or action == 'expiration'):
            value = _date(event.get('eventDate'))
            if value is not None:
                dates.setdefault(action, set()).add(value)
    return dates


def _entity_label(entities, role, field):
    for entity in entities if isinstance(entities, list) else ():
        roles = entity.get('roles') if isinstance(entity, dict) else None
        if not isinstance(roles, list) or role not in roles:
            continue
        card = entity.get('vcardArray')
        if not isinstance(card, list) or len(card) != 2 or not isinstance(card[1], list):
            continue
        for entry in card[1]:
            if not isinstance(entry, list) or len(entry) != 4 or entry[0] != field:
                continue
            value = entry[3]
            if field == 'org' and isinstance(value, list):
                value = value[0] if value else ''
            if isinstance(value, str) and value.strip():
                return ' '.join(value.split())[:160]
    return ''


def _nameservers(entries):
    result = []
    for entry in entries if isinstance(entries, list) else ():
        if not isinstance(entry, dict):
            continue
        host = _ascii_domain(entry.get('ldhName') or entry.get('unicodeName'))
        if '.' in host and host not in result:
            result.append(host)
        if len(result) == 12:
            break
    return tuple(result)


def _statuses(entries):
    statuses = dict.fromkeys(' '.join(value.split()).lower()
                             for value in entries if isinstance(value, str) and 0 < len(value) <= 60)
    return tuple(value for value in list(statuses)[:16] if value)


def _parse(domain, url, payload):
    if not isinstance(payload, dict) or payload.get('objectClassName') != 'domain':
        return None
    if _ascii_domain(payload.get('ldhName') or payload.get('unicodeName')) != domain:
        return None
    dates = _event_dates(payload.get('events'))
    today = date.today()
    registered = min(dates.get('registration', ()), default=None)
    if registered and registered > today:
        registered = None
    change = max((value for value in dates.get('last changed', ()) if value <= today), default=None)
    history = sorted(
        {(label, value) for action, label in HISTORY.items() for value in dates.get(action, ())
         if value <= today and (not registered or registered <= value)},
        key=lambda event: (event[1], event[0]),
    )
    entities = payload.get('entities')
    statuses = payload.get('status')
    organization = _entity_label(entities, 'registrant', 'org')
    if organization and any(mark in organization.casefold() for mark in ('redacted', 'withheld', 'data protected')):
        organization = ''
    return DomainRegistration(
        domain=domain, registered=registered, protocol='RDAP', source_url=url,
        registrar=_entity_label(entities, 'registrar', 'fn'), expires=max(dates.get('expiration', ()), default=None),
        changed=change if change and change <= today and (not registered or registered <= change) else None,
        statuses=_statuses(statuses) if isinstance(statuses, list) else (),
        nameservers=_nameservers(payload.get('nameservers')),
        registrant_org=organization, retrieved_at=timezone.now(),
        history=tuple(history[-24:]),
    )


def registration_details(record):
    details = []
    if record.registrar:
        details.append(f'Registrar: {record.registrar}')
    if record.expires:
        details.append(f'Registry expiry: {record.expires:%B %d, %Y}')
    if record.statuses:
        details.append(f"Domain status: {', '.join(record.statuses)}")
    if record.nameservers:
        details.append(f"Nameservers: {', '.join(record.nameservers)}")
    details.append(f'Registrant organization: {record.registrant_org or REGISTRANT_UNAVAILABLE}')
    if record.retrieved_at:
        details.append(f'Retrieved: {record.retrieved_at:%Y-%m-%d %H:%M UTC}')
    return details


def _metric_key(day, outcome):
    return f'zelda:rdap:outcome:{day.isoformat()}:{outcome}'


def _record_outcome(outcome):
    key = _metric_key(timezone.localdate(), outcome)
    try:
        cache.add(key, 0, timeout=8 * CACHE_SECONDS)
        cache.incr(key)
    except Exception:
        logger.debug('RDAP metrics cache is unavailable')


def outcome_summary():
    """Aggregate the last seven days without exposing domains or customer data."""
    today = timezone.localdate()
    keys = {outcome: [_metric_key(today - timedelta(days=i), outcome) for i in range(7)]
            for outcome in OUTCOMES}
    try:
        counters = cache.get_many([key for group in keys.values() for key in group])
    except Exception:
        return None
    totals = {outcome: sum(counters.get(key, 0) for key in group) for outcome, group in keys.items()}
    total = sum(totals.values())
    return {
        'total': total, 'success_rate': round(100 * totals['found'] / total, 1) if total else None,
        'outcomes': [(label, totals[outcome]) for outcome, label in OUTCOMES.items()],
    }


def lookup_registration(domain):
    """Look up the registry record once per day when it can be attributed."""
    if _ascii_domain(domain) != domain or not domain:
        return None
    key = RECORD_KEY + domain
    throttle_key = 'zelda:rdap:throttle:bootstrap'
    try:
        cached = cache.get(key)
        if cached is not None:
            return cached
        if cache.get(throttle_key):
            _record_outcome('rate_limited')
            return None
        services = _registry_services()
        labels = domain.split('.')
        base = next((services[name] for i in range(len(labels)) if (name := '.'.join(labels[i:])) in services), None)
        if not base:
            _record_outcome('unsupported' if services else 'invalid')
            return None
        throttle_key = f'zelda:rdap:throttle:{urlsplit(base).hostname}'
        if cache.get(throttle_key):
            _record_outcome('rate_limited')
            return None
        url, payload = fetch_public_json(f'{base}domain/{domain}')
    except FetchError as error:
        outcome = {404: 'no_record', 429: 'rate_limited'}.get(error.status, 'unavailable')
        if error.status == 429:
            try:
                cache.set(throttle_key, True, 60)
            except Exception:
                logger.debug('RDAP throttle cache is unavailable')
        _record_outcome(outcome)
        logger.debug('RDAP lookup for %s did not complete: %s', domain, error.reason)
        return None
    except Exception:
        _record_outcome('unavailable')
        logger.debug('RDAP bootstrap or cache is unavailable')
        return None
    record = _parse(domain, url, payload)
    _record_outcome('found' if record else 'invalid')
    if record:
        try:
            cache.set(key, record, CACHE_SECONDS)
        except Exception:
            logger.debug('RDAP record cache is unavailable')
    return record
