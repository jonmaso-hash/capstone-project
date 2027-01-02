from pathlib import Path
import os
import environ
from dotenv import load_dotenv
load_dotenv()


# --- BASE DIRECTORY ROUTING ---
BASE_DIR = Path(__file__).resolve().parent.parent

# --- ENVIRONMENT VARIABLES ENGINE SETUP ---
# Initialize django-environ structure with strict, non-leaking defaults
env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, []),
    SITE_URL=(str, 'https://interlinkfoundry.com'),
    ADMIN_EMAIL=(str, ''),
    SECRET_KEY=(str, None),
    ANTHROPIC_API_KEY=(str, ''),
    # Optional like every other outbound-service key: absent means the
    # integration is off, never an import-time failure. A key declared
    # without a default is REQUIRED, which breaks `manage.py check` in
    # CI -- the first step of the blocking job, before any test runs.
    RESEND_API_KEY=(str, ''),
    # CompanyEnrich: a B2B aggregator used for CORROBORATION only.
    # Absent means the integration is off, never an import failure --
    # see pages/tests_settings_contract.py.
    COMPANYENRICH_API_KEY=(str, ''),
    CORESIGNAL_API_KEY=(str, ''),
    FILED_API_KEY=(str, ''),
    DATA4B2B_API_KEY=(str, ''),
    STREAM_API_KEY=(str, ''),
    STREAM_API_SECRET=(str, ''),
    STREAM_ID_NAMESPACE=(str, 'development'),
    EMAIL_HOST_USER=(str, ''),
    EMAIL_HOST_PASSWORD=(str, ''),
    ADMIN_URL_PATH=(str, 'admin/'),
    CELERY_BROKER_URL=(str, 'redis://localhost:6379/0'),
    CELERY_RESULT_BACKEND=(str, 'redis://localhost:6379/0'),
    # Separate DB index from Celery's /0 above. Empty by default so local
    # dev keeps using LocMemCache without requiring a Redis instance —
    # set this (e.g. via docker-compose) to turn on the Redis-backed cache.
    CACHE_URL=(str, ''),
    AWS_STORAGE_BUCKET_NAME=(str, ''),
    # Acknowledges that uploads here are disposable, for an environment that
    # has no object storage yet. See config/storage_guard.py.
    ALLOW_EPHEMERAL_MEDIA=(bool, False),
    AWS_ACCESS_KEY_ID=(str, ''),
    AWS_SECRET_ACCESS_KEY=(str, ''),
    AWS_S3_REGION_NAME=(str, 'us-east-1'),
    SENTRY_DSN=(str, ''),
    STRIPE_SECRET_KEY=(str, ''),
    STRIPE_PUBLISHABLE_KEY=(str, ''),
    STRIPE_WEBHOOK_SECRET=(str, ''),
    STRIPE_FOUNDER_PRICE_ID=(str, ''),
    STRIPE_INVESTOR_PRICE_ID=(str, ''),
    STRIPE_SELLER_PRICE_ID=(str, ''),
    STRIPE_BUYER_PRICE_ID=(str, ''),
    STRIPE_FIRM_PRICE_ID=(str, ''),
    STRIPE_VALUATION_REPORT_PRICE_ID=(str, ''),
    STRIPE_VALUATION_OVERAGE_PRICE_ID=(str, ''),
    STRIPE_VALUATION_FIRM_OVERAGE_PRICE_ID=(str, ''),
    GOOGLE_OAUTH_CLIENT_ID=(str, ''),
    GOOGLE_OAUTH_SECRET=(str, ''),
    FACEBOOK_OAUTH_CLIENT_ID=(str, ''),
    FACEBOOK_OAUTH_SECRET=(str, ''),
    LINKEDIN_OAUTH_CLIENT_ID=(str, ''),
    LINKEDIN_OAUTH_SECRET=(str, ''),
    # Truth Delta external verification sources. SEC EDGAR needs no key
    # (public data.sec.gov API); these two are optional — Truth Delta
    # degrades to "no corroborating data found" for a source when its key
    # is blank, rather than failing.
    CRUNCHBASE_API_KEY=(str, ''),
    NEWS_API_KEY=(str, ''),
    FIRECRAWL_API_KEY=(str, ''),
)

# Read parameters straight from your secure root .env file
environ.Env.read_env(BASE_DIR / '.env')




