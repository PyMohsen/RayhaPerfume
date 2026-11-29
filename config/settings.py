"""
Django settings for Rayha Perfume project.
"""

import os
import sys
import warnings
from pathlib import Path

from dotenv import load_dotenv

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

# بارگذاری متغیرهای محیطی
load_dotenv(BASE_DIR / '.env')

# SECURITY WARNING: keep the secret key used in production secret!
SECRET_KEY = os.getenv('SECRET_KEY', 'django-insecure-change-this-in-production')

# SECURITY WARNING: don't run with debug turned on in production!
DEBUG = os.getenv('DEBUG', 'True').lower() in ('true', '1', 'yes')

ALLOWED_HOSTS = os.getenv('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

# دامنهٔ اصلی برای لینک sitemap و robots.txt؛ در استقرارهای دیگر با env عوض شود.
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
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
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


# Database

DATABASES = {
    'default': {
        'ENGINE': os.getenv('DB_ENGINE'),
        'NAME': os.getenv('DB_DATABASE'),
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

# محافظت در برابر Clickjacking
X_FRAME_OPTIONS = 'SAMEORIGIN'

# هدرهای امنیتی
SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True

# تنظیمات امنیتی Cookie
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'

# تنظیمات Referrer-Policy برای درگاه‌های پرداخت
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'

# تنظیمات امنیتی مخصوص Production (فقط وقتی DEBUG=False و خارج از تست‌ها)
if not DEBUG and 'test' not in sys.argv:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SESSION_COOKIE_SECURE = True
    # Payment gateways return with a cross-site POST; browsers may omit Lax cookies.
    SESSION_COOKIE_SAMESITE = 'None'
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

# محدودیت سایز آپلود فایل
FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5MB
DATA_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024  # 5MB


# SEP settings. دریافت ترمینال واقعی از SEP و ثبت IP سرور نزد پذیرنده الزامی است.
SEP_TERMINAL_ID = os.getenv('SEP_TERMINAL_ID', '').strip()

# TorobPay CPG credentials (leave empty to keep credit payment unavailable).
TOROBPAY_CLIENT_ID = os.getenv('TOROBPAY_CLIENT_ID', '').strip()
TOROBPAY_CLIENT_SECRET = os.getenv('TOROBPAY_CLIENT_SECRET', '').strip()
TOROBPAY_USERNAME = os.getenv('TOROBPAY_USERNAME', '').strip()
TOROBPAY_PASSWORD = os.getenv('TOROBPAY_PASSWORD', '').strip()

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
# Local-only test simulator; strictly disabled whenever DEBUG is False.
SNAPPPAY_MOCK_MODE = DEBUG and (
    os.getenv('SNAPPPAY_MOCK_MODE', 'False').strip().lower() in ('true', '1', 'yes')
)


# SMS.ir Settings
SMS_API_KEY = os.getenv('SMS_API_KEY', '')
SMS_TEMPLATE_ID = os.getenv('SMS_TEMPLATE_ID', '')


# Shipping Settings
SHIPPING_COST = 148000  # هزینه ارسال به تومان
POSTEX_API_KEY = os.getenv('POSTEX_API_KEY', '').strip()
POSTEX_COURIER = os.getenv('POSTEX_COURIER', 'IR_POST').strip()


# Eitaayar Notification Settings (وب‌سرویس ارسال پیام و اعلان به گروه ایتا)
EITAAYAR_TOKEN = os.getenv('EITAAYAR_TOKEN', '').strip()
EITAAYAR_CHAT_ID = os.getenv('EITAAYAR_CHAT_ID', '').strip()
EITAAYAR_ENABLED = os.getenv('EITAAYAR_ENABLED', 'True').lower() in ('true', '1', 'yes')


# ============================================
# CKEditor 5 Rich Text Editor Settings
# ============================================

CKEDITOR_5_CUSTOM_CSS = 'css/ckeditor5-custom.css'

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
    }
}

