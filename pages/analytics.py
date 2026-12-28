"""Consent and page metadata for anonymous public acquisition pages."""
from django.conf import settings
from django.urls import reverse

from config.browser_policy import google_analytics_measurement_id
from ops.impersonation import is_impersonating

CONSENT_COOKIE = 'analytics_consent'
CONSENT_MAX_AGE = 60 * 60 * 24 * 365
GRANTED = 'granted'
DENIED = 'denied'
PRODUCTION_HOST = 'interlinkfoundry.com'
PUBLIC_PAGES = {
    'pages:root': ('pages:home', 'Interlink Foundry'),
    'pages:home': ('pages:home', 'Interlink Foundry'),
    'explore': ('explore', 'Explore pitches'),
    'billing:pricing': ('billing:pricing', 'Plans and pricing'),
    'accounts:signup': ('accounts:signup', 'Create an account'),
}


def available_measurement_id(request):
    measurement_id = google_analytics_measurement_id(settings.GA_MEASUREMENT_ID, settings.DEBUG)
    if measurement_id and request.get_host() == PRODUCTION_HOST and request.is_secure() and not is_impersonating():
        return measurement_id
    return ''


def privacy_signal(request):
    return request.headers.get('Sec-GPC') == '1' or request.headers.get('DNT') == '1'


def analytics_context(request):
    measurement_id = available_measurement_id(request)
    if not measurement_id:
        return {}

    state = request.COOKIES.get(CONSENT_COOKIE)
    blocked = privacy_signal(request)
    context = {
        'analytics_preferences_available': True,
        'analytics_privacy_signal': blocked,
        'analytics_allowed': state == GRANTED and not blocked,
    }
    match = request.resolver_match
    route = PUBLIC_PAGES.get(match.view_name) if match else None
    if not route or request.user.is_authenticated or blocked:
        return context

    if state == GRANTED:
        path, title = route
        context['analytics_page'] = {
            'measurement_id': measurement_id,
            'location': 'https://' + PRODUCTION_HOST + reverse(path),
            'title': title,
        }
    elif state != DENIED:
        context['show_analytics_banner'] = True
    return context