# --- CORE SECURITY CONFIGURATION ---
# Throws an ImproperlyConfigured error if SECRET_KEY is missing in production
SECRET_KEY = env('SECRET_KEY')
SECRET_KEY_FALLBACKS = env.list('SECRET_KEY_FALLBACKS', default=[])
DEBUG = env('DEBUG')
ALLOWED_HOSTS = env('ALLOWED_HOSTS')

# Origins trusted for CSRF-protected POSTs, each with its scheme, e.g.
# "https://interlinkfoundry.com,https://interlink-foundry.onrender.com".
# Needed once the site is served from a domain behind the host's proxy.
CSRF_TRUSTED_ORIGINS = env.list('CSRF_TRUSTED_ORIGINS', default=[])

# Render sets RENDER_EXTERNAL_HOSTNAME on a web service to its onrender.com
# hostname, and sends health checks with that Host header until a custom
# domain is verified. Without it in ALLOWED_HOSTS every health check gets a
# 400 DisallowedHost and the deploy never goes live. Empty everywhere else
# (workers, local dev, CI), so this is a no-op there. A custom domain still
# goes in ALLOWED_HOSTS / CSRF_TRUSTED_ORIGINS explicitly.
RENDER_EXTERNAL_HOSTNAME = env.str('RENDER_EXTERNAL_HOSTNAME', default='')
if RENDER_EXTERNAL_HOSTNAME:
    if RENDER_EXTERNAL_HOSTNAME not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)
    if f'https://{RENDER_EXTERNAL_HOSTNAME}' not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(f'https://{RENDER_EXTERNAL_HOSTNAME}')

# Non-default admin path — defaults to 'admin/' for local dev convenience,
# but production should set ADMIN_URL_PATH in .env to something unguessable.
ADMIN_URL_PATH = env('ADMIN_URL_PATH')
if not ADMIN_URL_PATH.endswith('/'):
    ADMIN_URL_PATH += '/'


# --- APPLICATION DEFINITION ---
INSTALLED_APPS = [
    # Core Django Framework Engines
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sites",
    "django.contrib.sitemaps",
    "jobs.apps.JobsConfig",
    "rest_framework",
    "rest_framework.authtoken",

    # Third-Party Infrastructure Layout Extensions
    "storages",
    "crispy_forms",
    "crispy_bootstrap5",

    # Social Login (Google, Facebook, LinkedIn)
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "allauth.socialaccount.providers.facebook",
    # LinkedIn sign-in is OpenID Connect (provider_id "linkedin" below). The
    # legacy linkedin_oauth2 provider asks for r_liteprofile/r_emailaddress,
    # which LinkedIn retired for new apps in 2023.
    "allauth.socialaccount.providers.openid_connect",

    # Internal Interlink Foundry Apps
    "blog",
    "pages",
    "accounts",
    "matchmaking",
    "zelda_api",
    "usersettings",
    "billing",
    "ops",
    "growth",

    'django_extensions',
    'notifications',
    'sharing',
]

SITE_ID = 1

from django.contrib.messages import constants as message_constants
MESSAGE_TAGS = {
    message_constants.ERROR: 'danger',
}

REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'enterprise_api': '100/hour',
    },
}

# FIXED: Removed the duplicate 'shared_utils.middleware.IdempotencyMiddleware' entry
MIDDLEWARE = [
    # First, so it sees the finished response; see its docstring.
    'shared_utils.middleware.HeadResponseBodyMiddleware',
    # Outside Security/WhiteNoise/early refusals so all response paths receive
    # policies, including HTTPS redirects, static files and denied uploads.
    "django.middleware.csp.ContentSecurityPolicyMiddleware",
    "shared_utils.browser_policy.BrowserPolicyMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Form upload refusals need message storage, but must precede CSRF parsing.
    "django.contrib.messages.middleware.MessageMiddleware",
    # Reject oversized multipart requests before CSRF reads request.POST.
    'shared_utils.upload_limits.UploadSizeLimitMiddleware',
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",

    # Staff can impersonate and override deal states, so their sessions end
    # when idle (accounts/staff_sessions.py). Needs auth + messages above it.
    'accounts.staff_sessions.StaffSessionTimeoutMiddleware',
    # Outside StaffMFAMiddleware so it sees every response; it writes the
    # "Last used" cookie only once sign-in, MFA included, has finished.
    'accounts.last_signin.LastSigninMiddleware',
    'accounts.staff_mfa.StaffMFAMiddleware',

    # Staff viewing as a user can't change anything as them (ops/impersonation.py).
    # Needs the session, auth and messages middleware above it.
    'ops.impersonation.ReadOnlyImpersonationMiddleware',

    # Your Unique Idempotency Layer
    'shared_utils.middleware.IdempotencyMiddleware',
]

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "accounts.backends.LegacyUsernameBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

