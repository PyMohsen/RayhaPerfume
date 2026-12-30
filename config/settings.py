"""
Django settings for Rayha Perfume project.
"""

import os
import warnings
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

from config.settings_validation import parse_csrf_trusted_origins

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# Load environment variables.
load_dotenv(BASE_DIR / '.env')

def _env_bool(name, default=False):
    """Read a boolean environment value without treating arbitrary text as truthy."""
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ('true', '1', 'yes', 'on')

_SUPPORTED_ENVIRONMENTS = {'development', 'test', 'production'}
_ENVIRONMENT_ALIASES = {
    'dev': 'development',
    'local': 'development',
    'prod': 'production',
    'testing': 'test',
}

# Explicit environment selection. Production must never silently fall back to
# development defaults: DJANGO_ENV is required unless DEBUG is explicitly on.
DJANGO_ENV = os.getenv('DJANGO_ENV', '').strip().lower()
if not DJANGO_ENV:
    if _env_bool('DEBUG', False):
        DJANGO_ENV = 'development'
    else:
        raise ImproperlyConfigured(
            'DJANGO_ENV must be explicitly set to development, test, or production.'
        )
DJANGO_ENV = _ENVIRONMENT_ALIASES.get(DJANGO_ENV, DJANGO_ENV)
if DJANGO_ENV not in _SUPPORTED_ENVIRONMENTS:
    raise ImproperlyConfigured(
        f'Unsupported DJANGO_ENV. Use one of: {", ".join(sorted(_SUPPORTED_ENVIRONMENTS))}.'
    )

ENVIRONMENT = DJANGO_ENV
IS_DEVELOPMENT = ENVIRONMENT == 'development'
IS_TEST = ENVIRONMENT == 'test'
IS_PRODUCTION = ENVIRONMENT == 'production'

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv('SECRET_KEY', '').strip()
_INSECURE_SECRET_MARKERS = (
    'django-insecure',
    'change-this',
    'changeme',
    'change-me',
    'your-secret-key',
)
if not SECRET_KEY:
    if IS_PRODUCTION:
        raise ImproperlyConfigured('SECRET_KEY must be provided in production.')
    SECRET_KEY = 'django-insecure-development-only-do-not-use-in-production'
elif IS_PRODUCTION:
    lowered = SECRET_KEY.lower()
    if len(SECRET_KEY) < 50 or any(marker in lowered for marker in _INSECURE_SECRET_MARKERS):
        raise ImproperlyConfigured(
            'SECRET_KEY is too short or uses an insecure placeholder. '
            'Generate a unique value with at least 50 characters.'
        )

# SECURITY WARNING: don't run with debug turned on in production!
if IS_PRODUCTION:
    if _env_bool('DEBUG', False):
        raise ImproperlyConfigured('DEBUG must be False in production.')
    DEBUG = False
elif IS_TEST:
    DEBUG = False
else:
    DEBUG = _env_bool('DEBUG', True)

_allowed_hosts_env = os.getenv('ALLOWED_HOSTS', '').strip()
if IS_PRODUCTION:
    if not _allowed_hosts_env:
        raise ImproperlyConfigured('ALLOWED_HOSTS must be explicitly set in production.')
    ALLOWED_HOSTS = [host.strip() for host in _allowed_hosts_env.split(',') if host.strip()]
    if not ALLOWED_HOSTS or '*' in ALLOWED_HOSTS:
        raise ImproperlyConfigured('ALLOWED_HOSTS must contain explicit hosts in production.')
else:
    ALLOWED_HOSTS = (
        [host.strip() for host in _allowed_hosts_env.split(',') if host.strip()]
        if _allowed_hosts_env
        else ['localhost', '127.0.0.1', '[::1]']
    )

CSRF_TRUSTED_ORIGINS = parse_csrf_trusted_origins(
    os.getenv('CSRF_TRUSTED_ORIGINS', ''),
    is_production=IS_PRODUCTION,
)

