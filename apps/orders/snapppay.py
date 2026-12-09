"""SnappPay Self-CMS CPG integration (v2.1).

All amounts sent to or received from SnappPay are in rials (IRR);
this shop stores prices in toman (1 toman = 10 rials).
"""
import hashlib
import logging
import re
import threading
import time
from urllib.parse import urlencode, urlparse

import requests
from django.conf import settings
from django.core.cache import cache
from django.urls import reverse

logger = logging.getLogger(__name__)

_PERSIAN_ARABIC_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
_ALLOWED_PAYMENT_METHOD_TYPES = {'POSTPAID', 'INSTALLMENT', 'FINANCING'}
_ELIGIBILITY_LOCK_STRIPES = tuple(threading.Lock() for _ in range(64))


class SnappPayError(Exception):
    """Raised when SnappPay rejects a request or returns an invalid response."""

    def __init__(self, message, *, status_code=None, error_code=None, error_data=None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.error_data = error_data if isinstance(error_data, dict) else {}


class SnappPayTimeoutError(SnappPayError):
    """Raised when a SnappPay request times out or experiences a transport failure."""


class SnappPayRateLimitError(SnappPayTimeoutError):
    """Raised when SnappPay returns HTTP 429 rate-limit / too many requests."""


class SnappPayTerminalError(SnappPayError):
    """Raised when SnappPay reports a definitive terminal failure or payload mismatch."""


def format_snapppay_mobile(phone_number):
    """Normalize an Iranian mobile number to SnappPay's +989XXXXXXXXX format."""
    if not phone_number:
        raise SnappPayError('شماره موبایل برای پرداخت اسنپ‌پی یافت نشد.')

    normalized = str(phone_number).translate(_PERSIAN_ARABIC_DIGITS)
    normalized = re.sub(r'[\s\-()]+', '', normalized.strip())

    if re.fullmatch(r'\+989\d{9}', normalized):
        return normalized
    if re.fullmatch(r'00989\d{9}', normalized):
        return '+98' + normalized[4:]
    if re.fullmatch(r'989\d{9}', normalized):
        return '+' + normalized
    if re.fullmatch(r'09\d{9}', normalized):
        return '+98' + normalized[1:]
    if re.fullmatch(r'9\d{9}', normalized):
        return '+98' + normalized

    raise SnappPayError('شماره موبایل برای پرداخت اسنپ‌پی معتبر نیست.')


def _parse_method_types(raw_value):
    if not raw_value:
        return []
    types = []
    for part in str(raw_value).split(','):
        cleaned = part.strip().upper()
        if cleaned in _ALLOWED_PAYMENT_METHOD_TYPES and cleaned not in types:
            types.append(cleaned)
    return types


class SnappPayService:
    """Service client for SnappPay online installment/credit gateway."""

    TOKEN_URL = '/api/online/v1/oauth/token'
    ELIGIBLE_URL = '/api/online/offer/v1/eligible'
    PAYMENT_URL = '/api/online/payment/v1/token'
    VERIFY_URL = '/api/online/payment/v1/verify'
    SETTLE_URL = '/api/online/payment/v1/settle'
    REVERT_URL = '/api/online/payment/v1/revert'
    STATUS_URL = '/api/online/payment/v1/status'
    CANCEL_URL = '/api/online/payment/v1/cancel'
    UPDATE_URL = '/api/online/payment/v1/update'

    REQUEST_TIMEOUT = (10, 30)
    VERIFY_TIMEOUT = (10, 30)
    ONGOING_RETRY_DELAY = 1.5
    RATE_LIMIT_STATUS_CODES = {429, 502, 503, 504}
    RATE_LIMIT_RETRY_DELAYS = (1.0, 2.0)
    ELIGIBILITY_CACHE_TTL = 60
    ELIGIBILITY_STALE_TTL = 1800
    DEFAULT_COMMISSION_TYPE = 100
    TERMINAL_STATES = {'REVERT', 'CANCEL', 'CANCELED', 'FAILED', 'EXPIRED'}
    _ERROR_MESSAGES = {
        1000: 'خطای موقت در ارتباط با سرور اسنپ‌پی رخ داده است.',
        1005: 'مقادیر ارسالی به اسنپ‌پی ناقص یا نامعتبر است.',
        1007: 'اطلاعات تراکنش در اسنپ‌پی یافت نشد.',
        1009: 'شناسه تراکنش اسنپ‌پی تکراری است.',
        1011: 'وضعیت تراکنش در اسنپ‌پی برای این عملیات مناسب نیست.',
        1036: 'سفارش متناظر با این توکن در اسنپ‌پی یافت نشد.',
        1042: 'مبلغ جدید سفارش در اسنپ‌پی باید کمتر یا مساوی مبلغ قبلی باشد.',
        1048: 'توکن پرداخت با پذیرنده فعلی مطابقت ندارد.',
        1051: 'آدرس بازگشت (Return URL) در اسنپ‌پی معتبر نیست.',
        1053: 'تراکنش در اسنپ‌پی در حال پردازش است؛ لطفاً چند لحظه دیگر مجدداً تلاش کنید.',
        1078: 'تغییر سفارش‌هایی که از کد تخفیف اسنپ‌پی استفاده کرده‌اند ممکن نیست؛ تنها امکان لغو وجود دارد.',
    }

    def __init__(self):
        self.base_url = getattr(settings, 'SNAPPPAY_BASE_URL', '').strip().rstrip('/')
        self.client_id = getattr(settings, 'SNAPPPAY_CLIENT_ID', '').strip()
        self.client_secret = getattr(settings, 'SNAPPPAY_CLIENT_SECRET', '').strip()
        self.username = getattr(settings, 'SNAPPPAY_USERNAME', '').strip()
        self.password = getattr(settings, 'SNAPPPAY_PASSWORD', '').strip()
        self.payment_method_types = _parse_method_types(
            getattr(settings, 'SNAPPPAY_PAYMENT_METHOD_TYPES', '')
        )
        self.forced_payment_method_types = _parse_method_types(
            getattr(settings, 'SNAPPPAY_FORCED_PAYMENT_METHOD_TYPES', '')
        )
        self._use_scoped_token = False
        self._scoped_access_token = None

    @property
    def configured(self):
        if not all((self.base_url, self.client_id, self.client_secret, self.username, self.password)):
            return False
        parsed = urlparse(self.base_url)
        return parsed.scheme == 'https' and bool(parsed.netloc)

    @property
    def mock_enabled(self):
        """Local test simulator: active ONLY when DEBUG=True, SNAPPPAY_MOCK_MODE=True, and unconfigured."""
        return bool(
            getattr(settings, 'DEBUG', False)
            and getattr(settings, 'SNAPPPAY_MOCK_MODE', False)
            and not self.configured
        )

    @staticmethod
    def _mock_cache_key(payment_token):
        return f'snapppay_mock_tx:{payment_token}'

    def _get_mock_tx(self, payment_token):
        data = cache.get(self._mock_cache_key(payment_token))
        if not isinstance(data, dict):
            raise SnappPayError('تراکنش شبیه‌سازی‌شده اسنپ‌پی یافت نشد یا منقضی شده است.')
        return data

    def _save_mock_tx(self, payment_token, data):
        cache.set(self._mock_cache_key(payment_token), data, timeout=3600)

    def mark_mock_failed(self, payment_token):
        """Mark a local simulated transaction as failed/reverted."""
        if not self.mock_enabled or not payment_token:
            return
        data = cache.get(self._mock_cache_key(payment_token))
        if isinstance(data, dict) and data.get('status') == 'PENDING':
            data['status'] = 'REVERT'
            self._save_mock_tx(payment_token, data)

    @staticmethod
    def _retry_delay_from_response(response, default_delay):
        headers = getattr(response, 'headers', None)
        retry_after = headers.get('Retry-After') if headers is not None and hasattr(headers, 'get') else None
        if isinstance(retry_after, bytes):
            retry_after = retry_after.decode('ascii', errors='ignore')
        if isinstance(retry_after, (str, int, float)):
            try:
                parsed = float(str(retry_after).strip())
                if parsed > 0:
                    return min(max(parsed, 0.5), 3.0)
            except (TypeError, ValueError):
                pass
        return default_delay

    def _access_token(self, *, retry_rate_limit=True):
        """Fetch a fresh OAuth JWT access token.

        Per SnappPay documentation, JWT access tokens must NOT be cached.
        """
        if not self.configured:
            raise SnappPayError('تنظیمات اتصال اسنپ‌پی کامل نیست.')

        delays = self.RATE_LIMIT_RETRY_DELAYS if retry_rate_limit else ()
        max_attempts = 1 + len(delays)

        for attempt in range(max_attempts):
            try:
                response = requests.post(
                    self.base_url + self.TOKEN_URL,
                    auth=(self.client_id, self.client_secret),
                    data={
                        'grant_type': 'password',
                        'scope': 'online-merchant',
                        'username': self.username,
                        'password': self.password,
                    },
                    headers={'Accept': 'application/json'},
                    timeout=self.REQUEST_TIMEOUT,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                logger.warning('SnappPay authentication timed out or failed to connect: %s', exc)
                raise SnappPayTimeoutError('ارتباط با سرویس احراز هویت اسنپ‌پی برقرار نشد.') from exc
            except requests.RequestException as exc:
                logger.warning('SnappPay authentication request failed: %s', exc)
                raise SnappPayError('احراز هویت در اسنپ‌پی انجام نشد.') from exc

            status_code = getattr(response, 'status_code', None)
            if status_code in self.RATE_LIMIT_STATUS_CODES:
                logger.warning(
                    'SnappPay authentication returned HTTP %s (attempt %d/%d)',
                    status_code,
                    attempt + 1,
                    max_attempts,
                )
                if attempt < max_attempts - 1:
                    time.sleep(self._retry_delay_from_response(response, delays[attempt]))
                    continue
                if status_code == 429:
                    raise SnappPayRateLimitError(
                        'سرویس احراز هویت اسنپ‌پی موقتاً با محدودیت درخواست مواجه است.',
                        status_code=429,
                    )
                raise SnappPayTimeoutError(
                    'سرویس احراز هویت اسنپ‌پی موقتاً در دسترس نیست.',
                    status_code=status_code,
                )

            try:
                response.raise_for_status()
                data = response.json()
                break
            except (requests.RequestException, ValueError) as exc:
                logger.warning('SnappPay authentication request failed (status=%s): %s', status_code, exc)
                raise SnappPayError('احراز هویت در اسنپ‌پی انجام نشد.', status_code=status_code) from exc

        token = data.get('access_token') if isinstance(data, dict) else None
        if not token or not isinstance(token, str):
            raise SnappPayError('پاسخ احراز هویت اسنپ‌پی معتبر نیست.')
        return token

    def _request(self, method, path, *, params=None, payload=None, timeout=None, retry_rate_limit=True):
        request_timeout = timeout or self.REQUEST_TIMEOUT
        delays = self.RATE_LIMIT_RETRY_DELAYS if retry_rate_limit else ()
        max_attempts = 1 + len(delays)
        refreshed_auth = False
        request_token = None

        attempt = 0
        while attempt < max_attempts:
            if self._use_scoped_token:
                if self._scoped_access_token is None:
                    self._scoped_access_token = self._access_token(retry_rate_limit=retry_rate_limit)
                token = self._scoped_access_token
            else:
                if request_token is None:
                    request_token = self._access_token(retry_rate_limit=retry_rate_limit)
                token = request_token

            try:
                response = requests.request(
                    method,
                    self.base_url + path,
                    headers={
                        'Authorization': f'Bearer {token}',
                        'Accept': 'application/json',
                    },
                    params=params,
                    json=payload,
                    timeout=request_timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                logger.warning('SnappPay %s failed with timeout/connection error: %s', path, exc)
                raise SnappPayTimeoutError('ارتباط با سرویس اسنپ‌پی به دلیل کندی شبکه برقرار نشد.') from exc
            except requests.RequestException as exc:
                logger.warning('SnappPay %s request failed: %s', path, exc)
                raise SnappPayError('ارتباط با سرویس اسنپ‌پی برقرار نشد.') from exc

            status_code = getattr(response, 'status_code', None)
            if status_code == 401 and not refreshed_auth:
                refreshed_auth = True
                request_token = None
                if self._use_scoped_token:
                    self._scoped_access_token = None
                continue

            if status_code in self.RATE_LIMIT_STATUS_CODES:
                logger.warning(
                    'SnappPay %s returned HTTP %s (attempt %d/%d)',
                    path,
                    status_code,
                    attempt + 1,
                    max_attempts,
                )
                if attempt < max_attempts - 1:
                    time.sleep(self._retry_delay_from_response(response, delays[attempt]))
                    attempt += 1
                    continue
                if status_code == 429:
                    raise SnappPayRateLimitError(
                        'سرویس اسنپ‌پی موقتاً با محدودیت درخواست مواجه است؛ لطفاً چند لحظه بعد دوباره بررسی کنید.',
                        status_code=429,
                    )
                raise SnappPayTimeoutError(
                    'سرویس اسنپ‌پی موقتاً در دسترس نیست؛ لطفاً چند لحظه بعد دوباره بررسی کنید.',
                    status_code=status_code,
                )

            try:
                data = response.json()
            except ValueError as exc:
                logger.warning('SnappPay %s returned invalid JSON (status=%s)', path, status_code)
                raise SnappPayError(
                    'پاسخ دریافتی از اسنپ‌پی معتبر نیست.',
                    status_code=status_code,
                ) from exc

            if not response.ok or not isinstance(data, dict) or data.get('successful') is not True:
                error_data = data.get('errorData') if isinstance(data, dict) else None
                error_code = None
                if isinstance(error_data, dict):
                    try:
                        raw_code = error_data.get('errorCode')
                        if raw_code is not None:
                            error_code = int(raw_code)
                    except (TypeError, ValueError):
                        error_code = None
                logger.warning(
                    'SnappPay %s returned error (status=%s, errorData=%s)',
                    path,
                    status_code,
                    error_data,
                )
                message = self._ERROR_MESSAGES.get(error_code, 'اسنپ‌پی درخواست را نپذیرفت.')
                raise SnappPayError(
                    message,
                    status_code=status_code,
                    error_code=error_code,
                    error_data=error_data,
                )

            return data.get('response') or {}

        raise SnappPayRateLimitError(
            'سرویس اسنپ‌پی موقتاً با محدودیت درخواست مواجه است.',
            status_code=429,
        )

    def _eligibility_cache_keys(self, amount_rial):
        method_types = ','.join(self.payment_method_types)
        raw_identity = f'{self.base_url}|{self.client_id}|{self.username}|{method_types}|{amount_rial}'
        digest = hashlib.sha256(raw_identity.encode('utf-8')).hexdigest()[:24]
        return (
            f'snapppay:eligible:fresh:{digest}',
            f'snapppay:eligible:stale:{digest}',
            _ELIGIBILITY_LOCK_STRIPES[int(digest, 16) % len(_ELIGIBILITY_LOCK_STRIPES)],
        )

    def _fetch_eligibility_from_api(self, amount_rial, empty_result):
        params = {'amount': amount_rial}
        if self.payment_method_types:
            params['paymentMethodTypes'] = ','.join(self.payment_method_types)

        result = self._request('GET', self.ELIGIBLE_URL, params=params, retry_rate_limit=True)
        if result.get('eligible') is not True:
            return dict(empty_result)

        return {
            'eligible': True,
            'title_message': str(result.get('title_message') or '').strip(),
            'description': str(result.get('description') or '').strip(),
        }

    def check_eligibility(self, amount_toman):
        """Query SnappPay eligibility and dynamic title/description for an amount in toman."""
        empty_result = {'eligible': False, 'title_message': '', 'description': ''}
        try:
            amount_toman_int = int(amount_toman)
            amount_rial = amount_toman_int * 10
            if amount_rial <= 0:
                return empty_result

            if self.mock_enabled:
                # Match SnappPay test environment range (4,000 .. 10,000,000 toman).
                if 4000 <= amount_toman_int <= 10_000_000:
                    installment = amount_toman_int // 4
                    return {
                        'eligible': True,
                        'title_message': 'پرداخت ۴ قسطه و اعتباری اسنپ‌پی (تست لوکال)',
                        'description': f'۴ قسط ماهانه {installment:,} تومان، بدون سود و ضامن (محیط تست)',
                    }
                return empty_result

            if not self.configured:
                return empty_result

            fresh_ttl = int(getattr(settings, 'SNAPPPAY_ELIGIBILITY_CACHE_TTL', self.ELIGIBILITY_CACHE_TTL) or 0)
            stale_ttl = int(getattr(settings, 'SNAPPPAY_ELIGIBILITY_STALE_TTL', self.ELIGIBILITY_STALE_TTL) or 0)
            fresh_key, stale_key, lock = self._eligibility_cache_keys(amount_rial)

            if fresh_ttl > 0:
                cached = cache.get(fresh_key)
                if isinstance(cached, dict) and 'eligible' in cached:
                    return dict(cached)

            with lock:
                if fresh_ttl > 0:
                    cached = cache.get(fresh_key)
                    if isinstance(cached, dict) and 'eligible' in cached:
                        return dict(cached)

                try:
                    eligibility = self._fetch_eligibility_from_api(amount_rial, empty_result)
                except SnappPayTimeoutError as exc:
                    if stale_ttl > 0:
                        stale = cache.get(stale_key)
                        if isinstance(stale, dict) and 'eligible' in stale:
                            logger.warning(
                                'Using cached SnappPay eligibility for amount=%s after transient error: %s',
                                amount_rial,
                                exc,
                            )
                            return dict(stale)
                    return empty_result

                if fresh_ttl > 0:
                    cache.set(fresh_key, eligibility, timeout=fresh_ttl)
                if stale_ttl > 0:
                    cache.set(stale_key, eligibility, timeout=stale_ttl)
                return dict(eligibility)
        except (SnappPayError, TypeError, ValueError):
            return empty_result

    def is_eligible(self, amount_toman):
        """Return boolean eligibility for an order amount in toman."""
        return self.check_eligibility(amount_toman)['eligible']

    @classmethod
    def build_cart_list(cls, *, cart_id, items, shipping_cost_toman):
        """Build SnappPay cartList payload in rials.

        items may be Cart items (with 'variant') or dicts with 'id'/'variant_id',
        'name'/'perfume_name', 'size', 'quantity', 'price'. The item price is
        the final unit price after any general product discount.
        """
        cart_items = []
        items_total_rial = 0
        for item in items:
            if 'variant' in item:
                variant = item['variant']
                item_id = int(variant.pk)
                item_name = f"{variant.perfume.name} ({variant.size}ml)"
                unit_price_toman = int(variant.final_price)
                quantity = int(item['quantity'])
            else:
                item_id = int(item['id'])
                item_name = str(item['name'])
                unit_price_toman = int(item['price'])
                quantity = int(item['quantity'])

            unit_amount_rial = unit_price_toman * 10
            items_total_rial += unit_amount_rial * quantity
            cart_items.append({
                'id': item_id,
                'name': item_name,
                'count': quantity,
                'amount': unit_amount_rial,
                'category': 'عطر',
                'commissionType': cls.DEFAULT_COMMISSION_TYPE,
            })

        shipping_amount_rial = int(shipping_cost_toman) * 10
        total_amount_rial = items_total_rial + shipping_amount_rial
        return [{
            'cartId': int(cart_id),
            'cartItems': cart_items,
            'isShipmentIncluded': True,
            'isTaxIncluded': True,
            'shippingAmount': shipping_amount_rial,
            'taxAmount': 0,
            'totalAmount': total_amount_rial,
        }]

    @staticmethod
    def _validate_payment_page_response(result):
        payment_token = result.get('paymentToken')
        payment_page_url = result.get('paymentPageUrl')
        parsed_url = urlparse(str(payment_page_url or ''))
        if (
            not payment_token
            or len(str(payment_token)) > 500
            or parsed_url.scheme != 'https'
            or not parsed_url.netloc
        ):
            raise SnappPayError('اطلاعات صفحه پرداخت اسنپ‌پی معتبر نیست.')
        return {
            'payment_token': str(payment_token),
            'payment_page_url': str(payment_page_url),
        }

    def create_payment(self, *, payment_session, items, return_url):
        """Request a SnappPay payment token for a checkout PaymentSession."""
        cart_list = self.build_cart_list(
            cart_id=payment_session.pk,
            items=items,
            shipping_cost_toman=payment_session.shipping_cost,
        )
        # General product discounts are already reflected in each cart item amount.
        # SnappPay's discountAmount is reserved for coupon-code discounts.
        discount_amount_rial = int(payment_session.coupon_discount) * 10
        final_amount_rial = int(payment_session.final_price) * 10

        if cart_list[0]['totalAmount'] - discount_amount_rial != final_amount_rial:
            raise SnappPayError('مغایرت در محاسبه مبالغ سبد خرید برای اسنپ‌پی وجود دارد.')

        mobile = format_snapppay_mobile(
            getattr(payment_session.user, 'phone_number', '') or payment_session.phone_number
        )
        payload = {
            'amount': final_amount_rial,
            'discountAmount': discount_amount_rial,
            'externalSourceAmount': 0,
            'mobile': mobile,
            'returnURL': return_url,
            'transactionId': payment_session.snapppay_transaction_id,
            'cartList': cart_list,
        }
        if self.forced_payment_method_types:
            payload['forcedPaymentMethodTypes'] = self.forced_payment_method_types

        if self.mock_enabled:
            payment_token = f'MOCK-SP-{payment_session.snapppay_transaction_id}'
            self._save_mock_tx(payment_token, {
                'transactionId': payment_session.snapppay_transaction_id,
                'amount': final_amount_rial,
                'status': 'PENDING',
                'cart_list': cart_list,
            })
            query = urlencode({
                'paymentToken': payment_token,
                'returnURL': return_url,
            })
            return {
                'payment_token': payment_token,
                'payment_page_url': f"{reverse('orders:snapppay_mock_gateway')}?{query}",
            }

        result = self._request('POST', self.PAYMENT_URL, payload=payload)
        return self._validate_payment_page_response(result)

    def create_direct_payment(self, *, payment, return_url):
        """Request a SnappPay payment token for a DirectPayment (/pay)."""
        amount_rial = int(payment.amount) * 10
        mobile = format_snapppay_mobile(getattr(payment.user, 'phone_number', ''))
        cart_list = [{
            'cartId': int(payment.pk),
            'cartItems': [{
                'id': int(payment.pk),
                'name': (payment.description or 'پرداخت مستقیم')[:200],
                'count': 1,
                'amount': amount_rial,
                'category': 'عطر',
                'commissionType': self.DEFAULT_COMMISSION_TYPE,
            }],
            'isShipmentIncluded': True,
            'isTaxIncluded': True,
            'shippingAmount': 0,
            'taxAmount': 0,
            'totalAmount': amount_rial,
        }]
        payload = {
            'amount': amount_rial,
            'discountAmount': 0,
            'externalSourceAmount': 0,
            'mobile': mobile,
            'returnURL': return_url,
            'transactionId': payment.snapppay_transaction_id,
            'cartList': cart_list,
        }
        if self.forced_payment_method_types:
            payload['forcedPaymentMethodTypes'] = self.forced_payment_method_types

        if self.mock_enabled:
            payment_token = f'MOCK-SP-{payment.snapppay_transaction_id}'
            self._save_mock_tx(payment_token, {
                'transactionId': payment.snapppay_transaction_id,
                'amount': amount_rial,
                'status': 'PENDING',
                'cart_list': cart_list,
            })
            query = urlencode({
                'paymentToken': payment_token,
                'returnURL': return_url,
            })
            return {
                'payment_token': payment_token,
                'payment_page_url': f"{reverse('orders:snapppay_mock_gateway')}?{query}",
            }

        result = self._request('POST', self.PAYMENT_URL, payload=payload)
        return self._validate_payment_page_response(result)

    def verify(self, payment_token):
        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            if data['status'] not in ('PENDING', 'VERIFY'):
                raise SnappPayError('وضعیت تراکنش برای Verify معتبر نیست.')
            data['status'] = 'VERIFY'
            self._save_mock_tx(payment_token, data)
            return {'transactionId': data['transactionId']}
        return self._request(
            'POST',
            self.VERIFY_URL,
            payload={'paymentToken': payment_token},
            timeout=self.VERIFY_TIMEOUT,
        )

    def settle(self, payment_token):
        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            if data['status'] not in ('VERIFY', 'SETTLE'):
                raise SnappPayError('وضعیت تراکنش برای Settle معتبر نیست.')
            data['status'] = 'SETTLE'
            self._save_mock_tx(payment_token, data)
            return {'transactionId': data['transactionId']}
        return self._request(
            'POST',
            self.SETTLE_URL,
            payload={'paymentToken': payment_token},
        )

    def revert(self, payment_token):
        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            if data['status'] == 'SETTLE':
                raise SnappPayError('تراکنش تسویه‌شده قابل Revert نیست.')
            data['status'] = 'REVERT'
            self._save_mock_tx(payment_token, data)
            return {'transactionId': data['transactionId']}
        return self._request(
            'POST',
            self.REVERT_URL,
            payload={'paymentToken': payment_token},
        )

    def get_status(self, payment_token):
        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            return {
                'transactionId': data['transactionId'],
                'status': data['status'],
                'amount': data['amount'],
            }
        return self._request(
            'GET',
            self.STATUS_URL,
            params={'paymentToken': payment_token},
        )

    def cancel(self, payment_token):
        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            data['status'] = 'CANCEL'
            self._save_mock_tx(payment_token, data)
            return {'transactionId': data['transactionId']}
        return self._request(
            'POST',
            self.CANCEL_URL,
            payload={'paymentToken': payment_token},
        )

    def cancel_transaction(self, payment_token):
        """Cancel a transaction, handling PENDING (revert), 1011 (verify->settle), 1053, and timeouts."""
        try:
            self.cancel(payment_token)
        except SnappPayError as cancel_exc:
            if (cancel_exc.error_code == 1053 or cancel_exc.status_code == 429) and self.ONGOING_RETRY_DELAY > 0:
                time.sleep(self.ONGOING_RETRY_DELAY)
            try:
                status_data = self.get_status(payment_token)
            except SnappPayError:
                status_data = {}
            state = str(status_data.get('status') or '').upper()
            if state in ('CANCEL', 'CANCELED', 'REVERT'):
                return
            if state == 'PENDING':
                self.revert(payment_token)
                return
            if state == 'VERIFY':
                self.settle(payment_token)
                self.cancel(payment_token)
                return
            if state == 'SETTLE' and (
                cancel_exc.error_code == 1053
                or cancel_exc.status_code == 429
                or isinstance(cancel_exc, SnappPayTimeoutError)
            ):
                self.cancel(payment_token)
                return
            raise

    def update(
        self,
        *,
        payment_token,
        amount_toman,
        discount_amount_toman,
        cart_id,
        items,
        shipping_cost_toman,
        mobile,
        external_source_amount_toman=0,
    ):
        """Update a settled order amount/items on SnappPay (must be < previous amount)."""
        formatted_mobile = format_snapppay_mobile(mobile)
        cart_list = self.build_cart_list(
            cart_id=cart_id,
            items=items,
            shipping_cost_toman=shipping_cost_toman,
        )
        amount_rial = int(amount_toman) * 10
        discount_amount_rial = int(discount_amount_toman) * 10
        external_rial = int(external_source_amount_toman) * 10

        if cart_list[0]['totalAmount'] - discount_amount_rial - external_rial != amount_rial:
            raise SnappPayError('مغایرت در محاسبه مبالغ ویرایش سفارش اسنپ‌پی وجود دارد.')

        if self.mock_enabled:
            data = self._get_mock_tx(payment_token)
            if str(data.get('status') or '').upper() in ('CANCEL', 'CANCELED', 'REVERT'):
                raise SnappPayError('تراکنش لغو شده قابل ویرایش نیست.', error_code=1011)
            if amount_rial >= int(data.get('amount') or 0):
                raise SnappPayError('مبلغ جدید سفارش در اسنپ‌پی باید کمتر از مبلغ قبلی باشد.', error_code=1042)
            data['amount'] = amount_rial
            data['cart_list'] = cart_list
            data['mobile'] = formatted_mobile
            self._save_mock_tx(payment_token, data)
            return {'transactionId': data['transactionId']}

        payload = {
            'amount': amount_rial,
            'discountAmount': discount_amount_rial,
            'externalSourceAmount': external_rial,
            'paymentToken': payment_token,
            'cartList': cart_list,
            'mobile': formatted_mobile,
        }
        return self._request('POST', self.UPDATE_URL, payload=payload)

    def _validate_status_payload(self, status_data, expected_transaction_id, expected_amount_toman):
        try:
            amount_matches = int(status_data.get('amount')) == int(expected_amount_toman) * 10
        except (TypeError, ValueError):
            amount_matches = False
        tx_id = str(status_data.get('transactionId') or '')
        if not amount_matches or tx_id != str(expected_transaction_id):
            raise SnappPayTerminalError('مبلغ یا شناسه تراکنش در وضعیت اسنپ‌پی مطابقت ندارد.')
        return str(status_data.get('status') or '').upper()

    def _run_settle_management(self, payment_token, expected_transaction_id, expected_amount_toman):
        """Section 12 Settle management: call settle, fall back to status + one retry."""
        try:
            settlement = self.settle(payment_token)
            settled_tx = str(settlement.get('transactionId') or '')
            if settled_tx and settled_tx != str(expected_transaction_id):
                raise SnappPayTerminalError('شناسه تراکنش تسویه اسنپ‌پی با سفارش مطابقت ندارد.')
            return str(expected_transaction_id)
        except SnappPayError as settle_exc:
            if (settle_exc.error_code == 1053 or settle_exc.status_code == 429) and self.ONGOING_RETRY_DELAY > 0:
                time.sleep(self.ONGOING_RETRY_DELAY)
            status_data = self.get_status(payment_token)
            state = self._validate_status_payload(
                status_data,
                expected_transaction_id,
                expected_amount_toman,
            )
            if state == 'SETTLE':
                return str(expected_transaction_id)
            if state == 'VERIFY':
                settlement = self.settle(payment_token)
                settled_tx = str(settlement.get('transactionId') or '')
                if settled_tx and settled_tx != str(expected_transaction_id):
                    raise SnappPayTerminalError('شناسه تراکنش تسویه مجدد اسنپ‌پی مطابقت ندارد.')
                return str(expected_transaction_id)
            if state in self.TERMINAL_STATES:
                raise SnappPayTerminalError('تراکنش اسنپ‌پی لغو یا برگشت خورده است.') from settle_exc
            raise settle_exc

    def verify_and_settle_transaction(
        self,
        *,
        payment_token,
        expected_transaction_id,
        expected_amount_toman,
    ):
        """Execute SnappPay Sections 11 & 12 Verify + Settle state machine safely."""
        if not payment_token or not expected_transaction_id:
            raise SnappPayTerminalError('اطلاعات توکن یا شناسه تراکنش اسنپ‌پی ناقص است.')

        prev_scoped = self._use_scoped_token
        self._use_scoped_token = True
        self._scoped_access_token = None
        try:
            try:
                status_data = self.get_status(payment_token)
                state = self._validate_status_payload(
                    status_data,
                    expected_transaction_id,
                    expected_amount_toman,
                )
            except SnappPayRateLimitError:
                # If /status is rate-limited (429) even after retries, proceed directly
                # with Section 11 Verify -> Settle as documented by SnappPay.
                state = 'PENDING'

            if state == 'SETTLE':
                return str(expected_transaction_id)

            if state == 'VERIFY':
                return self._run_settle_management(
                    payment_token,
                    expected_transaction_id,
                    expected_amount_toman,
                )

            if state in self.TERMINAL_STATES:
                raise SnappPayTerminalError('تراکنش در وضعیت قابل تأیید اسنپ‌پی نیست.')

            if state != 'PENDING':
                raise SnappPayError('تراکنش در وضعیت قابل تأیید اسنپ‌پی نیست.')

            # Section 11: Verify management (30s timeout; on error/timeout check status)
            try:
                verification = self.verify(payment_token)
                verified_tx = str(verification.get('transactionId') or '')
                if verified_tx and verified_tx != str(expected_transaction_id):
                    raise SnappPayTerminalError('شناسه تراکنش تأیید اسنپ‌پی مطابقت ندارد.')
                return self._run_settle_management(
                    payment_token,
                    expected_transaction_id,
                    expected_amount_toman,
                )
            except SnappPayError as verify_exc:
                if (verify_exc.error_code == 1053 or verify_exc.status_code == 429) and self.ONGOING_RETRY_DELAY > 0:
                    time.sleep(self.ONGOING_RETRY_DELAY)
                recovered_status = self.get_status(payment_token)
                recovered_state = self._validate_status_payload(
                    recovered_status,
                    expected_transaction_id,
                    expected_amount_toman,
                )
                if recovered_state == 'SETTLE':
                    return str(expected_transaction_id)
                if recovered_state == 'VERIFY':
                    return self._run_settle_management(
                        payment_token,
                        expected_transaction_id,
                        expected_amount_toman,
                    )
                if recovered_state in self.TERMINAL_STATES:
                    raise SnappPayTerminalError('تراکنش در وضعیت قابل تأیید اسنپ‌پی نیست.') from verify_exc
                if recovered_state == 'PENDING':
                    verification = self.verify(payment_token)
                    verified_tx = str(verification.get('transactionId') or '')
                    if verified_tx and verified_tx != str(expected_transaction_id):
                        raise SnappPayTerminalError('شناسه تراکنش تأیید مجدد اسنپ‌پی مطابقت ندارد.')
                    return self._run_settle_management(
                        payment_token,
                        expected_transaction_id,
                        expected_amount_toman,
                    )
                raise verify_exc
        finally:
            self._use_scoped_token = prev_scoped
            self._scoped_access_token = None