IDEMPOTENCY_EXCLUDED_PATHS = [
    "/accounts/seeking-investment/",
    "/accounts/logout/",
    "/accounts/login",
    "/api/v1/auth/login/",
    "/admin/",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.template.context_processors.csp",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                'matchmaking.context_processors.investor_status',
                'notifications.context_processors.notifications',
                'ops.context_processors.active_announcements',
                'growth.context_processors.launch_tracking',
                'pages.analytics.analytics_context',
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# --- DATABASE LAYER ---
# Reads DATABASE_URL from .env when present (e.g. postgres://user:pass@host:5432/dbname)
# for production; falls back to local SQLite so dev setups need no config at all.
import dj_database_url

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
    )
}

CACHE_URL = env('CACHE_URL')
if CACHE_URL:
    # Django's built-in Redis cache backend (4.0+) — no extra dependency,
    # `redis` is already required for the Celery broker/backend above.
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': CACHE_URL,
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'unique-snowflake',
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': 10},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# IC Memo release switches. ZELDA_IC_MEMO_ENABLED (web) lets standalone IC Memo checkout start;
# ZELDA_IC_MEMO_EVIDENCE_RENDERER (worker) writes the memo's evidence sections from the extraction and check records
# (zelda_api/evidence_memo) instead of the generated text. Both off by default; with the renderer off the generated
# path runs.
ZELDA_IC_MEMO_ENABLED = env.bool('ZELDA_IC_MEMO_ENABLED', default=False)
# Enable the standalone Business Valuation in the Zelda catalog after production verification.
ZELDA_VALUATION_ENABLED = env.bool('ZELDA_VALUATION_ENABLED', default=False)
# Entity Integrity purchase switch (web). On by default: Entity Integrity stays on sale. Off puts it on the Coming
# Soon path with the other paused products: no new checkout starts (no order is written and Stripe is not called),
# while paid orders, fulfillment, retries and saved reports carry on unchanged.
ZELDA_ENTITY_PURCHASES_ENABLED = env.bool('ZELDA_ENTITY_PURCHASES_ENABLED', default=True)
ZELDA_IC_MEMO_EVIDENCE_RENDERER = env.bool('ZELDA_IC_MEMO_EVIDENCE_RENDERER', default=False)
# The image's release (Dockerfile ARG RELEASE_SHA, full git SHA). Web and every worker must report the same one
# before IC Memo checkout opens; empty keeps it closed.
RELEASE_SHA = env('RELEASE_SHA', default='')
# Worker readiness: each worker refreshes its row every REFRESH seconds; a row older than TTL no longer counts.
# After an abrupt worker stop, checkout can stay open for at most TTL seconds; a clean stop closes it at once.
# REFRESH must be at most half of TTL, or checkout stays closed.
ZELDA_IC_MEMO_READINESS_TTL_SECONDS = env.int('ZELDA_IC_MEMO_READINESS_TTL_SECONDS', default=60)
ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS = env.int('ZELDA_IC_MEMO_READINESS_REFRESH_SECONDS', default=20)

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# --- STATIC & MEDIA ASSET STORAGE PIPELINES ---
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = env.str('STATIC_ROOT', default=os.path.join(BASE_DIR, 'staticfiles'))
WHITENOISE_MIMETYPES = {'.vtt': 'text/vtt'}

# Static files are served by WhiteNoise from the container in every
# environment -- S3, when configured below, holds uploads only. In production
# they get hashed, compressed filenames, so a browser can never keep a stale
# CSS or JS file after a deploy. That storage raises at render time for any
# {% static %} path missing from the collected manifest, so with DEBUG on
# (local dev, CI) the plain storage is used and no collectstatic is needed.
STATICFILES_BACKEND = (
    "django.contrib.staticfiles.storage.StaticFilesStorage" if DEBUG
    else "whitenoise.storage.CompressedManifestStaticFilesStorage"
)

