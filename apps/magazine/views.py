"""ویوها و اندپوینت‌های مجله تخصصی عطر رایحا."""

import json
import os
from datetime import datetime
from urllib.parse import unquote

from django.conf import settings
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import login_required
from django.core.files.storage import default_storage
from django.core.paginator import Paginator
from django.db.models import Case, Count, F, IntegerField, Prefetch, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_GET, require_POST
from django_ratelimit.decorators import ratelimit

from apps.core.models import SiteSettings
from apps.orders.eitaayar import notify_admin_new_magazine_comment
from apps.products.models import Perfume
from apps.products.views import build_fuzzy_q

from .forms import ArticleCommentForm
from .image_utils import (
    MAX_CONTENT_IMAGE_WIDTH,
    ImageValidationError,
    optimize_image_to_webp,
)
from .models import (
    Article,
    ArticleBookmark,
    ArticleComment,
    ArticleLike,
    Author,
    MagazineCategory,
    Tag,
)
from .services import render_article_content

def _published_filter_q(prefix='articles__'):
    now = timezone.now()
    return (
        Q(**{f'{prefix}status': Article.Status.PUBLISHED, f'{prefix}published_at__isnull': True})
        | Q(**{f'{prefix}status': Article.Status.PUBLISHED, f'{prefix}published_at__lte': now})
        | Q(**{f'{prefix}status': Article.Status.SCHEDULED, f'{prefix}published_at__lte': now})
    )


def _published_articles_qs():
    return (
        Article.objects.published()
        .select_related('category', 'author')
        .prefetch_related('tags')
        .annotate(likes_total=Count('likes', distinct=True))
    )


def _abs_url(path_or_url):
    text = str(path_or_url or '').strip()
    if not text:
        return ''
    if text.startswith(('http://', 'https://')):
        return text
    domain = getattr(settings, 'SITE_DOMAIN', 'rayhaperfume.ir')
    if not text.startswith('/'):
        text = '/' + text
    return f'https://{domain}{text}'


def _safe_json_ld(payload):
    serialized = json.dumps(payload, ensure_ascii=False)
    return mark_safe(
        serialized.replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
    )


def _build_breadcrumb_schema(items):
    return {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': [
            {
                '@type': 'ListItem',
                'position': idx,
                'name': name,
                'item': _abs_url(url),
            }
            for idx, (name, url) in enumerate(items, 1)
        ],
    }


def _build_organization_schema():
    site_settings = SiteSettings.get_settings()
    org = {
        '@type': 'Organization',
        'name': site_settings.site_name or 'عطر رایحا',
        'url': _abs_url('/'),
    }
    if site_settings.logo:
        org['logo'] = {
            '@type': 'ImageObject',
            'url': _abs_url(site_settings.logo.url),
        }
    return org


def _paginate_queryset(request, queryset, per_page=9):
    paginator = Paginator(queryset, per_page)
    page_number = request.GET.get('page', 1)
    page_obj = paginator.get_page(page_number)
    elided_page_range = paginator.get_elided_page_range(
        number=page_obj.number,
        on_each_side=1,
        on_ends=1,
    )
    return page_obj, paginator, elided_page_range


def _build_pagination_urls(base_path, page_obj, extra_query=''):
    def _page_url(page_num):
        params = []
        if extra_query:
            params.append(extra_query)
        if page_num > 1:
            params.append(f'page={page_num}')
        qs = '&'.join(params)
        return _abs_url(f'{base_path}?{qs}' if qs else base_path)

    canonical_url = _page_url(page_obj.number)
    prev_url = _page_url(page_obj.previous_page_number()) if page_obj.has_previous() else ''
    next_url = _page_url(page_obj.next_page_number()) if page_obj.has_next() else ''
    return canonical_url, prev_url, next_url


def _get_sidebar_taxonomy():
    categories = list(
        MagazineCategory.objects.filter(is_active=True)
        .annotate(published_count=Count('articles', filter=_published_filter_q(), distinct=True))
        .order_by('order', 'id')
    )
    popular_tags = list(
        Tag.objects.annotate(
            published_count=Count('articles', filter=_published_filter_q(), distinct=True)
        )
        .filter(published_count__gt=0)
        .order_by('-published_count', 'name')[:12]
    )
    return categories, popular_tags


