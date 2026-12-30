"""
SnappPay Search Product Feed API endpoint.

Follows the official SnappPay / Searchwise Product Feed specification:
- Docs: https://academy.snapppay.ir/2026/05/04/search-plugin/
- Plugin reference: searchwise-woocommerce-plugin v1.0.2 (POST /wp-json/v1/product/feed)
"""

import hmac
import json
import math
from urllib.parse import unquote

from django.conf import settings
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from .models import PerfumeVariant

SNAPPPAY_DEFAULT_PAGE_SIZE = 100
SNAPPPAY_MAX_PAGE_SIZE = 200


def _error(message: str, status: int = 400) -> JsonResponse:
    return JsonResponse({'error': message}, status=status)


def verify_snapppay_api_key(request):
    """
    Verify optional x-api-key header when SNAPPPAY_SEARCH_API_KEY is configured.
    Returns None on success or a JsonResponse(401) on failure.
    """
    expected_key = getattr(settings, 'SNAPPPAY_SEARCH_API_KEY', '').strip()
    if not expected_key:
        return None

    provided_key = request.headers.get('x-api-key', '').strip()
    if not provided_key or not hmac.compare_digest(provided_key, expected_key):
        return _error('Invalid or missing x-api-key header.', status=401)

    return None


def _get_ordered_image_links(request, perfume) -> list[str]:
    images = list(perfume.images.all())
    images.sort(key=lambda img: (not img.is_primary, img.order, img.pk or 0))
    links: list[str] = []
    seen: set[str] = set()
    for img in images:
        if not img.image:
            continue
        url = request.build_absolute_uri(img.image.url)
        if url not in seen:
            seen.add(url)
            links.append(url)
    return links


def _format_multi(names: list[str]):
    if not names:
        return None
    return names[0] if len(names) == 1 else names


def _build_title(perfume, variant: PerfumeVariant) -> str:
    name = (perfume.name or '').strip()
    brand = (perfume.brand or '').strip()
    parts: list[str] = []

    if not name.startswith('عطر'):
        parts.append('عطر')
    if brand and brand.lower() not in name.lower():
        parts.append(brand)
    if name:
        parts.append(name)
    parts.append(f'حجم {variant.size} میلی لیتر')
    return ' '.join(parts)


def _build_description_specs(perfume, variant: PerfumeVariant) -> dict:
    specs: dict = {}
    if perfume.brand:
        specs['برند'] = perfume.brand
    specs['حجم'] = f'{variant.size} میلی لیتر'
    if perfume.gender:
        specs['جنسیت'] = perfume.gender.name
    if perfume.nature:
        specs['طبع'] = perfume.nature.name
    specs['ماندگاری'] = perfume.get_longevity_display()
    specs['پراکندگی'] = perfume.get_sillage_display()

    scent_families = _format_multi([sf.name for sf in perfume.scent_families.all()])
    if scent_families:
        specs['گروه بویایی'] = scent_families

    seasons = _format_multi([s.name for s in perfume.seasons.all()])
    if seasons:
        specs['فصل'] = seasons

    tastes = _format_multi([t.name for t in perfume.tastes.all()])
    if tastes:
        specs['طعم'] = tastes

    scents = _format_multi([s.name for s in perfume.scents.all()])
    if scents:
        specs['رایحه'] = scents

    return specs


def serialize_snapppay_variant(request, variant: PerfumeVariant, include_content: bool = False) -> dict:
    perfume = variant.perfume
    base_url = request.build_absolute_uri(perfume.get_absolute_url())
    link = f'{base_url}?size={variant.size}'

    categories = ['عطر و ادکلن']
    if perfume.gender:
        categories.append(f'عطر {perfume.gender.name}')

    shipping_cost = int(getattr(settings, 'SHIPPING_COST', 0) or 0)

    item = {
        'id': str(variant.sku),
        'slug': perfume.slug,
        'title': _build_title(perfume, variant),
        'subtitle': perfume.name_en.strip() if perfume.name_en and perfume.name_en.strip() else None,
        'link': link,
        'image_link': _get_ordered_image_links(request, perfume),
        'availability': 'instock' if variant.is_available else 'outofstock',
        'regular_price': int(variant.price),
        'sale_price': int(variant.final_price),
        'category': categories,
        'brand': perfume.brand,
        'short_description': perfume.seo_description,
        'description': _build_description_specs(perfume, variant),
        'size': f'{variant.size} میلی لیتر',
        'cost_shipping': shipping_cost,
        'shipping_cost': shipping_cost,
    }

    if include_content:
        item['content'] = str(perfume.description or '')

    return item