AWS_STORAGE_BUCKET_NAME = env('AWS_STORAGE_BUCKET_NAME')
AWS_ACCESS_KEY_ID = env('AWS_ACCESS_KEY_ID')
AWS_SECRET_ACCESS_KEY = env('AWS_SECRET_ACCESS_KEY')
AWS_S3_REGION_NAME = env('AWS_S3_REGION_NAME')

# Local filesystem storage is fine for dev, but doesn't survive container
# restarts or work across multiple app instances in production. When
# AWS_STORAGE_BUCKET_NAME is set in .env, uploads (pitch decks, pitch
# videos, CIMs, Zelda documents) go to S3 instead — nothing else in the
# app needs to change since all uploads already go through Django's
# default_storage / FileField API.
# A container's disk accepts writes and then throws them away on the next
# deploy, so production without a bucket silently loses uploads. See
# config/storage_guard.py; ALLOW_EPHEMERAL_MEDIA acknowledges it deliberately.
from config.storage_guard import refuse_ephemeral_media_in_production
refuse_ephemeral_media_in_production(
    DEBUG, AWS_STORAGE_BUCKET_NAME, env('ALLOW_EPHEMERAL_MEDIA')
)

if AWS_STORAGE_BUCKET_NAME:
    AWS_S3_FILE_OVERWRITE = False
    AWS_DEFAULT_ACL = None
    AWS_QUERYSTRING_AUTH = True

    # Encryption at rest that a caller cannot forget: every object this app
    # writes carries it, rather than relying on each upload site to ask.
    AWS_S3_OBJECT_PARAMETERS = {'ServerSideEncryption': 'AES256'}

    STORAGES = {
        "default": {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": {"location": "media"},
        },
        "staticfiles": {"BACKEND": STATICFILES_BACKEND},
    }
    MEDIA_URL = f"https://{AWS_STORAGE_BUCKET_NAME}.s3.amazonaws.com/media/"
else:
    MEDIA_URL = '/media/'
    MEDIA_ROOT = BASE_DIR / 'media'

    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {"BACKEND": STATICFILES_BACKEND},
    }

# --- CORE PLATFORM SECURITY & AUTH ROUTING ---
# Native Django CSP keeps template nonces and response headers tied to one
# request. Event attributes remain a staged compatibility exception.
from config.browser_policy import google_analytics_measurement_id, policies as browser_policies
GA_MEASUREMENT_ID = google_analytics_measurement_id(env('GA_MEASUREMENT_ID', default=''), DEBUG)
SECURE_CSP, SECURE_CSP_REPORT_ONLY = browser_policies(
    AWS_STORAGE_BUCKET_NAME,
    AWS_S3_REGION_NAME,
    google_analytics=bool(GA_MEASUREMENT_ID),
)
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin-allow-popups'

# LOGIN_REDIRECT_URL is set once, in the social-login section below
# (accounts:post_login_router). It used to be assigned here too, as
# accounts:profile_self, which never survived import — the later assignment
# always won — while reading as though password login landed on your own
# profile. It did, but because login_view hardcoded that redirect, not because
# of this setting. Both are fixed in PR #27; the shadowed line is gone.
LOGOUT_REDIRECT_URL = "accounts:login"
LOGIN_URL = "accounts:login"

# Staff sessions expire after this many idle seconds (accounts/staff_sessions.py).
STAFF_SESSION_IDLE_TIMEOUT = env.int('STAFF_SESSION_IDLE_TIMEOUT', default=3600)

# Rate limits (accounts/rate_limits.py) count against the client's address.
# Behind a proxy REMOTE_ADDR is the proxy's, so every visitor would share one
# count; set this to the number of proxies in front of the app that each append
# an X-Forwarded-For entry. It stays 0 -- the header is ignored, since a client
# can forge it -- until staging confirms how Render's proxy writes the header.
RATE_LIMIT_TRUSTED_PROXY_COUNT = env.int('RATE_LIMIT_TRUSTED_PROXY_COUNT', default=0)
# Clients connect straight to the app (no proxy): silences accounts.W001.
RATE_LIMIT_NO_PROXY = env.bool('RATE_LIMIT_NO_PROXY', default=False)

# Reads from .env in production; falls back to localhost Redis for dev.
CELERY_BROKER_URL = env('CELERY_BROKER_URL')
CELERY_RESULT_BACKEND = env('CELERY_RESULT_BACKEND')