def magazine_home_view(request):
    """صفحه اصلی مجله عطر رایحا."""
    base_qs = _published_articles_qs()
    selected_category_slug = unquote(request.GET.get('category', '').strip())
    selected_category = None

    filtered_latest_qs = base_qs.order_by('-published_at', '-created_at')
    if selected_category_slug:
        selected_category = MagazineCategory.objects.filter(
            slug=selected_category_slug,
            is_active=True,
        ).first()
        if selected_category:
            filtered_latest_qs = filtered_latest_qs.filter(category=selected_category)

    featured_articles = list(
        base_qs.filter(is_featured=True).order_by('-published_at', '-created_at')[:3]
    )
    recommended_articles = list(
        base_qs.filter(is_recommended=True).order_by('-published_at', '-created_at')[:4]
    )
    most_viewed_articles = list(
        base_qs.order_by('-views_count', '-published_at', '-created_at')[:5]
    )

    page_obj, paginator, elided_page_range = _paginate_queryset(request, filtered_latest_qs, per_page=9)
    categories, popular_tags = _get_sidebar_taxonomy()

    extra_qs = f'category={selected_category.slug}' if selected_category else ''
    canonical_url, prev_url, next_url = _build_pagination_urls(
        reverse('magazine:home'), page_obj, extra_query=extra_qs
    )
    if selected_category:
        canonical_url = _abs_url(selected_category.get_absolute_url())

    schemas = [
        {
            '@context': 'https://schema.org',
            '@type': 'Blog',
            'name': 'مجله عطر رایحا',
            'description': 'مرجع تخصصی مقالات عطر و ادکلن، رایحه‌شناسی، راهنمای خرید و بررسی تخصصی عطرها در فروشگاه عطر رایحا.',
            'url': _abs_url(reverse('magazine:home')),
            'publisher': _build_organization_schema(),
        },
        _build_breadcrumb_schema([
            ('خانه', reverse('core:home')),
            ('مجله عطر', reverse('magazine:home')),
        ]),
    ]

    context = {
        'featured_articles': featured_articles,
        'recommended_articles': recommended_articles,
        'most_viewed_articles': most_viewed_articles,
        'latest_articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'categories': categories,
        'popular_tags': popular_tags,
        'selected_category': selected_category,
        'canonical_url': canonical_url,
        'prev_url': prev_url,
        'next_url': next_url,
        'robots_meta': 'noindex, follow' if (selected_category or paginator.count == 0 and page_obj.number > 1) else 'index, follow',
        'schema_json': _safe_json_ld(schemas),
    }
    return render(request, 'magazine/magazine_home.html', context)


def article_list_view(request):
    """آرشیو کامل مقالات مجله با مرتب‌سازی و صفحه‌بندی."""
    sort = request.GET.get('sort', 'newest').strip()
    qs = _published_articles_qs()
    if sort == 'popular':
        qs = qs.order_by('-views_count', '-published_at')
    elif sort == 'oldest':
        qs = qs.order_by('published_at', 'created_at')
    else:
        sort = 'newest'
        qs = qs.order_by('-published_at', '-created_at')

    page_obj, paginator, elided_page_range = _paginate_queryset(request, qs, per_page=12)
    categories, popular_tags = _get_sidebar_taxonomy()

    canonical_url, prev_url, next_url = _build_pagination_urls(
        reverse('magazine:article_list'),
        page_obj,
        extra_query='' if sort == 'newest' else f'sort={sort}',
    )
    robots_meta = 'noindex, follow' if (sort != 'newest' or paginator.count == 0) else 'index, follow'

    return render(request, 'magazine/article_archive.html', {
        'archive_title': 'همه مقالات مجله عطر رایحا',
        'archive_description': 'آرشیو جامع مقالات تخصصی دنیای عطر و ادکلن، بررسی رایحه‌ها و راهنمای انتخاب هوشمندانه.',
        'archive_type': 'all',
        'articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'current_sort': sort,
        'categories': categories,
        'popular_tags': popular_tags,
        'canonical_url': canonical_url,
        'prev_url': prev_url,
        'next_url': next_url,
        'robots_meta': robots_meta,
        'schema_json': _safe_json_ld([
            _build_breadcrumb_schema([
                ('خانه', reverse('core:home')),
                ('مجله عطر', reverse('magazine:home')),
                ('همه مقالات', reverse('magazine:article_list')),
            ])
        ]),
    })


