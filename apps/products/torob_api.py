"""
Torob Product API v3 endpoint and Ed25519 JWT verification.

Official docs:
- Product API v3: https://panel.torob.com/s/torobApiV3
- JWT token guide: https://panel.torob.com/s/torob_api_token_guide
"""

import base64
import json
import math
from urllib.parse import parse_qs, unquote, urlparse

import jwt
from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import PerfumeVariant

TOROB_API_VERSION = 'torob_api_v3'
TOROB_PAGE_SIZE = 100
TOROB_DEFAULT_PUBLIC_KEY = (
    '-----BEGIN PUBLIC KEY-----\n'
    'MCowBQYDK2VwAyEAt6Mu4T0pBORY11W+QeM35UsmLO3vsf+6yKpFDEImFk0=\n'
    '-----END PUBLIC KEY-----'
)

SUPPORTED_PAGE_SORTS = {'date_added_desc', 'date_updated_desc'}
CURSOR_SORT = 'product_id_desc'


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({'error': message}, status=status)


def _encode_cursor(variant_id: int) -> str:
    raw = json.dumps({'id': int(variant_id)}, separators=(',', ':')).encode('utf-8')
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _decode_cursor(cursor: str) -> int:
    if not isinstance(cursor, str) or not cursor.strip():
        raise ValueError('Invalid cursor.')
    padded = cursor.strip()
    padded += '=' * (-len(padded) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8'))
    except Exception as exc:
        raise ValueError('Invalid cursor.') from exc
    if not isinstance(payload, dict) or 'id' not in payload:
        raise ValueError('Invalid cursor.')
    variant_id = payload['id']
    if isinstance(variant_id, bool) or not isinstance(variant_id, int) or variant_id <= 0:
        raise ValueError('Invalid cursor.')
    return variant_id


def verify_torob_jwt(request):
    """
    Verify X-Torob-Token JWT signed by Torob with EdDSA (Ed25519).
    Returns None on success or a JsonResponse(401) on failure.
    """
    if not getattr(settings, 'TOROB_API_VERIFY_TOKEN', True):
        return None

    token = request.headers.get('X-Torob-Token', '').strip()
    if not token:
        return _error('Missing X-Torob-Token header.', status=401)

    public_key = getattr(settings, 'TOROB_API_PUBLIC_KEY', TOROB_DEFAULT_PUBLIC_KEY)
    expected_audience = request.get_host()

    try:
        jwt.decode(
            token,
            public_key,
            algorithms=['EdDSA'],
            audience=expected_audience,
            options={'require': ['exp', 'nbf', 'aud']},
        )
    except jwt.ExpiredSignatureError:
        return _error('Token has expired.', status=401)
    except jwt.ImmatureSignatureError:
        return _error('Token is not yet valid.', status=401)
    except jwt.InvalidAudienceError:
        return _error('Invalid token audience.', status=401)
    except jwt.InvalidTokenError:
        return _error('Invalid X-Torob-Token.', status=401)

    return None


def _get_ordered_image_links(request, perfume) -> list[str]:
    images = list(perfume.images.all())
    # Ensure primary image comes first, then by order/pk.
    images.sort(key=lambda img: (not img.is_primary, img.order, img.pk or 0))
    links: list[str] = []
    seen: set[str] = set()
    for img in images:
        if not img.image:
            continue
        url = request.build_absolute_uri(img.image.url)
        if len(url) <= 1000 and url not in seen:
            seen.add(url)
            links.append(url)
    return links


def _extract_url_lookup(url: str):
    parsed = urlparse(url.strip())
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        return None, None
    path_parts = [p for p in parsed.path.split('/') if p]
    if not path_parts:
        return None, None
    slug = unquote(path_parts[-1])
    size_values = parse_qs(parsed.query).get('size', [])
    size = int(size_values[0]) if size_values and size_values[0].isdigit() else None
    return slug, size


def serialize_torob_v3_variant(request, variant: PerfumeVariant) -> dict:
    perfume = variant.perfume
    base_url = request.build_absolute_uri(perfume.get_absolute_url())
    page_url = f'{base_url}?size={variant.size}'

    spec: dict[str, str | int] = {
        'برند': perfume.brand,
        'حجم': f'{variant.size} میلی لیتر',
        'ماندگاری': perfume.get_longevity_display(),
        'پراکندگی': perfume.get_sillage_display(),
    }
    if perfume.gender:
        spec['جنسیت'] = perfume.gender.name
    if perfume.nature:
        spec['طبع'] = perfume.nature.name

    item = {
        'page_unique': str(variant.sku)[:200],
        'page_url': page_url[:1500],
        'product_group_id': str(perfume.pk)[:200],
        'title': f'{perfume.name} حجم {variant.size} میلی لیتر'[:500],
        'subtitle': perfume.name_en.strip()[:500] if perfume.name_en and perfume.name_en.strip() else None,
        'current_price': int(variant.final_price),
        'old_price': int(variant.price) if variant.discount_percent > 0 else None,
        'availability': bool(variant.is_available),
        'category_name': (perfume.gender.name if perfume.gender else 'عطر و ادکلن')[:200],
        'image_links': _get_ordered_image_links(request, perfume),
        'spec': spec,
        'short_desc': perfume.seo_description[:500],
        'date_added': perfume.created_at.isoformat(),
        'date_updated': perfume.updated_at.isoformat(),
    }

    if getattr(settings, 'TOROBPAY_CLIENT_ID', ''):
        item['installment_providers'] = ['torobpay']

    return item


def _base_variants_queryset():
    return (
        PerfumeVariant.objects.filter(perfume__is_active=True)
        .select_related('perfume', 'perfume__gender', 'perfume__nature')
        .prefetch_related('perfume__images')
    )


def _is_non_empty_str_list(value) -> bool:
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(isinstance(item, str) and bool(item.strip()) for item in value)
    )