# Task modules the worker must load at startup beyond autodiscovery, which only
# imports each app's `tasks` module. verify_entity_integrity lives in its own
# module that nothing imported until a request queued it, so the worker had
# never registered it and discarded every Entity Integrity job as an
# "unregistered task" -- no report was ever produced. truth_delta_tasks only
# registered because another import happened to pull it in; it is listed so
# that stops depending on import order. pages/tests_celery_registration.py pins
# both from a fresh interpreter, the way a worker starts.
CELERY_IMPORTS = (
    'zelda_api.entity_verification_tasks',
    'zelda_api.truth_delta_tasks',
    'matchmaking.product_analytics',
)

# Optional. Configure the production token on both web and worker services.
# Separate development projects/tokens prevent testing from polluting launch data.
MIXPANEL_TOKEN = env('MIXPANEL_TOKEN', default='')
MIXPANEL_ID_NAMESPACE = env('MIXPANEL_ID_NAMESPACE', default='development')
MIXPANEL_TRACK_URL = env('MIXPANEL_TRACK_URL', default='https://api.mixpanel.com/track')

# Off in prod/dev (tasks go to a real worker). CI/test runs set EAGER True so
# `.delay()` executes in-process — no broker, no worker, and no dependency on
# Celery's redis transport (which has hung `.delay()` calls made from inside a
# live view under this Python/Celery combination). EAGER_PROPAGATES stays off
# by default so an eager task that raises still surfaces as a failed result
# rather than a new exception in the caller.
CELERY_TASK_ALWAYS_EAGER = env.bool('CELERY_TASK_ALWAYS_EAGER', default=False)
CELERY_TASK_EAGER_PROPAGATES = env.bool('CELERY_TASK_EAGER_PROPAGATES', default=False)
# A paid IC Memo's memo stage goes to the IC Memo queue, which only renderer-ready workers consume
# (zelda_api.ic_memo_readiness). Every other task keeps the default queue.
CELERY_TASK_ROUTES = ('zelda_api.ic_memo_readiness.route_task',)

from celery.schedules import crontab
CELERY_BEAT_SCHEDULE = {
    'send-weekly-digests': {
        'task': 'matchmaking.tasks.send_weekly_digests',
        'schedule': crontab(day_of_week='monday', hour=9, minute=0),
    },
    'snapshot-investor-predictions': {
        'task': 'matchmaking.tasks.snapshot_investor_predictions',
        'schedule': crontab(day_of_week='wednesday', hour=9, minute=0),
    },
    'snapshot-buyer-predictions': {
        'task': 'matchmaking.tasks.snapshot_buyer_predictions',
        'schedule': crontab(day_of_week='thursday', hour=9, minute=0),
    },
    'send-priority-match-alerts': {
        'task': 'matchmaking.tasks.send_priority_match_alerts',
        'schedule': crontab(hour=8, minute=0),
    },
    'ensure-next-month-partition': {
        'task': 'matchmaking.tasks.ensure_next_month_partition',
        'schedule': crontab(day_of_month=25, hour=3, minute=0),
    },
    'generate-quarterly-insight-report': {
        'task': 'growth.tasks.generate_quarterly_insight_report',
        'schedule': crontab(day_of_month=1, month_of_year='1,4,7,10', hour=6, minute=0),
    },
    'prune-rate-limit-events': {
        'task': 'accounts.tasks.prune_rate_limit_events',
        'schedule': crontab(hour=4, minute=30),
    },
}


# --- THIRD-PARTY INTERFACE DESIGN CONFIGURATION ---
CRISPY_ALLOWED_TEMPLATE_PACKS = "bootstrap5"
CRISPY_TEMPLATE_PACK = "bootstrap5"


# --- SOCIAL LOGIN (GOOGLE, FACEBOOK, LINKEDIN) ---
# A brand-new social-login user has no "role" yet (Founder/Investor/Seller/Buyer) —
# post_login_router (accounts:post_login_router) sends them to the role picker
# instead of allauth's own generic signup form, so AUTO_SIGNUP stays on.
SOCIALACCOUNT_AUTO_SIGNUP = True
LOGIN_REDIRECT_URL = 'accounts:post_login_router'

# allauth's default ACCOUNT_SIGNUP_FIELDS includes password1/password2, which
# blocks true one-click social signup: Google/Facebook/LinkedIn never supply a
# password, so AUTO_SIGNUP would otherwise fall back to allauth's own signup
# form asking the brand-new user to set one anyway. Password auth is never
# offered to social-login users — they always sign back in via the provider.
ACCOUNT_SIGNUP_FIELDS = ["email*", "username*"]

