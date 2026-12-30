import json
import math
from urllib.parse import parse_qs, unquote, urlparse
from django.conf import settings
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.db.models import (
    Q, Count, Exists, OuterRef, Prefetch,
    Subquery, F, ExpressionWrapper, IntegerField, Case, When, Value,
)
from django.db.models.functions import Coalesce
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from .models import (
    Perfume, Gender, Season, Nature, Taste,
    ScentFamily, PerfumeVariant, Wishlist,
    Review, ReviewLike,
)
from .presentation import build_note_layers, build_product_profile
from .search import search_perfumes, search_perfume_ids
from apps.orders.models import Order
from apps.orders.eitaayar import notify_admin_new_review

# ==========================================
# Normalize Persian text for search.
# ==========================================
def normalize_persian(text):
    """نرمال‌سازی کاراکترهای مشابه فارسی/عربی به فرم یکسان"""
    replacements = {
        'آ': 'ا',
        'أ': 'ا',
        'إ': 'ا',
        'ي': 'ی',
        'ك': 'ک',
        'ة': 'ه',
        'ؤ': 'و',
        'ئ': 'ی',
        '\u200c': '',  # Zero-width non-joiner.
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text


def get_search_variants(query):
    """تولید نسخه‌های مختلف عبارت جستجو برای تطبیق هوشمند"""
    variants = {query}

    # Normalize alef with madda to alef.
    normalized = normalize_persian(query)
    variants.add(normalized)

    # Also try the reverse replacement.
    expanded = normalized.replace('ا', 'آ')
    variants.add(expanded)

    # Remove empty variants.
    variants.discard('')
    return variants


def build_fuzzy_q(query, fields):
    """ساخت Q object برای جستجوی هوشمند فارسی در فیلدهای مشخص"""
    variants = get_search_variants(query)
    q = Q()
    for variant in variants:
        for field in fields:
            q |= Q(**{f'{field}__icontains': variant})
    return q


def get_filter_list(request, param_name):
    """استخراج لیست فیلترها از GET (چه به صورت کلیدهای تکراری چه به صورت جدا شده با کاما)"""
    raw_list = request.GET.getlist(param_name)
    result = []
    for item in raw_list:
        if not item:
            continue
        for sub_item in item.split(','):
            val = sub_item.strip()
            if val and val not in result:
                result.append(val)
    return result


def product_list_view(request):
    """لیست محصولات با فیلترهای چندتایی"""
    perfumes = Perfume.objects.filter(is_active=True).select_related(
        'gender', 'nature'
    ).prefetch_related('variants', 'images', 'seasons', 'tastes', 'scent_families')

    # Sidebar categories.
    genders = Gender.objects.all()
    natures = Nature.objects.all()
    tastes = Taste.objects.all()
    seasons = Season.objects.all()
    scent_families = ScentFamily.objects.all()

    # Filters.
    selected_genders = get_filter_list(request, 'gender')
    selected_natures = get_filter_list(request, 'nature')
    selected_tastes = get_filter_list(request, 'taste')
    selected_seasons = get_filter_list(request, 'season')
    selected_scent_families = get_filter_list(request, 'scent_family')
    search_query = request.GET.get('q', '').strip()
    has_explicit_sort = 'sort' in request.GET and request.GET.get('sort') not in ('', 'relevance')
    sort = request.GET.get('sort', 'newest')
    only_available = request.GET.get('available') in ['1', 'true', 'on']
    only_discount = request.GET.get('discount') in ['1', 'true', 'on']

    if selected_genders:
        perfumes = perfumes.filter(gender__slug__in=selected_genders)

    if selected_natures:
        perfumes = perfumes.filter(
            Q(nature_scores__nature__slug__in=selected_natures, nature_scores__percent__gte=50)
            | Q(nature_scores__isnull=True, nature__slug__in=selected_natures)
        )

    if selected_tastes:
        perfumes = perfumes.filter(tastes__slug__in=selected_tastes)

    if selected_seasons:
        perfumes = perfumes.filter(seasons__slug__in=selected_seasons)

    if selected_scent_families:
        perfumes = perfumes.filter(scent_families__slug__in=selected_scent_families)

    if only_available:
        perfumes = perfumes.filter(variants__stock__gt=0)

    if only_discount:
        perfumes = perfumes.filter(variants__discount_percent__gt=0)

    if search_query and not has_explicit_sort:
        perfumes_for_pagination, _ = search_perfumes(
            perfumes,
            search_query,
            include_description=True,
            sort_by_relevance=True,
        )
    else:
        if search_query:
            matched_ids = search_perfume_ids(
                perfumes,
                search_query,
                include_description=True,
            )
            perfumes = perfumes.filter(pk__in=matched_ids)

        # Check whether any variant has stock above zero.
        has_stock = PerfumeVariant.objects.filter(
            perfume=OuterRef('pk'),
            stock__gt=0,
        )
        perfumes = perfumes.annotate(
            is_in_stock=Case(
                When(Exists(has_stock), then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )

        # Place available products before unavailable products.
        if sort in ('price_low', 'price_high'):
            effective_price = Case(
                When(
                    discount_percent__gt=0,
                    then=ExpressionWrapper(
                        F('price') - (F('price') * F('discount_percent') / 100),
                        output_field=IntegerField()
                    )
                ),
                default=F('price'),
                output_field=IntegerField()
            )
            v50_price = PerfumeVariant.objects.filter(
                perfume=OuterRef('pk'),
                size=50
            ).annotate(eff_price=effective_price).values('eff_price')[:1]

            fallback_price = PerfumeVariant.objects.filter(
                perfume=OuterRef('pk')
            ).order_by('size').annotate(eff_price=effective_price).values('eff_price')[:1]

            perfumes = perfumes.annotate(
                sort_price=Coalesce(
                    Subquery(v50_price),
                    Subquery(fallback_price),
                    Value(0),
                )
            )
            if sort == 'price_low':
                perfumes = perfumes.order_by('-is_in_stock', 'sort_price', '-created_at')
            else:
                perfumes = perfumes.order_by('-is_in_stock', '-sort_price', '-created_at')
        elif sort == 'popular':
            perfumes = perfumes.order_by('-is_in_stock', '-views_count', '-created_at')
        elif sort == 'oldest':
            perfumes = perfumes.order_by('-is_in_stock', 'created_at')
        else:  # newest
            perfumes = perfumes.order_by('-is_in_stock', '-created_at')

        perfumes_for_pagination = perfumes.distinct()

    # Count filtered results before pagination.

    # Show 12 products per page.
    per_page = 12
    paginator = Paginator(perfumes_for_pagination, per_page)
    total_count = paginator.count
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)

    # Build the page number range with ellipses.
    elided_page_range = paginator.get_elided_page_range(
        number=page_obj.number,
        on_each_side=1,
        on_ends=1,
    )

    # Build labels for the active filters.
    active_chips = []
    for g in genders:
        if g.slug in selected_genders:
            active_chips.append({'type': 'gender', 'value': g.slug, 'label': g.name})
    for n in natures:
        if n.slug in selected_natures:
            active_chips.append({'type': 'nature', 'value': n.slug, 'label': f"طبع {n.name}"})
    for t in tastes:
        if t.slug in selected_tastes:
            active_chips.append({'type': 'taste', 'value': t.slug, 'label': f"طعم {t.name}"})
    for s in seasons:
        if s.slug in selected_seasons:
            active_chips.append({'type': 'season', 'value': s.slug, 'label': f"فصل {s.name}"})
    for sf in scent_families:
        if sf.slug in selected_scent_families:
            active_chips.append({'type': 'scent_family', 'value': sf.slug, 'label': sf.name})
    if only_available:
        active_chips.append({'type': 'available', 'value': '1', 'label': 'فقط کالاهای موجود'})
    if only_discount:
        active_chips.append({'type': 'discount', 'value': '1', 'label': 'فقط کالاهای تخفیف‌دار'})

    has_active_filters = bool(active_chips)

    context = {
        'perfumes': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'total_count': total_count,
        'elided_page_range': elided_page_range,
        'genders': genders,
        'natures': natures,
        'tastes': tastes,
        'seasons': seasons,
        'scent_families': scent_families,
        'selected_genders': selected_genders,
        'selected_natures': selected_natures,
        'selected_tastes': selected_tastes,
        'selected_seasons': selected_seasons,
        'selected_scent_families': selected_scent_families,
        'only_available': only_available,
        'only_discount': only_discount,
        'active_chips': active_chips,
        'has_active_filters': has_active_filters,
        'search_query': search_query,
        'current_sort': sort,
    }
    return render(request, 'products/product_list.html', context)


def product_detail_view(request, slug):
    """جزئیات محصول"""
    slug = unquote(slug)
    perfume = get_object_or_404(
        Perfume.objects.select_related(
            'gender', 'nature'
        ).prefetch_related(
            'variants', 'images', 'season_scores__season', 'taste_scores__taste',
            'scent_scores__scent', 'nature_scores__nature',
            'scent_families', 'perfume_notes__note',
        ),
        slug=slug,
        is_active=True,
    )

    # Increment the view count.
    perfume.increment_views()

    # Related products.
    related_perfumes = Perfume.objects.filter(
        is_active=True,
        gender=perfume.gender
    ).exclude(pk=perfume.pk).prefetch_related('variants', 'images')[:4]

    # Check whether the product is wishlisted.
    is_wishlisted = False
    if request.user.is_authenticated:
        is_wishlisted = Wishlist.objects.filter(
            user=request.user, perfume=perfume
        ).exists()

    approved_replies = Review.objects.filter(
        is_approved=True,
    ).select_related('user').annotate(
        total_likes=Count('likes'),
    )

    # Reviews.
    reviews_qs = Review.objects.filter(
        perfume=perfume,
        parent__isnull=True,
        is_approved=True,
    ).select_related('user').prefetch_related(
        Prefetch('replies', queryset=approved_replies),
    ).annotate(
        total_likes=Count('likes'),
    ).order_by('-created_at')
    # Check the current user's likes and purchase history.

    reviews_page = Paginator(reviews_qs, 10).get_page(
        request.GET.get('reviews_page', 1)
    )
    reviews = list(reviews_page.object_list)
    review_ids = set()
    review_author_ids = set()
    for review in reviews:
        review_ids.add(review.pk)
        review_author_ids.add(review.user_id)
        for reply in review.replies.all():
            review_ids.add(reply.pk)
            review_author_ids.add(reply.user_id)

    user_liked_reviews = set()
    if request.user.is_authenticated and review_ids:
        # The current user's review likes.
        user_liked_reviews = set(
            ReviewLike.objects.filter(
                user=request.user,
                review_id__in=review_ids,
            ).values_list('review_id', flat=True)
        )

    buyer_user_ids = set()
    # Identify purchasers of this product.
    paid_statuses = ['processing', 'shipped', 'delivered']
    if review_author_ids:
        buyer_user_ids = set(
            Order.objects.filter(
                status__in=paid_statuses,
                user_id__in=review_author_ids,
                items__variant__perfume=perfume,
            ).values_list('user_id', flat=True).distinct()
        )

    # Count all approved reviews.
    reviews_count = Review.objects.filter(
        perfume=perfume, is_approved=True,
    ).count()

    # Build Torob-compatible product meta tags and JSON-LD Product schema.
    # Support independent URLs per volume via ?size=50 / ?size=100.
    requested_size_raw = request.GET.get('size', '').strip()
    requested_variant = None
    if requested_size_raw.isdigit():
        requested_size = int(requested_size_raw)
        for v in perfume.variants.all():
            if v.size == requested_size:
                requested_variant = v
                break

    selected_variant = requested_variant or perfume.default_variant
    is_in_stock = bool(selected_variant and selected_variant.is_available)
    base_product_url = request.build_absolute_uri(perfume.get_absolute_url())
    product_url = (
        f'{base_product_url}?size={requested_variant.size}'
        if requested_variant
        else base_product_url
    )
    selected_volume_display = (
        f'{requested_variant.size} میلی لیتر'
        if requested_variant
        else perfume.specs_volume
    )
    primary_image = perfume.primary_image
    product_image_url = (
        request.build_absolute_uri(primary_image.image.url) if primary_image else ''
    )
    product_meta_name = (
        f'{perfume.name} حجم {selected_variant.size} میلی لیتر'
        if selected_variant
        else perfume.name
    )
    product_meta = {
        'id': selected_variant.sku if selected_variant else str(perfume.pk),
        'name': product_meta_name,
        'availability': 'instock' if is_in_stock else 'outofstock',
        'price': selected_variant.final_price if selected_variant else None,
        'old_price': (
            selected_variant.price
            if selected_variant and selected_variant.discount_percent > 0
            else None
        ),
    }

    schema_payload = {
        '@context': 'https://schema.org',
        '@type': 'Product',
        'name': product_meta_name,
        'description': perfume.seo_description,
        'url': product_url,
    }
    if perfume.brand:
        schema_payload['brand'] = {
            '@type': 'Brand',
            'name': perfume.brand,
        }
    if product_image_url:
        schema_payload['image'] = [product_image_url]
    if selected_variant:
        schema_payload['sku'] = selected_variant.sku
        schema_payload['additionalProperty'] = [
            {
                '@type': 'PropertyValue',
                'name': 'حجم',
                'value': f'{selected_variant.size} میلی لیتر',
            }
        ]
        schema_payload['offers'] = {
            '@type': 'Offer',
            'url': product_url,
            'priceCurrency': 'IRR',
            'price': selected_variant.final_price * 10,
            'availability': (
                'https://schema.org/InStock'
                if is_in_stock
                else 'https://schema.org/OutOfStock'
            ),
            'itemCondition': 'https://schema.org/NewCondition',
        }
    serialized_schema = json.dumps(schema_payload, ensure_ascii=False)
    product_schema_json = mark_safe(
        serialized_schema.replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
    )

    breadcrumb_items = [
        {
            '@type': 'ListItem',
            'position': 1,
            'name': 'خانه',
            'item': f'https://{settings.SITE_DOMAIN}{reverse("core:home")}',
        },
        {
            '@type': 'ListItem',
            'position': 2,
            'name': 'عطرها',
            'item': f'https://{settings.SITE_DOMAIN}{reverse("products:list")}',
        },
    ]
    if perfume.gender:
        breadcrumb_items.append(
            {
                '@type': 'ListItem',
                'position': 3,
                'name': perfume.gender.name,
                'item': f'https://{settings.SITE_DOMAIN}{reverse("products:list")}?gender={perfume.gender.slug}',
            }
        )
    breadcrumb_items.append(
        {
            '@type': 'ListItem',
            'position': len(breadcrumb_items) + 1,
            'name': perfume.name,
            'item': f'https://{settings.SITE_DOMAIN}{perfume.get_absolute_url()}',
        }
    )
    breadcrumb_schema_payload = {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': breadcrumb_items,
    }
    serialized_breadcrumb_schema = json.dumps(breadcrumb_schema_payload, ensure_ascii=False)
    breadcrumb_schema_json = mark_safe(
        serialized_breadcrumb_schema.replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
    )

    context = {
        'perfume': perfume,
        'product_profile': build_product_profile(perfume),
        'note_layers': build_note_layers(perfume),
        'related_perfumes': related_perfumes,
        'is_wishlisted': is_wishlisted,
        'reviews': reviews_page,
        'reviews_count': reviews_count,
        'buyer_user_ids': buyer_user_ids,
        'user_liked_reviews': user_liked_reviews,
        'selected_variant': selected_variant,
        'selected_volume_display': selected_volume_display,
        'product_url': product_url,
        'product_meta': product_meta,
        'product_schema_json': product_schema_json,
        'breadcrumb_schema_json': breadcrumb_schema_json,
    }
    return render(request, 'products/product_detail.html', context)


def products_by_gender_view(request, slug):
    """لیست محصولات بر اساس جنسیت"""
    slug = unquote(slug)
    return redirect(f"{reverse('products:list')}?gender={slug}")


def products_by_nature_view(request, slug):
    """لیست محصولات بر اساس طبع"""
    slug = unquote(slug)
    return redirect(f"{reverse('products:list')}?nature={slug}")


def products_by_taste_view(request, slug):
    """لیست محصولات بر اساس طعم"""
    slug = unquote(slug)
    return redirect(f"{reverse('products:list')}?taste={slug}")


def search_view(request):
    """جستجوی هوشمند محصولات"""
    query = request.GET.get('q', '').strip()
    perfumes = []

    if query:
        base_qs = Perfume.objects.filter(is_active=True).select_related(
            'gender', 'nature'
        ).prefetch_related('variants', 'images', 'seasons', 'tastes', 'scent_families')
        perfumes, _ = search_perfumes(
            base_qs,
            query,
            include_description=True,
            sort_by_relevance=True,
        )

    context = {
        'perfumes': perfumes,
        'query': query,
    }
    return render(request, 'products/search_results.html', context)


def live_search_api(request):
    """API جستجوی لحظه‌ای (Live Search) — بازگرداندن نتایج رتبه‌بندی‌شده JSON"""
    query = request.GET.get('q', '').strip()

    if not query or len(query) < 2:
        return JsonResponse({'results': [], 'total': 0})

    base_qs = Perfume.objects.filter(is_active=True).select_related(
        'gender',
    ).prefetch_related(
        'variants', 'images',
    )

    perfumes, total = search_perfumes(
        base_qs,
        query,
        include_description=False,
        sort_by_relevance=True,
        limit=8,
    )

    results = []
    for perfume in perfumes:

        # Primary image.
        primary_img = perfume.primary_image
        image_url = primary_img.image.url if primary_img else ''

        # Display the available 50 ml or 100 ml variant.
        variant = perfume.display_variant or perfume.variant_50

        price = variant.price if variant else 0
        final_price = variant.final_price if variant else 0
        discount_percent = variant.discount_percent if variant else 0
        has_discount = discount_percent > 0

        results.append({
            'id': perfume.pk,
            'name': perfume.name,
            'brand': perfume.brand,
            'slug': perfume.slug,
            'url': perfume.get_absolute_url(),
            'image_url': image_url,
            'gender': perfume.gender.name if perfume.gender else '',
            'price': price,
            'final_price': final_price,
            'has_discount': has_discount,
            'discount_percent': discount_percent,
            'is_available': perfume.is_available,
        })

    return JsonResponse({
        'results': results,
        'total': total,
        'query': query,
    })


def _serialize_torob_variant(request, variant):
    perfume = variant.perfume
    base_url = request.build_absolute_uri(perfume.get_absolute_url())
    primary_image = perfume.primary_image
    image_links = [
        request.build_absolute_uri(img.image.url)
        for img in perfume.images.all()
        if img.image
    ]
    primary_image_url = (
        request.build_absolute_uri(primary_image.image.url)
        if primary_image and primary_image.image
        else (image_links[0] if image_links else '')
    )

    spec = {
        'برند': perfume.brand,
        'حجم': f'{variant.size} میلی لیتر',
        'ماندگاری': perfume.get_longevity_display(),
        'پراکندگی': perfume.get_sillage_display(),
    }
    if perfume.gender:
        spec['جنسیت'] = perfume.gender.name
    if perfume.nature:
        spec['طبع'] = perfume.nature.name

    return {
        'title': f'{perfume.name} حجم {variant.size} میلی لیتر',
        'page_unique': variant.sku,
        'current_price': variant.final_price,
        'old_price': variant.price if variant.discount_percent > 0 else 0,
        'availability': 'instock' if variant.is_available else 'outofstock',
        'category_name': perfume.gender.name if perfume.gender else 'عطر و ادکلن',
        'image_link': primary_image_url,
        'image_links': image_links,
        'page_url': f'{base_url}?size={variant.size}',
        'short_desc': perfume.seo_description,
        'spec': spec,
    }


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def torob_products_api(request):
    """API رسمی ترب — ثبت هر حجم (۵۰ میل و ۱۰۰ میل) به‌عنوان رکورد مستقل با قیمت جداگانه."""
    if request.method == 'POST':
        try:
            payload = json.loads(request.body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
    else:
        payload = request.GET

    variants_qs = PerfumeVariant.objects.filter(
        perfume__is_active=True,
    ).select_related(
        'perfume', 'perfume__gender', 'perfume__nature',
    ).prefetch_related(
        'perfume__images',
    )

    page_unique = payload.get('page_unique')
    page_uniques = payload.get('page_uniques')
    page_url = payload.get('page_url')

    if page_unique:
        variants_qs = variants_qs.filter(sku=str(page_unique).strip())
    elif page_uniques:
        if isinstance(page_uniques, str):
            uniques = [u.strip() for u in page_uniques.split(',') if u.strip()]
        elif isinstance(page_uniques, list):
            uniques = [str(u).strip() for u in page_uniques if str(u).strip()]
        else:
            uniques = []
        variants_qs = variants_qs.filter(sku__in=uniques)
    elif page_url:
        parsed = urlparse(str(page_url).strip())
        path_parts = [p for p in parsed.path.split('/') if p]
        slug = unquote(path_parts[-1]) if path_parts else ''
        size_values = parse_qs(parsed.query).get('size', [])
        if slug:
            variants_qs = variants_qs.filter(perfume__slug=slug)
            if size_values and size_values[0].isdigit():
                variants_qs = variants_qs.filter(size=int(size_values[0]))
        else:
            variants_qs = variants_qs.none()

    sort = str(payload.get('sort', 'date_updated_desc')).strip()
    if sort == 'date_added_desc':
        variants_qs = variants_qs.order_by('-perfume__created_at', 'size', 'pk')
    else:
        variants_qs = variants_qs.order_by('-perfume__updated_at', 'size', 'pk')

    total_count = variants_qs.count()
    per_page = 100
    max_pages = max(1, math.ceil(total_count / per_page)) if total_count else 1

    try:
        page = int(payload.get('page', 1))
    except (TypeError, ValueError):
        page = 1
    page = max(1, page)

    if page_unique or page_uniques or page_url:
        page_variants = list(variants_qs)
    else:
        offset = (page - 1) * per_page
        page_variants = list(variants_qs[offset:offset + per_page])

    products = [_serialize_torob_variant(request, v) for v in page_variants]
    return JsonResponse({
        'api_version': 'torob_api_v3',
        'current_page': page,
        'total': total_count,
        'count': total_count,
        'max_pages': max_pages,
        'products': products,
    })


@login_required
@require_POST
def toggle_wishlist_view(request):
    """اضافه/حذف محصول از علاقه‌مندی‌ها (AJAX)"""
    perfume_id = request.POST.get('perfume_id')
    try:
        perfume = Perfume.objects.get(pk=perfume_id)
    except Perfume.DoesNotExist:
        return JsonResponse({'error': 'محصول یافت نشد'}, status=404)

    wishlist, created = Wishlist.objects.get_or_create(
        user=request.user, perfume=perfume
    )

    if not created:
        wishlist.delete()
        return JsonResponse({'status': 'removed', 'message': 'از علاقه‌مندی‌ها حذف شد'})

    return JsonResponse({'status': 'added', 'message': 'به علاقه‌مندی‌ها اضافه شد'})


@login_required
def wishlist_view(request):
    """لیست علاقه‌مندی‌ها"""
    wishlists = Wishlist.objects.filter(
        user=request.user
    ).select_related('perfume').prefetch_related(
        'perfume__variants', 'perfume__images'
    )

    context = {
        'wishlists': wishlists,
    }
    return render(request, 'products/wishlist.html', context)


@login_required
@require_POST
def add_review_view(request, slug):
    """ثبت نظر جدید برای محصول"""
    slug = unquote(slug)
    perfume = get_object_or_404(Perfume, slug=slug, is_active=True)

    body = request.POST.get('body', '').strip()
    parent_id = request.POST.get('parent_id')
    review_url = f'{perfume.get_absolute_url()}#reviews'

    if not body:
        messages.error(request, 'لطفاً متن نظر را وارد کنید.')
        return redirect(review_url)

    if len(body) > 1000:
        messages.error(request, 'متن نظر نباید بیشتر از ۱۰۰۰ کاراکتر باشد.')
        return redirect(review_url)

    parent = None
    if parent_id:
        parent = Review.objects.filter(
            pk=parent_id, perfume=perfume, is_approved=True, parent__isnull=True
        ).first()

    review = Review.objects.create(
        user=request.user,
        perfume=perfume,
        parent=parent,
        body=body,
        is_approved=False,
    )
    notify_admin_new_review(review.id)

    messages.success(request, 'نظر شما ثبت شد و پس از تأیید نمایش داده خواهد شد.')
    return redirect(review_url)


@login_required
@require_POST
def toggle_review_like_view(request, review_id):
    """لایک/آنلایک نظر (AJAX)"""
    try:
        review = Review.objects.get(pk=review_id, is_approved=True)
    except Review.DoesNotExist:
        return JsonResponse({'error': 'نظر یافت نشد'}, status=404)

    like, created = ReviewLike.objects.get_or_create(
        user=request.user, review=review
    )

    if not created:
        like.delete()
        return JsonResponse({
            'status': 'unliked',
            'likes_count': review.likes.count(),
        })

    return JsonResponse({
        'status': 'liked',
        'likes_count': review.likes.count(),
    })
