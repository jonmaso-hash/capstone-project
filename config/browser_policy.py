"""Browser resource policy for the application's actual integrations."""
import re

from django.utils.csp import CSP

# allauth's Google confirmation page POSTs to its own URL, which answers with a
# redirect to this origin. Browsers apply form-action to that redirect too.
GOOGLE_SIGNIN_ORIGIN = 'https://accounts.google.com'
# Same for LinkedIn's OpenID Connect sign-in, whose authorization endpoint is
# https://www.linkedin.com/oauth/v2/authorization.
LINKEDIN_SIGNIN_ORIGIN = 'https://www.linkedin.com'
# The membership page's Subscribe and Manage-billing forms POST to our own URLs,
# which answer with a redirect to Stripe Checkout or the Stripe customer portal.
# With form-action 'self' the browser blocks that redirect and the button looks
# dead (found 2026-12-12: no membership checkout could reach Stripe).
STRIPE_CHECKOUT_ORIGIN = 'https://checkout.stripe.com'
STRIPE_BILLING_PORTAL_ORIGIN = 'https://billing.stripe.com'



def google_analytics_measurement_id(value, debug):
    value = value.strip()
    return value if not debug and re.fullmatch(r'G-[A-Z0-9]{4,20}', value) else ''

def policies(bucket='', region='us-east-1', *, google_analytics=False):
    # Signed S3 URLs may use either global or regional virtual-host addressing.
    storage = [f'https://{bucket}.s3.amazonaws.com',
               f'https://{bucket}.s3.{region}.amazonaws.com'] if bucket else []
    enforced = {
        'default-src': [CSP.SELF],
        'base-uri': [CSP.SELF],
        'object-src': [CSP.NONE],
        'frame-ancestors': [CSP.NONE],
        'form-action': [CSP.SELF],
        # Only trusted template blocks get a nonce; never bless arbitrary
        # response HTML. CDN imports cover Bootstrap, Chart.js, Stream and PDF.js.
        'script-src': [CSP.SELF, CSP.NONCE, 'https://cdn.jsdelivr.net', 'https://cdnjs.cloudflare.com'],
        # Existing markup still has event attributes, including generated
        # widget controls. Track their removal with the report-only policy.
        'script-src-attr': [CSP.UNSAFE_INLINE],
        'style-src': [CSP.SELF, CSP.UNSAFE_INLINE, 'https://cdn.jsdelivr.net',
                      'https://cdnjs.cloudflare.com', 'https://fonts.googleapis.com'],
        'font-src': [CSP.SELF, 'data:', 'https://cdn.jsdelivr.net',
                     'https://cdnjs.cloudflare.com', 'https://fonts.gstatic.com'],
        # Member images and videos can be hosted externally. These permissions
        # never allow remote JavaScript, frames, objects or arbitrary API calls.
        'img-src': [CSP.SELF, 'https:', 'data:', 'blob:'],
        'media-src': [CSP.SELF, 'https:', 'blob:'],
        'connect-src': [CSP.SELF, 'https://*.stream-io-api.com',
                        'wss://*.stream-io-api.com', 'https://cdnjs.cloudflare.com', *storage],
        'worker-src': [CSP.SELF, 'blob:', 'https://cdnjs.cloudflare.com'],
        'frame-src': [CSP.NONE],
        'manifest-src': [CSP.SELF],
    }
    if google_analytics:
        enforced['script-src'].append('https://www.googletagmanager.com')
        enforced['connect-src'] += [
            'https://www.googletagmanager.com',
            'https://*.google-analytics.com',
            'https://*.analytics.google.com',
            'https://www.google.com',
        ]
    # Browser console diagnostics only: no user URLs, snippets or tokens are
    # uploaded to a reporting service. This candidate does not block handlers.
    report_only = {**enforced, 'script-src-attr': [CSP.NONE]}
    return enforced, report_only


def with_form_action(policy, *origins):
    """A copy of ``policy`` whose form-action also permits ``origins``.

    Every other directive is the same list object as in ``policy``. Apply it
    per view, never to the site-wide policy.
    """
    return {**policy, 'form-action': [*policy['form-action'], *origins]}


PERMISSIONS_POLICY = ', '.join([
    'camera=()', 'microphone=()', 'geolocation=()', 'payment=()',
    'usb=()', 'serial=()', 'hid=()', 'accelerometer=()', 'gyroscope=()',
    'magnetometer=()', 'browsing-topics=()', 'clipboard-read=()',
    'clipboard-write=(self)', 'fullscreen=(self)',
])