ACCOUNT_ADAPTER = 'accounts.adapters.PublicUsernameAdapter'
SOCIALACCOUNT_ADAPTER = 'accounts.adapters.SocialAccountAdapter'

LINKEDIN_OIDC_SERVER_URL = 'https://www.linkedin.com/oauth'

SOCIALACCOUNT_PROVIDERS = {
    'google': {
        'APP': {
            'client_id': env('GOOGLE_OAUTH_CLIENT_ID'),
            'secret': env('GOOGLE_OAUTH_SECRET'),
            'key': '',
        },
        'SCOPE': ['profile', 'email'],
    },
    'facebook': {
        'APP': {
            'client_id': env('FACEBOOK_OAUTH_CLIENT_ID'),
            'secret': env('FACEBOOK_OAUTH_SECRET'),
            'key': '',
        },
        'FIELDS': ['id', 'first_name', 'last_name', 'name', 'email'],
    },
    # "Sign In with LinkedIn using OpenID Connect": scopes openid/profile/email
    # (allauth's OIDC default), endpoints from LinkedIn's discovery document at
    # https://www.linkedin.com/oauth/.well-known/openid-configuration. LinkedIn's
    # token endpoint takes the secret in the POST body only. Callback:
    # /accounts/oidc/linkedin/login/callback/. The account's uid is the OIDC
    # "sub"; accounts saved under the legacy provider are not linked to it.
    'openid_connect': {
        'APPS': [
            {
                'provider_id': 'linkedin',
                'name': 'LinkedIn',
                'client_id': env('LINKEDIN_OAUTH_CLIENT_ID'),
                'secret': env('LINKEDIN_OAUTH_SECRET'),
                'settings': {
                    'server_url': LINKEDIN_OIDC_SERVER_URL,
                    'token_auth_method': 'client_secret_post',
                },
            },
        ],
    },
}


# --- INTERLINK FOUNDRY ENVIRONMENT GLOBALS ---
SITE_URL = env('SITE_URL')
ADMIN_EMAIL = env('ADMIN_EMAIL')


# --- THIRD-PARTY API INTEGRATIONS & EMBEDDING ENGINES ---
STREAM_API_KEY = env('STREAM_API_KEY').strip()
STREAM_API_SECRET = env('STREAM_API_SECRET').strip()
STREAM_ID_NAMESPACE = env('STREAM_ID_NAMESPACE').strip()
ANTHROPIC_API_KEY = env('ANTHROPIC_API_KEY')
# Explicit ceilings for every Anthropic client (zelda_api/anthropic_client.py)
# instead of the SDK's 10-minute timeout with 2 retries. A web-request call's
# worst case, timeout x (retries + 1), must finish inside GUNICORN_TIMEOUT
# (gunicorn.conf.py, default 60s); pages/tests_request_timeouts.py pins that.
ANTHROPIC_WEB_REQUEST_TIMEOUT_SECONDS = env.float('ANTHROPIC_WEB_REQUEST_TIMEOUT_SECONDS', default=25.0)
ANTHROPIC_WEB_REQUEST_MAX_RETRIES = env.int('ANTHROPIC_WEB_REQUEST_MAX_RETRIES', default=0)
ANTHROPIC_BACKGROUND_TIMEOUT_SECONDS = env.float('ANTHROPIC_BACKGROUND_TIMEOUT_SECONDS', default=120.0)
ANTHROPIC_BACKGROUND_MAX_RETRIES = env.int('ANTHROPIC_BACKGROUND_MAX_RETRIES', default=2)
CRUNCHBASE_API_KEY = env('CRUNCHBASE_API_KEY')
NEWS_API_KEY = env('NEWS_API_KEY')
FIRECRAWL_API_KEY = env('FIRECRAWL_API_KEY').strip()
RESEND_API_KEY = env('RESEND_API_KEY')
COMPANYENRICH_API_KEY = env('COMPANYENRICH_API_KEY').strip()
ZELDA_COMPANYENRICH_REPORTS_ENABLED = env.bool('ZELDA_COMPANYENRICH_REPORTS_ENABLED', default=False)
CORESIGNAL_API_KEY = env('CORESIGNAL_API_KEY').strip()
ZELDA_CORESIGNAL_REPORTS_ENABLED = env.bool('ZELDA_CORESIGNAL_REPORTS_ENABLED', default=False)