# Set the domain for sitemap and robots.txt links through the environment in other deployments.
SITE_DOMAIN = os.getenv('SITE_DOMAIN', 'rayhaperfume.ir').strip()
SITE_DOMAIN = SITE_DOMAIN.removeprefix('https://').removeprefix('http://').rstrip('/')

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'django.contrib.sitemaps',

    # Third party
    'django_jalali',
    'django_ckeditor_5',

    # Local apps
    'apps.accounts',
    'apps.products',
    'apps.cart',
    'apps.orders',
    'apps.core',
    'apps.magazine',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    'apps.orders.torob_tracking.TorobClidMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                # Custom context processors
                'apps.cart.context_processors.cart_context',
                'apps.core.context_processors.site_settings_context',
                'apps.products.context_processors.categories_context',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Prevent Apache/LiteSpeed SCRIPT_URL/REDIRECT_URL mismatch on Persian URLs
# from leaking the current path into Django's reverse() script prefix.
FORCE_SCRIPT_NAME = os.getenv('FORCE_SCRIPT_NAME', '')

# Database
#
# Test runs are always isolated from the developer's real environment: DB_* is
# never read when DJANGO_ENV=test, so a test can never connect to the persistent
# development or production database. Tests use an in-memory SQLite database,
# which works locally and in CI without extra services.
if IS_TEST:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': ':memory:',
            'USER': '',
            'PASSWORD': '',
            'HOST': '',
            'PORT': '',
            'TEST': {'NAME': ':memory:'},
        }
    }
else:
    DB_ENGINE = os.getenv('DB_ENGINE', '').strip()
    DB_DATABASE = os.getenv('DB_DATABASE', '').strip()
    if IS_PRODUCTION and (not DB_ENGINE or not DB_DATABASE):
        raise ImproperlyConfigured('DB_ENGINE and DB_DATABASE must be provided in production.')

    DATABASES = {
        'default': {
            'ENGINE': DB_ENGINE,
            'NAME': DB_DATABASE,
            'USER': os.getenv('DB_USERNAME'),
            'PASSWORD': os.getenv('DB_PASSWORD'),
            'HOST': os.getenv('DB_HOST'),
            'PORT': os.getenv('DB_PORT'),
        }
    }

# Custom User Model
AUTH_USER_MODEL = 'accounts.CustomUser'

# Authentication backends
AUTHENTICATION_BACKENDS = [
    'apps.accounts.backends.PhoneBackend',
    'django.contrib.auth.backends.ModelBackend',
]

# Login URL
LOGIN_URL = 'accounts:login'
LOGIN_REDIRECT_URL = 'core:home'
LOGOUT_REDIRECT_URL = 'core:home'

# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Internationalization

LANGUAGE_CODE = 'fa'
TIME_ZONE = 'Asia/Tehran'
USE_I18N = True
USE_TZ = True

# Static files (CSS, JavaScript, Images)

STATIC_URL = 'static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / os.getenv('STATIC_ROOT', 'staticfiles')

# Media files (User uploads)

MEDIA_URL = 'media/'
MEDIA_ROOT = BASE_DIR / os.getenv('MEDIA_ROOT', 'media')

# Default primary key field type

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Session settings

SESSION_ENGINE = 'django.contrib.sessions.backends.db'
SESSION_COOKIE_AGE = 60 * 60 * 24 * 30  # 30 days
SESSION_SAVE_EVERY_REQUEST = True

# ============================================
# Security Settings
# ============================================

X_FRAME_OPTIONS = 'SAMEORIGIN'

SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'

SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

# silently serving traffic over plain HTTP or with insecure cookies.
if IS_PRODUCTION:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SESSION_COOKIE_SECURE = True
    # Payment gateways return with a cross-site POST; browsers may omit Lax cookies.
    SESSION_COOKIE_SAMESITE = 'None'
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
elif IS_TEST:
    SECURE_SSL_REDIRECT = False
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
else:
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', False)
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', False)
    CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', False)

# Upload size limit.
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5MB
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5MB

SEP_TERMINAL_ID = os.getenv('SEP_TERMINAL_ID', '').strip()

# TorobPay CPG credentials (leave empty to keep credit payment unavailable).
TOROBPAY_CLIENT_ID = os.getenv('TOROBPAY_CLIENT_ID', '').strip()
TOROBPAY_CLIENT_SECRET = os.getenv('TOROBPAY_CLIENT_SECRET', '').strip()
TOROBPAY_USERNAME = os.getenv('TOROBPAY_USERNAME', '').strip()
TOROBPAY_PASSWORD = os.getenv('TOROBPAY_PASSWORD', '').strip()