def category_detail_view(request, slug):
    """صفحه اختصاصی دسته‌بندی مقالات مجله."""
    slug = unquote(slug)
    category = get_object_or_404(MagazineCategory, slug=slug, is_active=True)

    qs = _published_articles_qs().filter(category=category).order_by('-published_at', '-created_at')
    page_obj, paginator, elided_page_range = _paginate_queryset(request, qs, per_page=9)
    categories, popular_tags = _get_sidebar_taxonomy()

    canonical_url, prev_url, next_url = _build_pagination_urls(
        category.get_absolute_url(), page_obj
    )
    robots_meta = 'noindex, follow' if paginator.count == 0 else 'index, follow'

    schemas = [
        {
            '@context': 'https://schema.org',
            '@type': 'CollectionPage',
            'name': category.effective_seo_title,
            'description': category.effective_meta_description,
            'url': _abs_url(category.get_absolute_url()),
        },
        _build_breadcrumb_schema([
            ('خانه', reverse('core:home')),
            ('مجله عطر', reverse('magazine:home')),
            (category.title, category.get_absolute_url()),
        ]),
    ]

    return render(request, 'magazine/article_archive.html', {
        'archive_title': category.title,
        'archive_description': category.description or category.effective_meta_description,
        'archive_type': 'category',
        'category': category,
        'articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'categories': categories,
        'popular_tags': popular_tags,
        'seo_title': category.effective_seo_title,
        'meta_description': category.effective_meta_description,
        'canonical_url': canonical_url,
        'prev_url': prev_url,
        'next_url': next_url,
        'robots_meta': robots_meta,
        'schema_json': _safe_json_ld(schemas),
    })


def tag_detail_view(request, slug):
    """صفحه اختصاصی برچسب مقالات مجله."""
    slug = unquote(slug)
    tag = get_object_or_404(Tag, slug=slug)

    qs = _published_articles_qs().filter(tags=tag).order_by('-published_at', '-created_at')
    page_obj, paginator, elided_page_range = _paginate_queryset(request, qs, per_page=9)
    categories, popular_tags = _get_sidebar_taxonomy()

    canonical_url, prev_url, next_url = _build_pagination_urls(
        tag.get_absolute_url(), page_obj
    )
    robots_meta = 'noindex, follow' if paginator.count == 0 else 'index, follow'

    schemas = [
        {
            '@context': 'https://schema.org',
            '@type': 'CollectionPage',
            'name': tag.effective_seo_title,
            'description': tag.effective_meta_description,
            'url': _abs_url(tag.get_absolute_url()),
        },
        _build_breadcrumb_schema([
            ('خانه', reverse('core:home')),
            ('مجله عطر', reverse('magazine:home')),
            (f'برچسب: {tag.name}', tag.get_absolute_url()),
        ]),
    ]

    return render(request, 'magazine/article_archive.html', {
        'archive_title': f'مقالات برچسب «{tag.name}»',
        'archive_description': tag.description or tag.effective_meta_description,
        'archive_type': 'tag',
        'tag': tag,
        'articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'categories': categories,
        'popular_tags': popular_tags,
        'seo_title': tag.effective_seo_title,
        'meta_description': tag.effective_meta_description,
        'canonical_url': canonical_url,
        'prev_url': prev_url,
        'next_url': next_url,
        'robots_meta': robots_meta,
        'schema_json': _safe_json_ld(schemas),
    })


