<div align="center">

# 🌸 Rayha Perfume | عطر رایحا

**A full-featured, production-hardened Django e-commerce platform & editorial magazine for luxury perfumes.**  
**پلتفرم جامع و ایمن فروشگاه اینترنتی و مجله تخصصی عطر و ادکلن بر پایه جنگو**

[![Django](https://img.shields.io/badge/Django-5.2.4-092E20?style=for-the-badge&logo=django&logoColor=white)](https://www.djangoproject.com/)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![CKEditor 5](https://img.shields.io/badge/CKEditor-5-0287D0?style=for-the-badge&logo=ckeditor&logoColor=white)](https://ckeditor.com/)
[![Jalali](https://img.shields.io/badge/Calendar-Jalali%20(Shamsi)-C5A880?style=for-the-badge)](#)
[![RTL](https://img.shields.io/badge/UI-Persian%20RTL-8B5E34?style=for-the-badge)](#)

[**English Documentation**](#-english-documentation) • [**مستندات فارسی**](#-مستندات-فارسی)

</div>

---

## Table of Contents | فهرست مطالب

- [English Documentation](#-english-documentation)
  - [Overview](#overview)
  - [Key Features](#key-features)
  - [Tech Stack](#tech-stack)
  - [Project Structure](#project-structure)
  - [Getting Started](#getting-started)
  - [Environment Variables](#environment-variables)
  - [Management Commands](#management-commands)
  - [Testing](#testing)
  - [Security & Production Readiness](#security--production-readiness)
- [مستندات فارسی](#-مستندات-فارسی)
  - [معرفی پروژه](#معرفی-پروژه)
  - [قابلیت‌های کلیدی](#قابلیتهای-کلیدی)
  - [تکنولوژی‌های استفاده‌شده](#تکنولوژیهای-استفادهشده)
  - [ساختار پروژه](#ساختار-پروژه)
  - [راه‌اندازی و نصب](#راهاندازی-و-نصب)
  - [متغیرهای محیطی](#متغیرهای-محیطی)
  - [دستورات مدیریتی](#دستورات-مدیریتی)
  - [اجرای تست‌ها](#اجرای-تستها)
  - [امنیت و آماده‌سازی محیط عملیاتی](#امنیت-و-آمادهسازی-محیط-عملیاتی)

---

# 🇬🇧 English Documentation

## Overview

**Rayha Perfume** is a modern, RTL-first e-commerce web application built with **Django 5.2** for selling perfumes in Iran. Beyond a standard online store, it features a deep olfactory product profiling system, a typo-tolerant Persian/English smart search engine, multi-gateway payments (SEP, TorobPay, SnappPay), an immutable checkout & coupon-accounting ledger, a standalone direct-payment portal (`/pay/`), Postex parcel tracking, real-time Eitaa group notifications, and an editorial fragrance magazine with a customized CKEditor 5 studio.

---

## Key Features

### 🛍️ Storefront & Perfume Catalog (`apps.products`)
- **Rich Olfactory Profiling**: Products support weighted attribute scores (0–100%) across:
  - **Scents** (with custom HEX colors for interactive visual charts)
  - **Seasons** (Spring, Summer, Fall, Winter)
  - **Tastes** (Sweet, Bitter, Spicy, etc.)
  - **Natures** (Warm, Cool, Moderate)
- **Fragrance Pyramid**: Structured **Top**, **Middle**, and **Base** notes with images and descriptions.
- **Technical Specs**: Longevity, sillage, gender suitability percentages (male/female), and scent families.
- **Variants & Inventory**: Volume variants (`50ml`, `100ml`) with independent price, discount percentage, stock count, and unique SKU; smart default/display variant selection.
- **Media Gallery**: Primary & hover secondary images with ordering and alt-text support.
- **Category Browsing & Filtering**: Filter by gender, nature, taste, and Persian/English Unicode slugs.
- **Reviews & Wishlist**: Moderated nested product reviews (replies + review likes) and per-user wishlists.
- **View Counter & Dynamic SEO Meta**: Automatic view tracking and sanitized 140–160 char meta descriptions.

### 🔎 Smart Search Engine (`apps.products.search`)
- **Persian & Arabic Normalization**: Unifies characters (`ي/ی`, `ك/ک`, `آ/أ/إ/ا`, `ة/ۀ/ه`), strips diacritics, handles ZWNJ (`نیم‌فاصله`), and normalizes Persian/Arabic numerals.
- **Phonetic & Typo Tolerance**: Phonetic letter mapping for common Persian spelling variations and ranked matching.
- **Live Search API**: Fast autocomplete endpoint at `/products/api/live-search/` plus full search page at `/products/search/`.

### 🛒 Shopping Cart (`apps.cart`)
- Session-backed cart with a global template context processor.
- Add, update quantity, remove, and clear endpoints with live UI integration (`static/js/cart.js`).

### 💳 Multi-Gateway Payments & Direct Pay (`apps.orders`)
- **Three Iranian Payment Gateways**:
  - **SEP (Saman Electronic Payment)** bank gateway.
  - **TorobPay** credit payment (CPG).
  - **SnappPay** 4-installment & credit payment (CPG) with live eligibility check (`/orders/snapppay/eligible/`) and a strict dev-only mock gateway simulator (`SNAPPPAY_MOCK_MODE`).
- **Standalone Direct Payment (`/pay/`)**: Dedicated payment portal with SnappPay eligibility check, callback verification, and result page using tracking numbers.
- **Anonymous Payment Result Grants**: Time-limited, scoped bearer capability tokens (`PaymentResultGrant`) so anonymous/cross-site gateway callbacks can safely view payment results without authenticating the user.
- **Payment Reconciliation & Recovery**: Automatic verification of pending SnappPay/TorobPay sessions via management command and configurable `STALE_UNVERIFIED_SESSION_POLICY` (`retain` or `expire_local`).

### 🧾 Orders, Returns & Coupon Accounting (`apps.orders`)
- **Complete Order Lifecycle**: `processing` → `shipped` → `delivered` → `return_requested` / `cancelled` / `refunded`.
- **Return Requests**: Users can submit return requests with a reason and image upload (stored under UUID-renamed paths to prevent path traversal) and can cancel pending return requests.
- **Postex Live Tracking**: Cached parcel tracking events fetched from the Postex API (`apps/orders/postex.py`).
- **Coupon System**: Percentage discounts with optional max cap, minimum order amount, usage limits, and reservation support (`COUPON_RESERVATIONS_ENABLED`).
- **Financial & Accounting Integrity**:
  - **Immutable `CheckoutSnapshot`** records (blocks updates/deletes/bulk creation).
  - **Append-only ledgers & audit logs** (`CouponAccountingAuditLog`, `CouponAccountingCase`, `PaymentReconciliationCase`, `FinancialEvidence`, `PaymentRefund`, `PaymentVoid`, `ReturnInspection`, `ReturnInspectionEvidence`, `InventoryRestorationRecord`).
  - Strict database `CheckConstraint` and `UniqueConstraint` rules for order items, inspected quantities, and restored inventory.

### 👤 User Accounts & OTP Auth (`apps.accounts`)
- **Phone-First Authentication**: Custom user model (`CustomUser`) using 11-digit Iranian mobile numbers as `USERNAME_FIELD`.
- **SMS OTP Login**: 5-digit expiring codes (2-minute TTL) integrated with **SMS.ir**, with masked phone numbers in logs and optional dev-only console debug mode.
- **Profile & Addresses**: Avatar upload, profile completion flow, multiple saved shipping addresses backed by a local dataset of Iranian provinces & cities (`apps/accounts/data/iran_provinces_cities.json`).
- **Order History**: Dedicated customer dashboard for tracking past and active orders.

### 📰 Editorial Fragrance Magazine (`apps.magazine`)
- **Full Content Platform**: Articles with `draft`, `published`, `scheduled`, and `archived` statuses, featured/recommended flags, authors, categories, tags, and external reference sources.
- **Custom CKEditor 5 Studio**: Configured for Persian RTL with a custom plugin (`rayhaMagazineEditorPlugin`) supporting:
  - Embedded **perfume product cards** (live staff search API `/magazine/api/admin/perfumes/`)
  - Editorial **callouts** (tip, warning, quote), **media-text layouts**, **CTA blocks**, and **video embeds** (Aparat, YouTube, Vimeo)
  - Custom image upload endpoint (`/magazine/api/admin/upload-image/`) with size/type validation and dimension storage to prevent CLS.
- **HTML Sanitization & Reading Time**: Automatic server-side HTML sanitization and estimated reading time calculation (with manual override).
- **Engagement**: Moderated nested comments (supporting registered users and guests), article likes (user or session-based), and user reading-list bookmarks.
- **Full SEO Controls**: Per-article SEO title, meta description, focus keyword, canonical URL, Open Graph metadata, and `index`/`noindex` toggle.

### 🏠 Core Pages, SEO & Notifications (`apps.core` & `apps.orders.eitaayar`)
- **Singleton Site Settings**: Logo, favicon, contact info, social links (Instagram, Telegram, WhatsApp), rich-text *About Us* and *Return Policy*, and global meta tags.
- **Homepage Sliders**: Ordered, toggleable hero banners.
- **Categorized FAQ**: Icon-supported FAQ categories and CKEditor-powered answers.
- **Contact Form**: Stored in DB with read/unread admin status.
- **SEO Routes**: Dynamic `sitemap.xml` (static pages, perfumes, magazine home/articles/categories/tags), `robots.txt`, and root favicon/webmanifest routes.
- **Eitaa Notifications (Eitaayar API)**: Jalali-formatted order and alert notifications sent asynchronously to an Eitaa group/channel.
- **Persian Typography & Admin**: Custom `RaviFaNum` WOFF2 font, Jalali dates (`django-jalali` / `jdatetime`), and localized Django Admin (`پنل مدیریت عطر رایحا`).

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Backend** | Python 3.11+, Django 5.2.4 |
| **Database** | SQLite (dev/test in-memory), PostgreSQL (`psycopg2-binary`), MySQL (`PyMySQL`) |
| **Rich Text & Media** | `django-ckeditor-5`, `Pillow` |
| **Localization** | `django-jalali`, `jdatetime`, `jalali_core`, `tzdata` (`Asia/Tehran`, `fa`) |
| **Security & Config** | `django-ratelimit`, `python-dotenv`, strict env validation |
| **Integrations** | SEP, TorobPay, SnappPay, SMS.ir, Postex Tracking API, Eitaayar API |
| **Frontend** | Django Templates, Vanilla JS (modular), Custom CSS, RaviFaNum WOFF2 |

---

## Project Structure

```text
RayhaPerfume/
├── config/                    # Project settings, URLs, WSGI/ASGI, env validators
│   ├── settings.py
│   ├── settings_validation.py
│   └── urls.py
├── apps/
│   ├── accounts/              # Custom phone user, SMS OTP auth, addresses & Iran cities JSON
│   ├── cart/                  # Session-based shopping cart & context processor
│   ├── core/                  # SiteSettings, sliders, categorized FAQ, contact, sitemaps, robots.txt
│   ├── magazine/              # Editorial articles, custom CKEditor 5, comments, likes, bookmarks, SEO
│   ├── orders/                # Orders, SEP/TorobPay/SnappPay, /pay/, coupons, ledgers, Postex, Eitaayar
│   │   └── management/commands/
│   │       ├── check_pending_payments.py
│   │       ├── expire_coupon_reservations.py
│   │       ├── purge_expired_payment_result_grants.py
│   │       └── test_eitaa.py
│   └── products/              # Perfumes, weighted olfactory profile, notes, variants, smart search, reviews
├── templates/                 # Base layout, partials, app templates, admin overrides, 404, sitemap
├── static/                    # CSS, modular JS (cart, OTP, live search, chart, editor), RaviFaNum fonts
├── requirements.txt
└── manage.py
```

---

## Getting Started

### 1. Clone the repository & create a virtual environment
```bash
git clone <repository-url>
cd RayhaPerfume
python -m venv venv
```

Activate the environment:
- **Windows (PowerShell):** `venv\Scripts\Activate.ps1`
- **Linux / macOS:** `source venv/bin/activate`

### 2. Install dependencies
```bash
pip install -r requirements.txt
```

### 3. Configure environment variables
Create a `.env` file in the project root (see [Environment Variables](#environment-variables) below).

Minimal example for local development:
```env
DJANGO_ENV=development
DEBUG=True
SECRET_KEY=your-local-development-secret-key
ALLOWED_HOSTS=localhost,127.0.0.1
DB_ENGINE=django.db.backends.sqlite3
DB_DATABASE=db.sqlite3
STALE_UNVERIFIED_SESSION_POLICY=retain
OTP_CONSOLE_DEBUG=True
```

### 4. Run migrations & create a superuser
```bash
python manage.py migrate
python manage.py createsuperuser
```

### 5. Collect static files & run the development server
```bash
python manage.py runserver
```

Visit `http://127.0.0.1:8000/` for the storefront and `http://127.0.0.1:8000/admin/` for the Persian admin panel.

---

## Environment Variables

| Category | Variable | Description |
| :--- | :--- | :--- |
| **Core** | `DJANGO_ENV` | `development`, `test`, or `production` (required unless `DEBUG=True`) |
| | `DEBUG` | Must be `False` in production |
| | `SECRET_KEY` | Min 50 chars, non-placeholder required in production |
| | `ALLOWED_HOSTS` | Comma-separated hosts (wildcards forbidden in production) |
| | `CSRF_TRUSTED_ORIGINS` | Comma-separated absolute `https://` origins in production |
| | `SITE_DOMAIN` | Canonical domain for `sitemap.xml` / `robots.txt` (default: `rayhaperfume.ir`) |
| | `FORCE_SCRIPT_NAME` | Optional prefix override for Apache/LiteSpeed Persian URLs |
| **Database** | `DB_ENGINE`, `DB_DATABASE`, `DB_USERNAME`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Database config (ignored when `DJANGO_ENV=test`, which uses in-memory SQLite) |
| **Static/Media** | `STATIC_ROOT`, `MEDIA_ROOT` | Relative paths under project root (defaults: `staticfiles`, `media`) |
| **SEP** | `SEP_TERMINAL_ID` | Saman Electronic Payment terminal ID |
| **TorobPay** | `TOROBPAY_CLIENT_ID`, `TOROBPAY_CLIENT_SECRET`, `TOROBPAY_USERNAME`, `TOROBPAY_PASSWORD` | TorobPay CPG credentials |
| **SnappPay** | `SNAPPPAY_BASE_URL`, `SNAPPPAY_CLIENT_ID`, `SNAPPPAY_CLIENT_SECRET`, `SNAPPPAY_USERNAME`, `SNAPPPAY_PASSWORD` | SnappPay CPG credentials |
| | `SNAPPPAY_PAYMENT_METHOD_TYPES`, `SNAPPPAY_FORCED_PAYMENT_METHOD_TYPES`, `SNAPPPAY_RETURN_URL` | Optional SnappPay payment method & return URL settings |
| | `SNAPPPAY_MOCK_MODE` | Local dev simulator (strictly forbidden in production) |
| **SMS.ir / OTP** | `SMS_API_KEY`, `SMS_TEMPLATE_ID` | SMS.ir verification API credentials |
| | `OTP_CONSOLE_DEBUG` | Print OTP to console in dev only (forbidden in production) |
| **Checkout & Reconciliation** | `STALE_UNVERIFIED_SESSION_POLICY` | **Required:** `retain` or `expire_local` |
| | `PAYMENT_RESULT_GRANT_ENABLED`, `PAYMENT_RESULT_GRANT_TTL_MINUTES` | Scoped anonymous payment-result tokens (default: `True`, `60`) |
| | `COUPON_RESERVATIONS_ENABLED` | Enable coupon reservation flow (default: `False`) |
| | `COUPON_RESERVATION_TTL_MINUTES`, `PAYMENT_SESSION_EXPIRY_MINUTES` | Must match (default: `60`) |
| | `COUPON_RESERVATION_GRACE_MINUTES` | Must be `0` (no-grace policy) |
| | `PAYMENT_RECONCILIATION_MIN_AGE_MINUTES`, `PAYMENT_RECONCILIATION_MAX_AGE_MINUTES` | Reconciliation window (defaults: `2`, `1440`) |
| **Shipping & Alerts** | `POSTEX_API_KEY`, `POSTEX_COURIER` | Postex tracking API (default courier: `IR_POST`) |
| | `EITAAYAR_TOKEN`, `EITAAYAR_CHAT_ID`, `EITAAYAR_ENABLED` | Eitaa group notification settings |

---

## Management Commands

```bash
# Reconcile pending SnappPay/TorobPay payments, apply stale-session policy & expire due reservations
python manage.py check_pending_payments

# Expire due coupon reservations (supports --dry-run and --limit)
python manage.py expire_coupon_reservations --dry-run

# Safely delete expired anonymous payment result grants
python manage.py purge_expired_payment_result_grants --dry-run

# Verify Eitaayar integration and send a test message
python manage.py test_eitaa --text="Test message from Rayha Perfume"
```

---

## Testing

When `DJANGO_ENV=test`, the project automatically isolates tests on an **in-memory SQLite database** without touching development or production `DB_*` settings.

```bash
# Windows PowerShell
$env:DJANGO_ENV="test"; $env:STALE_UNVERIFIED_SESSION_POLICY="retain"; python manage.py test

# Linux / macOS
DJANGO_ENV=test STALE_UNVERIFIED_SESSION_POLICY=retain python manage.py test
```

The suite covers security hardening, smart search, product olfactory profiling, Eitaayar notifications, coupon accounting, immutable snapshots, verified payment finalization, SnappPay discount updates, and expiry reconciliation.

---

## Security & Production Readiness

- Enforces explicit `DJANGO_ENV`, strong `SECRET_KEY` (≥ 50 chars), non-wildcard `ALLOWED_HOSTS`, and HTTPS-only `CSRF_TRUSTED_ORIGINS` in production.
- Hardens HTTP & cookies in production (`SECURE_SSL_REDIRECT`, 1-year HSTS with preload, `HttpOnly`, `Secure`, `SameSite=None` on session cookie for cross-site payment gateway callbacks).
- Strictly blocks `DEBUG=True`, `OTP_CONSOLE_DEBUG=True`, and `SNAPPPAY_MOCK_MODE=True` in production.
- Uses UUID-based upload paths for return images to prevent path traversal, and enforces a 5 MB upload limit.
- Server-side HTML sanitization for all magazine article content.
- Phone numbers are masked in logs and string representations; tracking URLs containing customer codes are omitted from warning logs.

---
---

# 🇮🇷 مستندات فارسی

<div dir="rtl">

## معرفی پروژه

**عطر رایحا (Rayha Perfume)** یک پلتفرم جامع و مدرن **فروشگاه اینترنتی و مجله تخصصی عطر و ادکلن** بر پایه **Django 5.2** است که با تمرکز کامل بر زبان فارسی، طراحی راست‌به‌چپ (RTL)، امنیت سطح عملیاتی و یکپارچگی مالی پیاده‌سازی شده است. این پروژه علاوه بر امکانات کامل فروشگاهی، دارای پروفایل بویایی وزن‌دار برای هر عطر، موتور جستجوی هوشمند فارسی/انگلیسی با اصلاح خطای تایپی، اتصال هم‌زمان به درگاه‌های سپ، ترب‌پی و اسنپ‌پی، پرتال پرداخت مستقیم (`/pay/`)، سیستم حسابداری و رزرو تغییرناپذیر کد تخفیف، پیگیری مرسوله از طریق پستکس، اعلان خودکار در پیام‌رسان ایتا و استودیوی ویرایشگر اختصاصی CKEditor 5 برای مجله است.

---

## قابلیت‌های کلیدی

### 🛍️ ویترین فروشگاه و کاتالوگ تخصصی عطر (`apps.products`)
- **پروفایل بویایی وزن‌دار (۰ تا ۱۰۰٪)**: ثبت و نمایش درصد شدت ویژگی‌ها برای هر عطر شامل:
  - **رایحه‌ها** (با کد رنگ HEX اختصاصی برای نمودارهای تعاملی)
  - **فصل‌های مناسب** (بهار، تابستان، پاییز، زمستان)
  - **طعم‌ها** (شیرین، تلخ، تند و...)
  - **طبع‌ها** (گرم، سرد، معتدل)
- **هرم بویایی کامل**: مدیریت نوت‌های **آغازی (Top)**، **میانی (Middle)** و **پایانی (Base)** همراه با تصویر و توضیحات.
- **مشخصات فنی**: ماندگاری، پراکندگی (پخش بو)، درصد تناسب مردانه/زنانه و گروه‌های بویایی.
- **واریانت‌ها و موجودی**: پشتیبانی از حجم‌های مختلف (`۵۰` و `۱۰۰` میلی‌لیتر) با قیمت، درصد تخفیف، موجودی و کد `SKU` مجزا و انتخاب هوشمند واریانت نمایشی/پیش‌فرض.
- **گالری تصاویر**: پشتیبانی از تصویر اصلی، تصویر دوم (نمایش هنگام هاور روی کارت محصول)، ترتیب نمایش و متن جایگزین (`Alt Text`).
- **دسته‌بندی و فیلتر**: مرور محصولات بر اساس جنسیت، طبع و طعم با پشتیبانی از اسلاگ‌های فارسی و انگلیسی.
- **نظرات و علاقه‌مندی‌ها**: ثبت دیدگاه با قابلیت پاسخ‌دهی تودرتو (Reply)، تأیید مدیریتی، لایک نظرات و لیست علاقه‌مندی‌های کاربر.
- **آمار بازدید و سئوی هوشمند**: شمارش بازدید و تولید خودکار توضیحات متای استاندارد (۱۴۰ تا ۱۶۰ کاراکتر بدون تگ HTML).

### 🔎 موتور جستجوی هوشمند (`apps.products.search`)
- **نرمال‌سازی فارسی و عربی**: یکسان‌سازی حروف (`ي/ی`، `ك/ک`، `آ/أ/إ/ا`، `ة/ۀ/ه`)، حذف اعراب، مدیریت نیم‌فاصله و تبدیل ارقام فارسی/عربی.
- **تحمل غلط املایی و آوایی**: نگاشت حروف هم‌صدای فارسی و رتبه‌بندی هوشمند نتایج.
- **جستجوی زنده (Live Search)**: API سریع پیشنهاد خودکار در مسیر `/products/api/live-search/` و صفحه جستجوی کامل در `/products/search/`.

### 🛒 سبد خرید (`apps.cart`)
- سبد خرید مبتنی بر Session با `context processor` سراسری در تمام صفحات.
- افزودن، ویرایش تعداد، حذف آیتم و خالی کردن سبد خرید همراه با تعامل پویا در سمت کاربر (`static/js/cart.js`).

### 💳 درگاه‌های پرداخت چندگانه و پرداخت مستقیم (`apps.orders`)
- **پشتیبانی از سه درگاه پرداخت ایرانی**:
  - **درگاه بانکی سپ (SEP)**
  - **ترب‌پی (TorobPay)** — پرداخت اعتباری
  - **اسنپ‌پی (SnappPay)** — پرداخت ۴ قسطه و اعتباری همراه با بررسی زنده واجد شرایط بودن (`/orders/snapppay/eligible/`) و شبیه‌ساز محلی مخصوص توسعه (`SNAPPPAY_MOCK_MODE`).
- **پرتال پرداخت مستقیم (`/pay/`)**: مسیر مستقل پرداخت سریع همراه با استعلام اسنپ‌پی، کال‌بک و صفحه نتیجه با کد پیگیری.
- **توکن دسترسی امن به نتیجه پرداخت (`PaymentResultGrant`)**: امکان مشاهده امن نتیجه پرداخت برای کاربران مهمان یا در بازگشت‌های Cross-Site درگاه با توکن‌های زمان‌دار و محدود به یک نشست.
- **تطبیق خودکار تراکنش‌ها (Reconciliation)**: بررسی خودکار پرداخت‌های معلق اسنپ‌پی و ترب‌پی و سیاست صریح مدیریت نشست‌های قدیمی (`retain` یا `expire_local`).

### 🧾 مدیریت سفارش، مرجوعی و حسابداری کد تخفیف (`apps.orders`)
- **چرخه کامل سفارش**: در حال پردازش ← ارسال شده ← تحویل داده شده ← درخواست مرجوع / لغو شده / مرجوع شده.
- **ثبت و لغو درخواست مرجوعی**: آپلود امن تصویر مرجوعی با نام‌گذاری `UUID` جهت جلوگیری از حملات Path Traversal.
- **رهگیری پستی پستکس (Postex)**: دریافت و کش کردن رویدادهای رهگیری مرسوله از وب‌سرویس پستکس (`apps/orders/postex.py`).
- **کدهای تخفیف پیشرفته**: تخفیف درصدی با سقف مبلغ، حداقل مبلغ سفارش، محدودیت تعداد استفاده و قابلیت رزرو (`COUPON_RESERVATIONS_ENABLED`).
- **یکپارچگی مالی و ممیزی**:
  - مدل **`CheckoutSnapshot` تغییرناپذیر** (مسدودسازی `update`، `delete` و `bulk_create`).
  - **دفاتر کل فقط‌افزودنی (Append-Only)** و لاگ‌های ممیزی برای پرونده‌های حسابداری تخفیف، بازپرداخت (`PaymentRefund`)، ابطال (`PaymentVoid`)، بازرسی مرجوعی (`ReturnInspection`) و بازگردانی موجودی (`InventoryRestorationRecord`).
  - قیود سختگیرانه دیتابیس (`CheckConstraint` و `UniqueConstraint`) برای سلامت اقلام سفارش و موجودی.

### 👤 حساب کاربری و احراز هویت با OTP (`apps.accounts`)
- **مدل کاربر سفارشی (`CustomUser`)**: ورود و شناسایی با شماره موبایل ۱۱ رقمی.
- **کد یکبار مصرف پیامکی (OTP)**: تولید کد ۵ رقمی با اعتبار ۲ دقیقه‌ای و اتصال به **SMS.ir**؛ نمایش شماره‌های ماسک‌شده در لاگ‌ها و حالت نمایش کنسولی فقط در محیط توسعه.
- **پروفایل و دفترچه آدرس**: آپلود آواتار، تکمیل اطلاعات کاربری، مدیریت چندین آدرس با دیتاست استان‌ها و شهرهای ایران (`apps/accounts/data/iran_provinces_cities.json`).
- **تاریخچه سفارشات**: نمایش و پیگیری سفارش‌های جاری و گذشته کاربر.

### 📰 مجله تخصصی عطر (`apps.magazine`)
- **سیستم مدیریت محتوای کامل**: مقالات با وضعیت‌های `پیش‌نویس`، `منتشر شده`، `زمان‌بندی شده` و `آرشیو شده`، مقالات ویژه و پیشنهادی، نویسندگان، دسته‌بندی‌ها، برچسب‌ها و ثبت منابع مقاله.
- **استودیوی اختصاصی CKEditor 5**: سفارشی‌سازی‌شده برای فارسی با افزونه اختصاصی (`rayhaMagazineEditorPlugin`) شامل:
  - درج **کارت محصول عطر** داخل متن مقاله (جستجوی زنده مخصوص ادمین در `/magazine/api/admin/perfumes/`)
  - بلوک‌های **Callout** (نکته، هشدار، نقل‌قول)، چیدمان **تصویر و متن**، دکمه‌های **CTA** و جاسازی ویدئو (**آپارات، یوتیوب و ویمیو**)
  - آپلود امن تصویر (`/magazine/api/admin/upload-image/`) و ذخیره ابعاد تصویر برای جلوگیری از پرش چیدمان (CLS).
- **پاک‌سازی امن HTML و زمان مطالعه**: تصفیه سمت سرور محتوا از تگ‌های خطرناک و محاسبه خودکار زمان مطالعه (با امکان تنظیم دستی).
- **تعامل کاربران**: دیدگاه‌های تودرتو با تأیید مدیر (برای کاربران عضو و مهمان)، لایک مقاله (مبتنی بر کاربر یا نشست) و نشانک‌گذاری (لیست مطالعه).
- **سئوی مستقل**: فیلدهای جداگانه SEO Title، Meta Description، Focus Keyword، Canonical URL، Open Graph و کنترل `index`/`noindex`.

### 🏠 صفحات عمومی، سئو و اعلان‌های ایتا (`apps.core` و `apps.orders.eitaayar`)
- **تنظیمات کلی سایت (Singleton)**: لوگو، فاویکون، راه‌های ارتباطی، شبکه‌های اجتماعی، متن *درباره ما*، *شرایط مرجوعی* و متاتگ‌های اصلی.
- **اسلایدر صفحه اصلی** و **سؤالات متداول دسته‌بندی‌شده** با پشتیبانی از آیکون و پاسخ‌های غنی CKEditor.
- **فرم تماس با ما** با وضعیت خوانده‌شده/نشده در پنل ادمین.
- **زیرساخت سئو**: تولید پویای `sitemap.xml` (صفحات ثابت، عطرها، مجله، مقالات، دسته‌ها و برچسب‌ها)، `robots.txt` و مسیرهای ریشه فاویکون و `site.webmanifest`.
- **اعلان‌های پیام‌رسان ایتا (ایتایار)**: ارسال غیرهم‌زمان پیام‌های سفارش و هشدار با تاریخ شمسی به گروه یا کانال ایتا.
- **تایپوگرافی و پنل مدیریت فارسی**: فونت `RaviFaNum` (WOFF2)، تاریخ شمسی (`django-jalali` و `jdatetime`) و پنل مدیریت بومی‌سازی‌شده (`پنل مدیریت عطر رایحا`).

---

## تکنولوژی‌های استفاده‌شده

| لایه | تکنولوژی |
| :--- | :--- |
| **بک‌اند** | Python 3.11+ ، Django 5.2.4 |
| **پایگاه داده** | SQLite (توسعه و تست در حافظه)، PostgreSQL (`psycopg2-binary`)، MySQL (`PyMySQL`) |
| **ویرایشگر و مدیا** | `django-ckeditor-5` ، `Pillow` |
| **بومی‌سازی** | `django-jalali` ، `jdatetime` ، `jalali_core` ، `tzdata` (`Asia/Tehran`, `fa`) |
| **امنیت و تنظیمات** | `django-ratelimit` ، `python-dotenv` ، اعتبارسنجی سختگیرانه متغیرهای محیطی |
| **سرویس‌های خارجی** | سپ (SEP)، ترب‌پی، اسنپ‌پی، SMS.ir، پستکس، ایتایار |
| **فرانت‌اند** | قالب‌های جنگو، JavaScript ماژولار، CSS اختصاصی، فونت RaviFaNum |

---

## ساختار پروژه

```text
RayhaPerfume/
├── config/                    # تنظیمات جنگو، مسیریابی اصلی، WSGI/ASGI و اعتبارسنجی env
│   ├── settings.py
│   ├── settings_validation.py
│   └── urls.py
├── apps/
│   ├── accounts/              # کاربر موبایل‌محور، ورود OTP، آدرس‌ها و لیست شهرهای ایران
│   ├── cart/                  # سبد خرید مبتنی بر Session
│   ├── core/                  # تنظیمات سایت، اسلایدر، FAQ، تماس با ما، sitemap و robots.txt
│   ├── magazine/              # مجله تخصصی، CKEditor 5 سفارشی، دیدگاه، لایک، نشانک و سئو
│   ├── orders/                # سفارش‌ها، درگاه‌ها، /pay/، کوپن، دفاتر حسابداری، پستکس و ایتایار
│   │   └── management/commands/
│   │       ├── check_pending_payments.py
│   │       ├── expire_coupon_reservations.py
│   │       ├── purge_expired_payment_result_grants.py
│   │       └── test_eitaa.py
│   └── products/              # عطرها، پروفایل بویایی، نوت‌ها، واریانت، جستجوی هوشمند و نظرات
├── templates/                 # قالب پایه، بخش‌های مشترک، قالب اپ‌ها، ادمین و خطای 404
├── static/                    # فایل‌های CSS، JS ماژولار و فونت‌های RaviFaNum
├── requirements.txt
└── manage.py
```

---

## راه‌اندازی و نصب

### ۱. کلون مخزن و ساخت محیط مجازی
```bash
git clone <repository-url>
cd RayhaPerfume
python -m venv venv
```

فعال‌سازی محیط مجازی:
- **ویندوز (PowerShell):** `venv\Scripts\Activate.ps1`
- **لینوکس / مک:** `source venv/bin/activate`

### ۲. نصب وابستگی‌ها
```bash
pip install -r requirements.txt
```

### ۳. تنظیم فایل `.env`
یک فایل `.env` در ریشه پروژه بسازید. نمونه حداقلی برای اجرای محلی:
```env
DJANGO_ENV=development
DEBUG=True
SECRET_KEY=your-local-development-secret-key
ALLOWED_HOSTS=localhost,127.0.0.1
DB_ENGINE=django.db.backends.sqlite3
DB_DATABASE=db.sqlite3
STALE_UNVERIFIED_SESSION_POLICY=retain
OTP_CONSOLE_DEBUG=True
```

### ۴. اجرای مایگریشن‌ها و ساخت مدیر
```bash
python manage.py migrate
python manage.py createsuperuser
```

### ۵. اجرای سرور توسعه
```bash
python manage.py runserver
```

فروشگاه در آدرس `http://127.0.0.1:8000/` و پنل مدیریت در `http://127.0.0.1:8000/admin/` در دسترس خواهد بود.

---

## متغیرهای محیطی

| دسته | متغیرها | توضیح |
| :--- | :--- | :--- |
| **هسته پروژه** | `DJANGO_ENV`, `DEBUG`, `SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `SITE_DOMAIN`, `FORCE_SCRIPT_NAME` | تنظیم محیط (`development`/`test`/`production`)، امنیت دامنه‌ها و دامنه اصلی سئو |
| **پایگاه داده** | `DB_ENGINE`, `DB_DATABASE`, `DB_USERNAME`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | تنظیمات دیتابیس (در محیط `test` از SQLite درون‌حافظه‌ای استفاده می‌شود) |
| **فایل‌های استاتیک و مدیا** | `STATIC_ROOT`, `MEDIA_ROOT` | مسیر ذخیره‌سازی فایل‌ها (پیش‌فرض: `staticfiles` و `media`) |
| **درگاه سپ** | `SEP_TERMINAL_ID` | شماره ترمینال پرداخت الکترونیک سامان |
| **ترب‌پی** | `TOROBPAY_CLIENT_ID`, `TOROBPAY_CLIENT_SECRET`, `TOROBPAY_USERNAME`, `TOROBPAY_PASSWORD` | اطلاعات اتصال به سرویس CPG ترب‌پی |
| **اسنپ‌پی** | `SNAPPPAY_BASE_URL`, `SNAPPPAY_CLIENT_ID`, `SNAPPPAY_CLIENT_SECRET`, `SNAPPPAY_USERNAME`, `SNAPPPAY_PASSWORD`, `SNAPPPAY_MOCK_MODE` | اطلاعات اتصال به اسنپ‌پی و شبیه‌ساز محلی (غیرمجاز در تولید) |
| **پیامک OTP** | `SMS_API_KEY`, `SMS_TEMPLATE_ID`, `OTP_CONSOLE_DEBUG` | کلید و الگوی SMS.ir و نمایش کد در کنسول فقط در حالت توسعه |
| **پرداخت و کوپن** | `STALE_UNVERIFIED_SESSION_POLICY`, `COUPON_RESERVATIONS_ENABLED`, `PAYMENT_RESULT_GRANT_ENABLED`, `PAYMENT_SESSION_EXPIRY_MINUTES` | سیاست نشست‌های قدیمی (`retain` یا `expire_local`)، رزرو تخفیف و توکن‌های نتیجه پرداخت |
| **ارسال و اعلان** | `POSTEX_API_KEY`, `POSTEX_COURIER`, `EITAAYAR_TOKEN`, `EITAAYAR_CHAT_ID`, `EITAAYAR_ENABLED` | کلید رهگیری پستکس و تنظیمات ارسال اعلان به گروه ایتا |

---

## دستورات مدیریتی

```bash
# بررسی و تطبیق پرداخت‌های معلق اسنپ‌پی/ترب‌پی و منقضی‌کردن رزروهای تخفیف
python manage.py check_pending_payments

# منقضی‌کردن رزروهای تخفیف سررسیدشده (همراه با --dry-run و --limit)
python manage.py expire_coupon_reservations --dry-run

# پاک‌سازی توکن‌های منقضی‌شده دسترسی به نتیجه پرداخت
python manage.py purge_expired_payment_result_grants --dry-run

# تست ارسال پیام به گروه ایتا از طریق ایتایار
python manage.py test_eitaa --text="پیام تستی عطر رایحا"
```

---

## اجرای تست‌ها

در حالت `DJANGO_ENV=test`، تمامی تست‌ها به‌صورت خودکار روی دیتابیس **SQLite درون‌حافظه‌ای (`:memory:`)** اجرا می‌شوند و به دیتابیس توسعه یا تولید متصل نمی‌شوند:

```bash
# Windows PowerShell
$env:DJANGO_ENV="test"; $env:STALE_UNVERIFIED_SESSION_POLICY="retain"; python manage.py test

# Linux / macOS
DJANGO_ENV=test STALE_UNVERIFIED_SESSION_POLICY=retain python manage.py test
```

مجموعه تست‌ها شامل بررسی امنیت، جستجوی هوشمند، پروفایل بویایی، اعلان‌های ایتایار، حسابداری تخفیف، اسنپ‌شات‌های تغییرناپذیر، نهایی‌سازی پرداخت و تطبیق نشست‌های منقضی‌شده است.

---

## امنیت و آماده‌سازی محیط عملیاتی

- الزام تعریف صریح `DJANGO_ENV`، کلید `SECRET_KEY` قوی (حداقل ۵۰ کاراکتر)، `ALLOWED_HOSTS` بدون وایلدکارت و `CSRF_TRUSTED_ORIGINS` فقط با `https://` در محیط عملیاتی.
- فعال‌سازی خودکار تنظیمات سختگیرانه HTTP و کوکی‌ها در تولید (`SECURE_SSL_REDIRECT`، HSTS یک‌ساله با `preload`، کوکی‌های `HttpOnly` و `Secure`، و `SameSite=None` برای بازگشت صحیح از درگاه‌های پرداخت).
- جلوگیری قطعی از فعال ماندن `DEBUG`، `OTP_CONSOLE_DEBUG` و `SNAPPPAY_MOCK_MODE` در محیط `production`.
- ذخیره‌سازی امن تصاویر مرجوعی با نام یکتای `UUID` و محدودیت حجم آپلود ۵ مگابایت.
- پاک‌سازی کامل HTML مقالات مجله در سمت سرور برای جلوگیری از XSS.
- ماسک‌کردن شماره موبایل کاربران در لاگ‌ها و عدم ثبت کدهای رهگیری پستی در پیام‌های هشدار.

</div>

---

<div align="center">
  <sub>Crafted with precision for <strong>Rayha Perfume (عطر رایحا)</strong> • Built with Django 5.2</sub>
</div>