# Filed: business-entity records. Empty default on purpose -- the settings
# contract forbids an env() call that is required at import, and an absent key
# must degrade to UNCONFIGURED rather than break startup.
FILED_API_KEY = env('FILED_API_KEY')

# DataForB2B: LinkedIn-derived company data (zelda_api/dataforb2b.py). Server-
# side only; same empty-default contract, so an absent key degrades to
# UNCONFIGURED.
DATA4B2B_API_KEY = env('DATA4B2B_API_KEY')

# Tests must not reach the network, enforced rather than promised. Clearing the
# provider keys does not achieve it: PowerShell's `$env:X = ''` deletes the
# variable and read_env() above puts the real value straight back from .env.
# See config/test_runner.py.
TEST_RUNNER = 'config.test_runner.InterlinkTestRunner'
# DEFAULT_FROM_EMAIL is NOT set here. It is assigned below with a deliberate
# fallback (env -> EMAIL_HOST_USER -> noreply@), and that later assignment
# would overwrite anything set at this point anyway. CI relies on the
# EMAIL_HOST_USER leg: tests assert an admin email reaches the outbox, and
# EmailMessage silently drops blank recipients when the sender is empty.

# --- STRIPE PAYMENT PROCESSING ---
STRIPE_SECRET_KEY = env('STRIPE_SECRET_KEY')
# DEBUG with a live-mode key refuses to start. Local dev must never be able to
# make real Stripe charges. See config/stripe_guard.py.
from config.stripe_guard import refuse_live_stripe_key_in_debug
refuse_live_stripe_key_in_debug(DEBUG, STRIPE_SECRET_KEY)
STRIPE_PUBLISHABLE_KEY = env('STRIPE_PUBLISHABLE_KEY')
STRIPE_WEBHOOK_SECRET = env('STRIPE_WEBHOOK_SECRET')
STRIPE_FOUNDER_PRICE_ID = env('STRIPE_FOUNDER_PRICE_ID')
STRIPE_INVESTOR_PRICE_ID = env('STRIPE_INVESTOR_PRICE_ID')
STRIPE_SELLER_PRICE_ID = env('STRIPE_SELLER_PRICE_ID')
STRIPE_BUYER_PRICE_ID = env('STRIPE_BUYER_PRICE_ID')
STRIPE_FIRM_PRICE_ID = env('STRIPE_FIRM_PRICE_ID')
STRIPE_VALUATION_REPORT_PRICE_ID = env('STRIPE_VALUATION_REPORT_PRICE_ID')
STRIPE_VALUATION_OVERAGE_PRICE_ID = env('STRIPE_VALUATION_OVERAGE_PRICE_ID')
STRIPE_VALUATION_FIRM_OVERAGE_PRICE_ID = env('STRIPE_VALUATION_FIRM_OVERAGE_PRICE_ID')


# --- EMAIL ---
# Which backend sends mail follows from what is configured, so the same code
# runs in dev, CI and production:
#   RESEND_API_KEY set                 -> Resend via django-anymail (production)
#   EMAIL_HOST_USER + _PASSWORD set    -> SMTP (Gmail unless EMAIL_HOST says otherwise)
#   neither                            -> console: mail is printed, never sent
# Django's test runner swaps in its in-memory backend regardless.
#
# Resend replaced Postmark. The Postmark branch is GONE rather than demoted:
# it used to be checked first, so leaving it in place would let a stale
# POSTMARK_SERVER_TOKEN in a deployment keep routing production mail to an
# account nobody watches, while the Resend key sat unused and everything
# looked healthy. Anymail ships the Resend backend already and it needs no
# extra dependency -- it goes through the same requests-based base as Postmark
# did -- so all 13 send sites keep using django.core.mail untouched.
EMAIL_HOST = env.str('EMAIL_HOST', default='smtp.gmail.com')
EMAIL_PORT = env.int('EMAIL_PORT', default=587)
EMAIL_USE_TLS = env.bool('EMAIL_USE_TLS', default=True)
EMAIL_USE_SSL = False
EMAIL_HOST_USER = env('EMAIL_HOST_USER')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD')

if RESEND_API_KEY:
    EMAIL_BACKEND = 'anymail.backends.resend.EmailBackend'
    ANYMAIL = {'RESEND_API_KEY': RESEND_API_KEY}