# Torob Product API v3 settings (Ed25519 public key from Torob docs).
TOROB_API_VERIFY_TOKEN = _env_bool('TOROB_API_VERIFY_TOKEN', True)
TOROB_ORDER_TRACKING_ENABLED = _env_bool('TOROB_ORDER_TRACKING_ENABLED', True)
TOROB_API_PUBLIC_KEY = os.getenv(
    'TOROB_API_PUBLIC_KEY',
    (
        '-----BEGIN PUBLIC KEY-----\n'
        'MCowBQYDK2VwAyEAt6Mu4T0pBORY11W+QeM35UsmLO3vsf+6yKpFDEImFk0=\n'
        '-----END PUBLIC KEY-----'
    ),
).replace('\\n', '\n').strip()

# SnappPay CPG credentials (leave empty to keep SnappPay unavailable).
SNAPPPAY_BASE_URL = os.getenv('SNAPPPAY_BASE_URL', '').strip().rstrip('/')
SNAPPPAY_CLIENT_ID = os.getenv('SNAPPPAY_CLIENT_ID', '').strip()
SNAPPPAY_CLIENT_SECRET = os.getenv('SNAPPPAY_CLIENT_SECRET', '').strip()
SNAPPPAY_USERNAME = os.getenv('SNAPPPAY_USERNAME', '').strip()
SNAPPPAY_PASSWORD = os.getenv('SNAPPPAY_PASSWORD', '').strip()
# Optional comma-separated types (POSTPAID, INSTALLMENT, FINANCING); empty = all active methods.
SNAPPPAY_PAYMENT_METHOD_TYPES = os.getenv('SNAPPPAY_PAYMENT_METHOD_TYPES', '').strip()
SNAPPPAY_FORCED_PAYMENT_METHOD_TYPES = os.getenv('SNAPPPAY_FORCED_PAYMENT_METHOD_TYPES', '').strip()
SNAPPPAY_RETURN_URL = os.getenv('SNAPPPAY_RETURN_URL', '').strip()
# Optional API key for SnappPay Search product feed (empty = open endpoint).
SNAPPPAY_SEARCH_API_KEY = os.getenv('SNAPPPAY_SEARCH_API_KEY', '').strip()
# Local-only test simulator; strictly disabled whenever DEBUG is False.
SNAPPPAY_MOCK_MODE = (
    not IS_PRODUCTION
    and DEBUG
    and _env_bool('SNAPPPAY_MOCK_MODE', False)
)
if IS_PRODUCTION and _env_bool('SNAPPPAY_MOCK_MODE', False):
    raise ImproperlyConfigured('SNAPPPAY_MOCK_MODE must never be enabled in production.')

# SMS.ir Settings
SMS_API_KEY = os.getenv('SMS_API_KEY', '')
SMS_TEMPLATE_ID = os.getenv('SMS_TEMPLATE_ID', '')

# Google Gemini API (optional, used for perfume attribute percentage estimation)
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '').strip()
GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-3.5-flash-lite').strip()

# OTP codes may only be printed in a local development console when explicitly enabled.
OTP_CONSOLE_DEBUG = False
if IS_DEVELOPMENT:
    OTP_CONSOLE_DEBUG = _env_bool('OTP_CONSOLE_DEBUG', True)
elif IS_PRODUCTION and _env_bool('OTP_CONSOLE_DEBUG', False):
    raise ImproperlyConfigured('OTP_CONSOLE_DEBUG must never be enabled in production.')