def _base_variants_queryset():
    return (
        PerfumeVariant.objects.filter(perfume__is_active=True)
        .select_related('perfume', 'perfume__gender', 'perfume__nature')
        .prefetch_related(
            'perfume__images',
            'perfume__scent_families',
            'perfume__seasons',
            'perfume__tastes',
            'perfume__scents',
        )
    )


def _parse_params(request) -> dict | None:
    if request.method == 'GET':
        return request.GET.dict()

    if not request.body:
        return {}

    try:
        data = json.loads(request.body.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        return None

    if not isinstance(data, dict):
        return None
    return data


def _parse_str_list(raw_value) -> list[str]:
    if raw_value is None:
        return []
    if isinstance(raw_value, list):
        items = [str(item).strip() for item in raw_value]
    elif isinstance(raw_value, (str, int)):
        items = [part.strip() for part in str(raw_value).split(',')]
    else:
        return []
    return [item for item in items if item]


def _parse_positive_int(raw_value, default: int, max_value: int | None = None) -> int:
    if raw_value is None or raw_value == '':
        return default
    if isinstance(raw_value, bool):
        raise ValueError('Must be a positive integer.')
    try:
        value = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError('Must be a positive integer.') from exc
    if value < 1:
        raise ValueError('Must be a positive integer.')
    if max_value is not None:
        return min(value, max_value)
    return value


def _parse_bool(raw_value) -> bool:
    if isinstance(raw_value, bool):
        return raw_value
    if isinstance(raw_value, (int, float)):
        return bool(raw_value)
    if isinstance(raw_value, str):
        return raw_value.strip().lower() in {'true', '1', 'yes'}
    return False


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def snapppay_product_feed_view(request):
    """
    SnappPay Search Product Feed endpoint:
    POST/GET /snapppay/v1/product/feed

    Supports:
    - Pagination: page (default 1), size/limit (default 100, max 200)
    - Lookup by ID/SKU: products (comma-separated or list) or id (single)
    - Lookup by slug: slugs (comma-separated or list) or slug (single)
    - Optional full content: include_content (bool, default false)
    - Optional auth header: x-api-key (enforced when SNAPPPAY_SEARCH_API_KEY is set)
    """
    auth_error = verify_snapppay_api_key(request)
    if auth_error is not None:
        return auth_error

    params = _parse_params(request)
    if params is None:
        return _error('Invalid JSON body.')

    include_content = _parse_bool(params.get('include_content', False))
    product_ids = _parse_str_list(params.get('products')) + _parse_str_list(params.get('id'))
    slug_list = [
        unquote(s) for s in (_parse_str_list(params.get('slugs')) + _parse_str_list(params.get('slug')))
    ]

    qs = _base_variants_queryset()

    # Lookup by specific product/variant IDs or SKUs.
    if product_ids:
        query = Q(sku__in=product_ids)
        numeric_ids = [int(pid) for pid in product_ids if pid.isdigit()]
        if numeric_ids:
            query |= Q(pk__in=numeric_ids) | Q(perfume_id__in=numeric_ids)
        variants = list(qs.filter(query).order_by('-pk'))
        total = len(variants)
        return JsonResponse({
            'count': total,
            'max_pages': 1 if total else 0,
            'current_page': 1,
            'products': [serialize_snapppay_variant(request, v, include_content) for v in variants],
        })

    # Lookup by specific product slugs.
    if slug_list:
        variants = list(qs.filter(perfume__slug__in=slug_list).order_by('-pk'))
        total = len(variants)
        return JsonResponse({
            'count': total,
            'max_pages': 1 if total else 0,
            'current_page': 1,
            'products': [serialize_snapppay_variant(request, v, include_content) for v in variants],
        })

    # Paginated list of all active product variants.
    try:
        page = _parse_positive_int(params.get('page'), default=1)
        raw_limit = params.get('limit') if params.get('limit') not in (None, '') else params.get('size')
        limit = _parse_positive_int(raw_limit, default=SNAPPPAY_DEFAULT_PAGE_SIZE, max_value=SNAPPPAY_MAX_PAGE_SIZE)
    except ValueError:
        return _error('page and size/limit must be positive integers.')

    qs = qs.order_by('-pk')
    total = qs.count()
    max_pages = math.ceil(total / limit) if total else 0
    offset = (page - 1) * limit
    page_variants = list(qs[offset:offset + limit])

    return JsonResponse({
        'count': total,
        'max_pages': max_pages,
        'current_page': page,
        'products': [serialize_snapppay_variant(request, v, include_content) for v in page_variants],
    })