elif EMAIL_HOST_USER and EMAIL_HOST_PASSWORD:
    EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
else:
    EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'

# The address mail is sent from. Resend only delivers from a verified sender
# signature or domain, so production sets DEFAULT_FROM_EMAIL explicitly.
DEFAULT_FROM_EMAIL = env.str('DEFAULT_FROM_EMAIL', default='') or EMAIL_HOST_USER or 'noreply@interlinkfoundry.com'
# The sender of error and mail_admins() mail. Django's default, root@localhost,
# is not a sender Resend will accept.
SERVER_EMAIL = env.str('SERVER_EMAIL', default='') or DEFAULT_FROM_EMAIL
# Who mail_admins() reaches -- e.g. the Explore moderation alert. Unset, that
# mail silently goes nowhere. Comma-separated addresses; Django 6 deprecates
# (name, address) pairs.
ADMINS = [address.strip() for address in env.list('ADMINS', default=[]) if address.strip()]
# Where the public contact form delivers.
CONTACT_FORM_RECIPIENT = env.str('CONTACT_FORM_RECIPIENT', default='') or ADMIN_EMAIL or DEFAULT_FROM_EMAIL


# ==============================================================================
# LOGGING — console (always) + a rotating file so logs survive restarts.
# Without this, every log line this app already emits via logger.error()/
# logger.warning() throughout matchmaking/zelda_api only ever went to
# console output, which vanishes the moment the process restarts.
# ==============================================================================
# In production the file handler is off: a container's filesystem is discarded
# on every deploy, and several gunicorn workers rotating one file race each
# other. There, logs go to the console (the host collects stdout) and Sentry.
# The file stays a local-dev convenience, on by default only when DEBUG is.
LOG_TO_FILE = env.bool('LOG_TO_FILE', default=DEBUG)
LOG_HANDLERS = ['console', 'file'] if LOG_TO_FILE else ['console']

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{asctime} {levelname} {name} - {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'root': {
        'handlers': LOG_HANDLERS,
        'level': 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': LOG_HANDLERS,
            'level': 'INFO',
            'propagate': False,
        },
    },
}

if LOG_TO_FILE:
    LOGS_DIR = BASE_DIR / 'logs'
    os.makedirs(LOGS_DIR, exist_ok=True)
    LOGGING['handlers']['file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': LOGS_DIR / 'django.log',
        'maxBytes': 10 * 1024 * 1024,  # 10 MB per file
        'backupCount': 5,
        'formatter': 'verbose',
        'encoding': 'utf-8',
    }


# --- ERROR TRACKING (Sentry) ---
# No-op until SENTRY_DSN is set in .env — sign up at sentry.io, create a
# project, and paste its DSN in to actually start receiving error reports.
SENTRY_DSN = env('SENTRY_DSN')
if SENTRY_DSN:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration
    from sentry_sdk.integrations.celery import CeleryIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[
            DjangoIntegration(),
            CeleryIntegration(),
            # Mirrors the LOGGING config above — anything logged at ERROR
            # or above also gets reported to Sentry as an event.
            LoggingIntegration(level=None, event_level='ERROR'),
        ],
        traces_sample_rate=0.1,
        send_default_pii=False,
    )


# ==============================================================================
# PRODUCTION ENVIRONMENT ISOLATION & ENHANCED SECURITY WORKSPACE
# ==============================================================================
if not DEBUG:
    # Route traffic through secure proxy SSL handling mechanisms (Nginx/ALB)
    SECURE_SSL_REDIRECT = env.bool('SECURE_SSL_REDIRECT', default=True)
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    # The host's health check calls the container directly over plain HTTP,
    # with no X-Forwarded-Proto. Redirecting it would still count as healthy
    # (Render accepts 3xx) but would never actually reach Django, so a broken
    # app could pass. The health endpoint answers the check itself instead.
    SECURE_REDIRECT_EXEMPT = [r'^api/v1/zelda/health/$']
    
    # HTTP Strict Transport Security (HSTS) configuration layers
    SECURE_HSTS_SECONDS = env.int('SECURE_HSTS_SECONDS', default=31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    
    # Cookie security defenses against XSS/Session Hijacking
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    
    # Client-side validation header safeguards
    SECURE_CONTENT_TYPE_NOSNIFF = True