# Anonymous payment-result grants. Tokens are bearer capabilities scoped to one
# payment session/direct payment and always expire; they never authenticate a user.
PAYMENT_RESULT_GRANT_ENABLED = _env_bool('PAYMENT_RESULT_GRANT_ENABLED', True)
try:
    PAYMENT_RESULT_GRANT_TTL_MINUTES = int(
        os.getenv('PAYMENT_RESULT_GRANT_TTL_MINUTES', '60')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured('PAYMENT_RESULT_GRANT_TTL_MINUTES must be an integer.') from exc
if PAYMENT_RESULT_GRANT_TTL_MINUTES <= 0:
    raise ImproperlyConfigured('PAYMENT_RESULT_GRANT_TTL_MINUTES must be greater than zero.')

# Coupon reservation rollout and checkout/payment-session timing.
COUPON_RESERVATIONS_ENABLED = _env_bool('COUPON_RESERVATIONS_ENABLED', False)

try:
    COUPON_RESERVATION_TTL_MINUTES = int(
        os.getenv('COUPON_RESERVATION_TTL_MINUTES', '60')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured('COUPON_RESERVATION_TTL_MINUTES must be an integer.') from exc
if COUPON_RESERVATION_TTL_MINUTES <= 0:
    raise ImproperlyConfigured('COUPON_RESERVATION_TTL_MINUTES must be positive.')

try:
    PAYMENT_SESSION_EXPIRY_MINUTES = int(
        os.getenv('PAYMENT_SESSION_EXPIRY_MINUTES', '60')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured('PAYMENT_SESSION_EXPIRY_MINUTES must be an integer.') from exc
if PAYMENT_SESSION_EXPIRY_MINUTES <= 0:
    raise ImproperlyConfigured('PAYMENT_SESSION_EXPIRY_MINUTES must be positive.')

try:
    COUPON_RESERVATION_GRACE_MINUTES = int(
        os.getenv('COUPON_RESERVATION_GRACE_MINUTES', '0')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured('COUPON_RESERVATION_GRACE_MINUTES must be an integer.') from exc
if COUPON_RESERVATION_GRACE_MINUTES < 0:
    raise ImproperlyConfigured('COUPON_RESERVATION_GRACE_MINUTES must be non-negative.')
if COUPON_RESERVATION_GRACE_MINUTES != 0:
    raise ImproperlyConfigured('COUPON_RESERVATION_GRACE_MINUTES must be 0 for the approved no-grace policy.')
if COUPON_RESERVATION_TTL_MINUTES != PAYMENT_SESSION_EXPIRY_MINUTES:
    raise ImproperlyConfigured(
        'COUPON_RESERVATION_TTL_MINUTES and PAYMENT_SESSION_EXPIRY_MINUTES must match to preserve aligned expiry.'
    )

try:
    COUPON_RESERVATION_EXPIRY_BATCH_LIMIT = int(
        os.getenv('COUPON_RESERVATION_EXPIRY_BATCH_LIMIT', '100')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured('COUPON_RESERVATION_EXPIRY_BATCH_LIMIT must be an integer.') from exc
if COUPON_RESERVATION_EXPIRY_BATCH_LIMIT <= 0:
    raise ImproperlyConfigured('COUPON_RESERVATION_EXPIRY_BATCH_LIMIT must be positive.')

# Payment reconciliation windows and the explicit stale-unverified-session policy.
try:
    PAYMENT_RECONCILIATION_MIN_AGE_MINUTES = int(
        os.getenv('PAYMENT_RECONCILIATION_MIN_AGE_MINUTES', '2')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured(
        'PAYMENT_RECONCILIATION_MIN_AGE_MINUTES must be an integer.'
    ) from exc
if PAYMENT_RECONCILIATION_MIN_AGE_MINUTES < 0:
    raise ImproperlyConfigured(
        'PAYMENT_RECONCILIATION_MIN_AGE_MINUTES must be non-negative.'
    )

try:
    PAYMENT_RECONCILIATION_MAX_AGE_MINUTES = int(
        os.getenv('PAYMENT_RECONCILIATION_MAX_AGE_MINUTES', '1440')
    )
except (TypeError, ValueError) as exc:
    raise ImproperlyConfigured(
        'PAYMENT_RECONCILIATION_MAX_AGE_MINUTES must be an integer.'
    ) from exc
if PAYMENT_RECONCILIATION_MAX_AGE_MINUTES < PAYMENT_RECONCILIATION_MIN_AGE_MINUTES:
    raise ImproperlyConfigured(
        'PAYMENT_RECONCILIATION_MAX_AGE_MINUTES must be greater than or equal to '
        'PAYMENT_RECONCILIATION_MIN_AGE_MINUTES.'
    )

# There is deliberately no implicit fallback: reconcile callers must choose
# either to retain stale unverified sessions or to expire them locally under
# the documented evidence preconditions.
if 'STALE_UNVERIFIED_SESSION_POLICY' not in os.environ:
    raise ImproperlyConfigured(
        'STALE_UNVERIFIED_SESSION_POLICY must be explicitly configured as '
        "'retain' or 'expire_local'."
    )
STALE_UNVERIFIED_SESSION_POLICY = os.getenv(
    'STALE_UNVERIFIED_SESSION_POLICY', ''
).strip().lower()
if not STALE_UNVERIFIED_SESSION_POLICY:
    raise ImproperlyConfigured('STALE_UNVERIFIED_SESSION_POLICY must not be empty.')
if STALE_UNVERIFIED_SESSION_POLICY not in {'retain', 'expire_local'}:
    raise ImproperlyConfigured(
        "STALE_UNVERIFIED_SESSION_POLICY must be 'retain' or 'expire_local'."
    )

if IS_PRODUCTION and not PAYMENT_RESULT_GRANT_ENABLED:
    warnings.warn(
        'PAYMENT_RESULT_GRANT_ENABLED is disabled: anonymous payment results will require login.',
        RuntimeWarning,
    )

# Shipping Settings
SHIPPING_COST = 148000  # Shipping cost in toman.
POSTEX_API_KEY = os.getenv('POSTEX_API_KEY', '').strip()
POSTEX_COURIER = os.getenv('POSTEX_COURIER', 'IR_POST').strip()

# Eitaayar notification settings for messages to the Eitaa group.
EITAAYAR_TOKEN = os.getenv('EITAAYAR_TOKEN', '').strip()
EITAAYAR_CHAT_ID = os.getenv('EITAAYAR_CHAT_ID', '').strip()
EITAAYAR_ENABLED = os.getenv('EITAAYAR_ENABLED', 'True').lower() in ('true', '1', 'yes')

# ============================================
# CKEditor 5 Rich Text Editor Settings
# ============================================

CKEDITOR_5_CUSTOM_CSS = 'css/ckeditor5-custom.css'
CK_EDITOR_5_UPLOAD_FILE_VIEW_NAME = 'magazine:admin_upload_image'
CKEDITOR_5_MAX_FILE_SIZE = 5
CKEDITOR_5_UPLOAD_FILE_TYPES = ['jpg', 'jpeg', 'png', 'webp', 'gif']

CKEDITOR_5_CUSTOM_COLOR_PALETTE = [
    {'color': '#111827', 'label': 'مشکی اصلی'},
    {'color': '#374151', 'label': 'خاکستری تیره'},
    {'color': '#6B7280', 'label': 'خاکستری متوسط'},
    {'color': '#9CA3AF', 'label': 'خاکستری روشن'},
    {'color': '#C5A880', 'label': 'طلایی ملایم'},
    {'color': '#8B5E34', 'label': 'قهوه‌ای عطری'},
    {'color': '#DC2626', 'label': 'قرمز'},
    {'color': '#2563EB', 'label': 'آبی'},
    {'color': '#059669', 'label': 'سبز'},
    {'color': '#D97706', 'label': 'نارنجی'},
    {'color': '#7C3AED', 'label': 'بنفش'},
    {'color': '#FFFFFF', 'label': 'سفید'},
]

CKEDITOR_5_CONFIGS = {
    'default': {
        'toolbar': [
            'heading', '|', 'bold', 'italic', 'link',
            'bulletedList', 'numberedList', 'blockQuote',
        ],
        'language': 'fa',
    },
    'extends': {
        'blockToolbar': [
            'paragraph', 'heading1', 'heading2', 'heading3',
            '|',
            'bulletedList', 'numberedList',
            '|',
            'blockQuote',
        ],
        'toolbar': [
            'heading', '|',
            'bold', 'italic', 'underline', 'strikethrough', 'subscript', 'superscript', 'code', 'highlight', '|',
            'fontSize', 'fontColor', 'fontBackgroundColor', '|',
            'alignment', '|',
            'link', 'bulletedList', 'numberedList', 'todoList', '|',
            'outdent', 'indent', '|',
            'blockQuote', 'insertTable', 'horizontalLine', '|',
            'removeFormat', 'sourceEditing', '|',
            'undo', 'redo',
        ],
        'heading': {
            'options': [
                {'model': 'paragraph', 'title': 'پاراگراف', 'class': 'ck-heading_paragraph'},
                {'model': 'heading1', 'view': 'h1', 'title': 'تیتر ۱ (H1)', 'class': 'ck-heading_heading1'},
                {'model': 'heading2', 'view': 'h2', 'title': 'تیتر ۲ (H2)', 'class': 'ck-heading_heading2'},
                {'model': 'heading3', 'view': 'h3', 'title': 'تیتر ۳ (H3)', 'class': 'ck-heading_heading3'},
                {'model': 'heading4', 'view': 'h4', 'title': 'تیتر ۴ (H4)', 'class': 'ck-heading_heading4'},
            ]
        },
        'table': {
            'contentToolbar': [
                'tableColumn', 'tableRow', 'mergeTableCells',
                'tableProperties', 'tableCellProperties',
            ],
            'tableProperties': {
                'borderColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
                'backgroundColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            },
            'tableCellProperties': {
                'borderColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
                'backgroundColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            }
        },
        'fontColor': {
            'colors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            'columns': 6,
        },
        'fontBackgroundColor': {
            'colors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            'columns': 6,
        },
        'link': {
            'addTargetToExternalLinks': True,
            'defaultProtocol': 'https://',
        },
        'language': 'fa',
    },
    'magazine': {
        'extraPlugins': ['callback:rayhaMagazineEditorPlugin'],
        'toolbar': {
            'items': [
                'heading', '|',
                'bold', 'italic', 'underline', 'strikethrough', 'code', '|',
                'fontColor', 'fontBackgroundColor', 'highlight', '|',
                'alignment', '|',
                'bulletedList', 'numberedList', 'outdent', 'indent', '|',
                'link', 'insertImage', 'insertTable', 'blockQuote', 'mediaEmbed', 'horizontalLine', 'codeBlock', '|',
                'removeFormat', 'findAndReplace', 'showBlocks', 'sourceEditing', '|',
                'undo', 'redo',
            ],
            'shouldNotGroupWhenFull': True,
        },
        'heading': {
            'options': [
                {'model': 'paragraph', 'title': 'پاراگراف', 'class': 'ck-heading_paragraph'},
                {'model': 'heading2', 'view': 'h2', 'title': 'تیتر ۲ (H2)', 'class': 'ck-heading_heading2'},
                {'model': 'heading3', 'view': 'h3', 'title': 'تیتر ۳ (H3)', 'class': 'ck-heading_heading3'},
                {'model': 'heading4', 'view': 'h4', 'title': 'تیتر ۴ (H4)', 'class': 'ck-heading_heading4'},
            ]
        },
        'image': {
            'resizeUnit': '%',
            'toolbar': [
                'imageStyle:inline',
                'imageStyle:block',
                'imageStyle:side',
                '|',
                'imageStyle:alignRight',
                'imageStyle:alignCenter',
                'imageStyle:alignLeft',
                '|',
                'resizeImage',
                'toggleImageCaption',
                'imageTextAlternative',
                'linkImage',
            ],
        },
        'table': {
            'contentToolbar': [
                'tableColumn', 'tableRow', 'mergeTableCells', 'toggleTableHeaderRow',
                'toggleTableCaption', 'tableProperties', 'tableCellProperties',
            ],
            'tableProperties': {
                'borderColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
                'backgroundColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            },
            'tableCellProperties': {
                'borderColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
                'backgroundColors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            },
        },
        'fontColor': {
            'colors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            'columns': 6,
        },
        'fontBackgroundColor': {
            'colors': CKEDITOR_5_CUSTOM_COLOR_PALETTE,
            'columns': 6,
        },
        'link': {
            'addTargetToExternalLinks': True,
            'defaultProtocol': 'https://',
        },
        'htmlSupport': {
            'allow': [
                {
                    'name': 'aside',
                    'classes': ['editorial-callout', 'editorial-callout--tip', 'editorial-callout--warning', 'editorial-callout--quote'],
                    'attributes': ['data-callout'],
                },
                {
                    'name': 'div',
                    'classes': [
                        'editorial-media-text', 'editorial-media-text__media', 'editorial-media-text__body',
                        'editorial-cta-block', 'editorial-video-frame',
                    ],
                    'attributes': ['data-layout', 'data-cta-style'],
                },
                {
                    'name': 'figure',
                    'classes': ['editorial-video'],
                    'attributes': ['data-video-url', 'data-caption', 'data-video-provider'],
                },
                {
                    'name': 'a',
                    'classes': ['editorial-cta-btn', 'editorial-cta-btn--primary', 'editorial-cta-btn--gold', 'editorial-cta-btn--outline'],
                    'attributes': ['href', 'target', 'rel'],
                },
                {
                    'name': 'p',
                    'classes': ['editorial-callout-title'],
                },
                {
                    'name': 'span',
                    'classes': True,
                },
            ],
        },
        'language': {
            'ui': 'fa',
            'content': 'fa',
        },
    }
}

