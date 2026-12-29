"""
Torob Order Tracking API endpoint and torob_clid capture middleware.

Official docs:
- https://github.com/Torob/Torob-Sync/blob/main/order_tracking_api.md
"""

from __future__ import annotations

from datetime import datetime, timezone as dt_timezone

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from apps.products.torob_api import verify_torob_jwt

from .models import Order

TOROB_CLID_QUERY_PARAM = 'torob_clid'
TOROB_CLID_COOKIE_NAME = 'torob_clid'
TOROB_CLID_MAX_AGE_SECONDS = 7 * 24 * 60 * 60  # 168 hours (7 days)
TOROB_CLID_MAX_LENGTH = 255
TOROB_ORDER_LIMIT_MAX = 1000

_CANCELLED_STATUSES = {
    Order.Status.CANCELLED,
    Order.Status.REFUNDED,
}

_PSP_MAP = {
    Order.PaymentMethod.TOROBPAY: 'torobpay',
    Order.PaymentMethod.SEP: 'sep',
    Order.PaymentMethod.SNAPPPAY: 'snapppay',
}


def sanitize_torob_clid(raw_value: object) -> str:
    """Return a cleaned torob_clid string or empty string if invalid."""
    if not isinstance(raw_value, str):
        return ''
    value = raw_value.strip()
    if not value or len(value) > TOROB_CLID_MAX_LENGTH:
        return ''
    return value


def get_torob_clid_from_request(request) -> str:
    """Read torob_clid from the current request query string or cookie."""
    query_clid = sanitize_torob_clid(request.GET.get(TOROB_CLID_QUERY_PARAM, ''))
    if query_clid:
        return query_clid
    return sanitize_torob_clid(request.COOKIES.get(TOROB_CLID_COOKIE_NAME, ''))


class TorobClidMiddleware:
    """Capture ?torob_clid=... query parameter and persist it in a 7-day cookie."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        query_clid = ''
        if request.method in ('GET', 'HEAD'):
            query_clid = sanitize_torob_clid(request.GET.get(TOROB_CLID_QUERY_PARAM, ''))

        response = self.get_response(request)

        if query_clid:
            response.set_cookie(
                TOROB_CLID_COOKIE_NAME,
                query_clid,
                max_age=TOROB_CLID_MAX_AGE_SECONDS,
                httponly=True,
                samesite='Lax',
                secure=bool(getattr(settings, 'SESSION_COOKIE_SECURE', False)),
            )

        return response


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({'success': False, 'error': message}, status=status)


def _format_utc_iso(dt: datetime) -> str:
    return dt.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _parse_iso_utc(raw_value: str) -> datetime:
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError('purchase_timestamp_gt is required.')
    candidate = raw_value.strip()
    if candidate.endswith('Z'):
        candidate = f'{candidate[:-1]}+00:00'
    parsed = datetime.fromisoformat(candidate)
    if parsed.tzinfo is None:
        raise ValueError('purchase_timestamp_gt must include timezone information (UTC).')
    return parsed.astimezone(dt_timezone.utc)


def _parse_limit(raw_value: str | None) -> int:
    if raw_value is None or not str(raw_value).strip():
        raise ValueError('limit is required.')
    text = str(raw_value).strip()
    if not text.isdigit():
        raise ValueError('limit must be a positive integer between 1 and 1000.')
    limit = int(text)
    if limit <= 0 or limit > TOROB_ORDER_LIMIT_MAX:
        raise ValueError('limit must be between 1 and 1000.')
    return limit


def _map_order_status(status: str) -> str:
    if status in _CANCELLED_STATUSES:
        return 'cancelled'
    return 'completed'


def _serialize_order_for_torob(request, order: Order) -> dict:
    order_value = max(0, int(order.final_price) - int(order.shipping_cost))
    shipping_amount = max(0, int(order.shipping_cost))

    payload: dict = {
        'purchase_timestamp': _format_utc_iso(order.created_at),
        'last_updated_timestamp': _format_utc_iso(order.updated_at),
        'torob_clid': order.torob_clid,
        'status': _map_order_status(order.status),
        'order_value': order_value,
        'shipping_amount': shipping_amount,
    }

    psp = _PSP_MAP.get(order.payment_method)
    if psp:
        payload['psp'] = psp

    if order.phone_number and order.phone_number.strip():
        payload['phone_number'] = order.phone_number.strip()

    products = []
    for item in order.items.all():
        if not item.variant or not item.variant.perfume:
            continue
        base_url = request.build_absolute_uri(item.variant.perfume.get_absolute_url())
        products.append({
            'product_url': f'{base_url}?size={item.size}',
            'product_price': int(item.unit_final_price),
            'quantity': int(item.quantity),
        })
    if products:
        payload['products'] = products

    return payload


@require_GET
def torob_order_tracking_view(request):
    """
    Official Torob Order Tracking API endpoint: GET /torob/v1/orders
    """
    if not getattr(settings, 'TOROB_ORDER_TRACKING_ENABLED', True):
        return _error('Order tracking integration is disabled.', status=403)

    auth_error = verify_torob_jwt(request)
    if auth_error is not None:
        return auth_error

    try:
        purchase_timestamp_gt = _parse_iso_utc(request.GET.get('purchase_timestamp_gt', ''))
    except ValueError as exc:
        return _error(f'Invalid purchase_timestamp_gt: {exc}', status=400)

    try:
        limit = _parse_limit(request.GET.get('limit'))
    except ValueError as exc:
        return _error(f'Invalid limit: {exc}', status=400)

    orders = (
        Order.objects.exclude(torob_clid='')
        .filter(created_at__gt=purchase_timestamp_gt)
        .prefetch_related('items__variant__perfume')
        .order_by('created_at', 'pk')[:limit]
    )

    return JsonResponse({
        'success': True,
        'data': [_serialize_order_for_torob(request, order) for order in orders],
    })