@csrf_exempt
@require_POST
def torob_api_v3_products_view(request):
    """
    Official Torob Product API v3 endpoint: POST /torob_api/v3/products
    """
    auth_error = verify_torob_jwt(request)
    if auth_error is not None:
        return auth_error

    try:
        payload = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return _error('Invalid JSON body.')

    if not isinstance(payload, dict):
        return _error('Request body must be a JSON object.')

    has_page_urls = 'page_urls' in payload
    has_page_uniques = 'page_uniques' in payload
    has_page = 'page' in payload
    has_sort = 'sort' in payload
    has_cursor = 'cursor' in payload

    mode_count = sum([
        has_page_urls,
        has_page_uniques,
        has_page or (has_sort and payload.get('sort') in SUPPORTED_PAGE_SORTS),
        has_cursor or (has_sort and payload.get('sort') == CURSOR_SORT),
    ])

    if mode_count == 0:
        return _error('Missing required query parameters.')
    if mode_count > 1:
        return _error('Conflicting query parameters. Use only one mode per request.')

    qs = _base_variants_queryset()

    # Mode 1: lookup by page_urls
    if has_page_urls:
        page_urls = payload.get('page_urls')
        if not _is_non_empty_str_list(page_urls):
            return _error('page_urls must be a non-empty list of strings.')

        from django.db.models import Q

        url_query = Q()
        has_valid_filter = False
        for raw_url in page_urls:
            slug, size = _extract_url_lookup(raw_url)
            if not slug:
                continue
            item_q = Q(perfume__slug=slug)
            if size is not None:
                item_q &= Q(size=size)
            url_query |= item_q
            has_valid_filter = True

        variants = list(qs.filter(url_query).order_by('-pk')) if has_valid_filter else []
        total = len(variants)
        return JsonResponse({
            'api_version': TOROB_API_VERSION,
            'current_page': 1,
            'total': total,
            'count': total,
            'max_pages': 1 if total else 0,
            'next_cursor': None,
            'products': [serialize_torob_v3_variant(request, v) for v in variants],
        })

    # Mode 2: lookup by page_uniques
    if has_page_uniques:
        page_uniques = payload.get('page_uniques')
        if not _is_non_empty_str_list(page_uniques):
            return _error('page_uniques must be a non-empty list of strings.')

        cleaned = [item.strip() for item in page_uniques]
        variants = list(qs.filter(sku__in=cleaned).order_by('-pk'))
        total = len(variants)
        return JsonResponse({
            'api_version': TOROB_API_VERSION,
            'current_page': 1,
            'total': total,
            'count': total,
            'max_pages': 1 if total else 0,
            'next_cursor': None,
            'products': [serialize_torob_v3_variant(request, v) for v in variants],
        })

    sort = payload.get('sort')
    if not isinstance(sort, str):
        return _error('sort is required and must be a string.')
    sort = sort.strip()

    # Mode 3: cursor-based pagination (product_id_desc)
    if sort == CURSOR_SORT:
        if any(key in payload for key in ('page', 'limit', 'size')):
            return _error('page, limit, and size are not allowed in cursor pagination mode.')

        if has_cursor:
            try:
                last_id = _decode_cursor(payload.get('cursor'))
            except ValueError as exc:
                return _error(str(exc))
            qs = qs.filter(pk__lt=last_id)

        rows = list(qs.order_by('-pk')[:TOROB_PAGE_SIZE + 1])
        has_more = len(rows) > TOROB_PAGE_SIZE
        page_variants = rows[:TOROB_PAGE_SIZE]
        next_cursor = _encode_cursor(page_variants[-1].pk) if has_more and page_variants else None

        return JsonResponse({
            'api_version': TOROB_API_VERSION,
            'current_page': None,
            'total': None,
            'count': len(page_variants),
            'max_pages': None,
            'next_cursor': next_cursor,
            'products': [serialize_torob_v3_variant(request, v) for v in page_variants],
        })

    # Mode 4: page-based pagination (date_added_desc / date_updated_desc)
    if sort not in SUPPORTED_PAGE_SORTS:
        return _error(
            'Unsupported sort value. Use date_added_desc, date_updated_desc, or product_id_desc.'
        )

    if has_cursor:
        return _error('cursor is only supported with sort=product_id_desc.')

    page = payload.get('page')
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        return _error('page must be a positive integer starting at 1.')

    if sort == 'date_added_desc':
        qs = qs.order_by('-perfume__created_at', '-pk')
    else:
        qs = qs.order_by('-perfume__updated_at', '-pk')

    total = qs.count()
    max_pages = math.ceil(total / TOROB_PAGE_SIZE) if total else 0
    offset = (page - 1) * TOROB_PAGE_SIZE
    page_variants = list(qs[offset:offset + TOROB_PAGE_SIZE])

    return JsonResponse({
        'api_version': TOROB_API_VERSION,
        'current_page': page,
        'total': total,
        'count': total,
        'max_pages': max_pages,
        'next_cursor': None,
        'products': [serialize_torob_v3_variant(request, v) for v in page_variants],
    })