def author_detail_view(request, slug):
    """صفحه اختصاصی پروفایل و مقالات نویسنده."""
    slug = unquote(slug)
    author = get_object_or_404(Author, slug=slug, is_active=True)

    qs = _published_articles_qs().filter(author=author).order_by('-published_at', '-created_at')
    page_obj, paginator, elided_page_range = _paginate_queryset(request, qs, per_page=9)
    categories, popular_tags = _get_sidebar_taxonomy()

    canonical_url, prev_url, next_url = _build_pagination_urls(
        author.get_absolute_url(), page_obj
    )
    robots_meta = 'noindex, follow' if paginator.count == 0 else 'index, follow'

    person_schema = {
        '@context': 'https://schema.org',
        '@type': 'Person',
        'name': author.name,
        'url': _abs_url(author.get_absolute_url()),
    }
    if author.role_title:
        person_schema['jobTitle'] = author.role_title
    if author.bio:
        person_schema['description'] = author.bio
    if author.avatar:
        person_schema['image'] = _abs_url(author.avatar.url)

    schemas = [
        person_schema,
        _build_breadcrumb_schema([
            ('خانه', reverse('core:home')),
            ('مجله عطر', reverse('magazine:home')),
            (author.name, author.get_absolute_url()),
        ]),
    ]

    return render(request, 'magazine/author_detail.html', {
        'author': author,
        'articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'categories': categories,
        'popular_tags': popular_tags,
        'canonical_url': canonical_url,
        'prev_url': prev_url,
        'next_url': next_url,
        'robots_meta': robots_meta,
        'schema_json': _safe_json_ld(schemas),
    })


def article_search_view(request):
    """جستجوی مقالات مجله با پشتیبانی از نرمال‌سازی حروف فارسی."""
    query = request.GET.get('q', '').strip()
    qs = _published_articles_qs().none()

    if query:
        search_fields = [
            'title',
            'excerpt',
            'content',
            'category__title',
            'tags__name',
            'author__name',
        ]
        qs = (
            _published_articles_qs()
            .filter(build_fuzzy_q(query, search_fields))
            .distinct()
            .order_by('-published_at', '-created_at')
        )

    page_obj, paginator, elided_page_range = _paginate_queryset(request, qs, per_page=9)
    categories, popular_tags = _get_sidebar_taxonomy()

    return render(request, 'magazine/article_archive.html', {
        'archive_title': f'نتایج جستجو برای «{query}»' if query else 'جستجو در مقالات مجله',
        'archive_description': 'جستجو در میان مقالات تخصصی عطر، رایحه‌شناسی و راهنماهای خرید مجله عطر رایحا.',
        'archive_type': 'search',
        'search_query': query,
        'articles': page_obj,
        'page_obj': page_obj,
        'paginator': paginator,
        'elided_page_range': elided_page_range,
        'total_count': paginator.count,
        'categories': categories,
        'popular_tags': popular_tags,
        'canonical_url': _abs_url(reverse('magazine:search')),
        'robots_meta': 'noindex, follow',
        'schema_json': _safe_json_ld([
            _build_breadcrumb_schema([
                ('خانه', reverse('core:home')),
                ('مجله عطر', reverse('magazine:home')),
                ('جستجو', reverse('magazine:search')),
            ])
        ]),
    })


def _get_related_articles(article, limit=4):
    tag_ids = list(article.tags.values_list('id', flat=True))
    filter_q = Q()
    if article.category_id:
        filter_q |= Q(category_id=article.category_id)
    if tag_ids:
        filter_q |= Q(tags__id__in=tag_ids)

    qs = Article.objects.published().exclude(pk=article.pk).select_related('category', 'author')
    if filter_q:
        qs = qs.filter(filter_q)

    qs = qs.annotate(
        same_category=Case(
            When(category_id=article.category_id, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ) if article.category_id else Value(0, output_field=IntegerField()),
        shared_tags=Count(
            'tags',
            filter=Q(tags__id__in=tag_ids),
            distinct=True,
        ) if tag_ids else Value(0, output_field=IntegerField()),
    ).order_by('-shared_tags', '-same_category', '-published_at', '-created_at').distinct()

    related = list(qs[:limit])
    if len(related) < limit:
        existing_ids = [article.pk] + [a.pk for a in related]
        fallback = list(
            Article.objects.published()
            .exclude(pk__in=existing_ids)
            .select_related('category', 'author')
            .order_by('-published_at', '-created_at')[: limit - len(related)]
        )
        related.extend(fallback)
    return related


def _build_article_detail_context(request, article, *, is_preview=False):
    rendered = render_article_content(article.content)

    # Combine embedded and selected related perfumes without duplicates.
    article_perfumes = list(rendered['embedded_perfumes'])
    seen_perfume_ids = {p.pk for p in article_perfumes}
    for rel_p in article.related_perfumes.filter(is_active=True).prefetch_related('variants', 'images'):
        if rel_p.pk not in seen_perfume_ids:
            seen_perfume_ids.add(rel_p.pk)
            article_perfumes.append(rel_p)

    related_articles = _get_related_articles(article, limit=4)

    approved_replies_qs = (
        ArticleComment.objects.filter(is_approved=True)
        .select_related('user')
        .order_by('created_at')
    )
    comments_qs = (
        ArticleComment.objects.filter(article=article, parent__isnull=True, is_approved=True)
        .select_related('user')
        .prefetch_related(Prefetch('replies', queryset=approved_replies_qs))
        .order_by('-created_at')
    )
    comments_count = ArticleComment.objects.filter(article=article, is_approved=True).count()
    likes_count = article.likes.count()

    is_liked = False
    is_bookmarked = False
    if request.user.is_authenticated:
        is_liked = ArticleLike.objects.filter(article=article, user=request.user).exists()
        is_bookmarked = ArticleBookmark.objects.filter(article=article, user=request.user).exists()
    elif request.session.session_key:
        is_liked = ArticleLike.objects.filter(
            article=article, user__isnull=True, session_key=request.session.session_key
        ).exists()

    article_url = _abs_url(article.get_absolute_url())
    breadcrumb_items = [
        ('خانه', reverse('core:home')),
        ('مجله عطر', reverse('magazine:home')),
    ]
    if article.category:
        breadcrumb_items.append((article.category.title, article.category.get_absolute_url()))
    breadcrumb_items.append((article.title, article.get_absolute_url()))

    published_dt = article.published_at or article.created_at
    blog_posting = {
        '@context': 'https://schema.org',
        '@type': 'BlogPosting',
        'mainEntityOfPage': {
            '@type': 'WebPage',
            '@id': article.get_canonical_url(),
        },
        'headline': article.title,
        'description': article.effective_meta_description,
        'datePublished': published_dt.isoformat(),
        'dateModified': article.updated_at.isoformat(),
        'publisher': _build_organization_schema(),
        'inLanguage': 'fa-IR',
    }
    if article.featured_image:
        img_obj = {
            '@type': 'ImageObject',
            'url': _abs_url(article.featured_image.url),
        }
        if article.featured_image_width and article.featured_image_height:
            img_obj['width'] = article.featured_image_width
            img_obj['height'] = article.featured_image_height
        blog_posting['image'] = [img_obj]
    if article.author:
        blog_posting['author'] = {
            '@type': 'Person',
            'name': article.author.name,
            'url': _abs_url(article.author.get_absolute_url()),
        }
    if article.category:
        blog_posting['articleSection'] = article.category.title
    tag_names = [t.name for t in article.tags.all()]
    if tag_names:
        blog_posting['keywords'] = ', '.join(tag_names)

    schemas = [blog_posting, _build_breadcrumb_schema(breadcrumb_items)]
    comment_form = ArticleCommentForm(user=request.user)

    return {
        'article': article,
        'is_preview': is_preview,
        'rendered_content': rendered['html'],
        'toc_items': rendered['toc_items'],
        'article_perfumes': article_perfumes,
        'related_articles': related_articles,
        'sources': list(article.sources.all()),
        'comments': list(comments_qs),
        'comments_count': comments_count,
        'comment_form': comment_form,
        'likes_count': likes_count,
        'is_liked': is_liked,
        'is_bookmarked': is_bookmarked,
        'article_full_url': article_url,
        'canonical_url': article.get_canonical_url(),
        'robots_meta': 'noindex, nofollow' if is_preview else article.robots_content,
        'schema_json': _safe_json_ld(schemas),
    }


def article_detail_view(request, slug):
    """صفحه اختصاصی مقاله مجله."""
    slug = unquote(slug)
    article = get_object_or_404(
        Article.objects.published()
        .select_related('category', 'author')
        .prefetch_related('tags', 'sources', 'related_perfumes__variants', 'related_perfumes__images'),
        slug=slug,
    )

    # Count views once per session to avoid repeated refreshes inflating the count.
    viewed = list(request.session.get('viewed_magazine_articles', []))
    if article.pk not in viewed:
        Article.objects.filter(pk=article.pk).update(views_count=F('views_count') + 1)
        article.views_count += 1
        viewed.append(article.pk)
        request.session['viewed_magazine_articles'] = viewed[-50:]

    context = _build_article_detail_context(request, article, is_preview=False)
    return render(request, 'magazine/article_detail.html', context)


@staff_member_required
def article_preview_view(request, pk):
    """پیش‌نمایش مقاله (حتی در وضعیت پیش‌نویس یا زمان‌بندی‌شده) فقط برای مدیران."""
    article = get_object_or_404(
        Article.objects.select_related('category', 'author').prefetch_related(
            'tags', 'sources', 'related_perfumes__variants', 'related_perfumes__images'
        ),
        pk=pk,
    )
    context = _build_article_detail_context(request, article, is_preview=True)
    response = render(request, 'magazine/article_detail.html', context)
    response['X-Robots-Tag'] = 'noindex, nofollow'
    return response


@require_POST
@ratelimit(key='ip', rate='6/m', method='POST', block=True)
def add_comment_view(request, slug):
    """ثبت دیدگاه جدید کاربر برای مقاله (نیازمند تأیید مدیر)."""
    slug = unquote(slug)
    article = get_object_or_404(Article.objects.published(), slug=slug)

    if not article.allow_comments:
        messages.error(request, 'امکان ثبت دیدگاه برای این مقاله غیرفعال است.')
        return redirect(article.get_absolute_url())

    form = ArticleCommentForm(request.POST, user=request.user)
    if not form.is_valid():
        for err_list in form.errors.values():
            for err in err_list:
                messages.error(request, err)
        return redirect(f'{article.get_absolute_url()}#comments')

    parent = None
    parent_id = request.POST.get('parent_id')
    if parent_id and str(parent_id).isdigit():
        parent = ArticleComment.objects.filter(
            pk=int(parent_id),
            article=article,
            is_approved=True,
            parent__isnull=True,
        ).first()

    comment = form.save(commit=False)
    comment.article = article
    comment.parent = parent
    comment.is_approved = False
    if request.user.is_authenticated:
        comment.user = request.user
        comment.author_name = ''
    comment.save()

    notify_admin_new_magazine_comment(comment.id)
    messages.success(request, 'دیدگاه شما ثبت شد و پس از تأیید مدیر در صفحه نمایش داده می‌شود.')
    return redirect(f'{article.get_absolute_url()}#comments')


@require_POST
def toggle_article_like_view(request, slug):
    """لایک یا آنلایک مقاله (AJAX)."""
    slug = unquote(slug)
    article = get_object_or_404(Article.objects.published(), slug=slug)

    if request.user.is_authenticated:
        obj, created = ArticleLike.objects.get_or_create(article=article, user=request.user)
        if not created:
            obj.delete()
            status = 'unliked'
        else:
            status = 'liked'
    else:
        if not request.session.session_key:
            request.session.create()
        skey = request.session.session_key
        obj, created = ArticleLike.objects.get_or_create(
            article=article,
            user=None,
            session_key=skey,
        )
        if not created:
            obj.delete()
            status = 'unliked'
        else:
            status = 'liked'

    return JsonResponse({
        'status': status,
        'likes_count': article.likes.count(),
    })


@require_POST
def toggle_article_bookmark_view(request, slug):
    """ذخیره یا حذف مقاله از لیست مطالعه کاربر (AJAX)."""
    if not request.user.is_authenticated:
        return JsonResponse(
            {'error': 'برای ذخیره مقالات ابتدا وارد حساب کاربری خود شوید.'},
            status=401,
        )

    slug = unquote(slug)
    article = get_object_or_404(Article.objects.published(), slug=slug)
    bookmark, created = ArticleBookmark.objects.get_or_create(
        user=request.user,
        article=article,
    )
    if not created:
        bookmark.delete()
        return JsonResponse({'status': 'removed', 'message': 'مقاله از لیست مطالعه حذف شد.'})

    return JsonResponse({'status': 'saved', 'message': 'مقاله در لیست مطالعه شما ذخیره شد.'})


@login_required
def bookmarked_articles_view(request):
    """نمایش مقالات ذخیره‌شده توسط کاربر در بخش پروفایل."""
    bookmarks = (
        ArticleBookmark.objects.filter(user=request.user)
        .select_related('article', 'article__category', 'article__author')
        .order_by('-created_at')
    )
    return render(request, 'magazine/bookmarks.html', {
        'bookmarks': bookmarks,
    })

# ==============================================================================

# ==============================================================================

# Management endpoints for staff users only.
def _serialize_perfume_for_editor(perfume):
    primary_img = perfume.primary_image
    variant = perfume.display_variant or perfume.variant_50
    return {
        'id': perfume.pk,
        'name': perfume.name,
        'name_en': perfume.name_en,
        'brand': perfume.brand,
        'url': perfume.get_absolute_url(),
        'image_url': primary_img.image.url if primary_img else '',
        'price': variant.price if variant else 0,
        'final_price': variant.final_price if variant else 0,
        'discount_percent': variant.discount_percent if variant else 0,
        'is_available': perfume.is_available,
        'is_active': perfume.is_active,
        'short_description': perfume.short_description,
    }


@require_GET
def admin_perfume_search_api(request):
    """جستجوی محصولات واقعی دیتابیس برای درج کارت عطر در ویرایشگر مقاله."""
    if not (request.user.is_authenticated and request.user.is_staff):
        return JsonResponse({'error': 'دسترسی غیرمجاز است.'}, status=403)

    ids_param = request.GET.get('ids', '').strip()
    if ids_param:
        id_list = [int(x) for x in ids_param.split(',') if x.strip().isdigit()]
        perfumes = (
            Perfume.objects.filter(pk__in=id_list)
            .prefetch_related('variants', 'images')
        )
        return JsonResponse({
            'results': [_serialize_perfume_for_editor(p) for p in perfumes]
        })

    query = request.GET.get('q', '').strip()
    qs = Perfume.objects.all().prefetch_related('variants', 'images')
    if query:
        qs = qs.filter(
            build_fuzzy_q(query, ['name', 'name_en', 'brand', 'slug'])
        ).distinct()
    else:
        qs = qs.order_by('-is_active', '-is_featured', '-updated_at')

    perfumes = qs[:15]
    return JsonResponse({
        'results': [_serialize_perfume_for_editor(p) for p in perfumes]
    })


@require_POST
def admin_upload_image_api(request):
    """آپلود امن و بهینه‌سازی تصویر (WebP) برای ویرایشگر مقالات."""
    if not (request.user.is_authenticated and request.user.is_staff):
        return JsonResponse({'error': {'message': 'دسترسی غیرمجاز است.'}}, status=403)

    uploaded = request.FILES.get('upload')
    if not uploaded:
        return JsonResponse({'error': {'message': 'فایلی ارسال نشده است.'}}, status=400)

    try:
        optimized_file, width, height = optimize_image_to_webp(
            uploaded,
            max_width=MAX_CONTENT_IMAGE_WIDTH,
        )
    except ImageValidationError as exc:
        return JsonResponse({'error': {'message': str(exc)}}, status=400)

    now = datetime.now()
    rel_dir = os.path.join('magazine', 'content', now.strftime('%Y'), now.strftime('%m'))
    rel_path = os.path.join(rel_dir, optimized_file.name).replace('\\', '/')
    saved_path = default_storage.save(rel_path, optimized_file)
    file_url = default_storage.url(saved_path)

    return JsonResponse({
        'url': file_url,
        'width': width,
        'height': height,
    })
