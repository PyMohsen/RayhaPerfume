"""نقشه سایت (Sitemap) پویا برای صفحات، مقالات، دسته‌بندی‌ها و برچسب‌های مجله عطر."""

from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone

from apps.core.sitemaps import CanonicalSitemap

from .models import Article, MagazineCategory, Tag


def _indexable_articles_q(prefix='articles__'):
    now = timezone.now()
    return (
        Q(**{f'{prefix}allow_index': True})
        & (
            Q(**{f'{prefix}status': Article.Status.PUBLISHED, f'{prefix}published_at__isnull': True})
            | Q(**{f'{prefix}status': Article.Status.PUBLISHED, f'{prefix}published_at__lte': now})
            | Q(**{f'{prefix}status': Article.Status.SCHEDULED, f'{prefix}published_at__lte': now})
        )
    )


class MagazineHomeSitemap(CanonicalSitemap):
    """صفحه اصلی مجله عطر."""
    changefreq = 'daily'
    priority = 0.8

    def items(self):
        return ['magazine:home']

    def location(self, item):
        return reverse(item)


class ArticleSitemap(CanonicalSitemap):
    """نقشه سایت مقالات منتشرشده و مجاز به ایندکس."""
    changefreq = 'weekly'
    priority = 0.8

    def items(self):
        return Article.objects.indexable().order_by('-published_at', '-created_at')

    def lastmod(self, obj):
        return obj.updated_at


class MagazineCategorySitemap(CanonicalSitemap):
    """نقشه سایت دسته‌بندی‌های فعال دارای مقاله منتشرشده."""
    changefreq = 'weekly'
    priority = 0.7

    def items(self):
        return (
            MagazineCategory.objects.filter(is_active=True)
            .annotate(
                pub_count=Count('articles', filter=_indexable_articles_q(), distinct=True)
            )
            .filter(pub_count__gt=0)
            .order_by('order', 'id')
        )

    def lastmod(self, obj):
        return obj.updated_at


class MagazineTagSitemap(CanonicalSitemap):
    """نقشه سایت برچسب‌های دارای مقاله منتشرشده."""
    changefreq = 'weekly'
    priority = 0.5

    def items(self):
        return (
            Tag.objects.annotate(
                pub_count=Count('articles', filter=_indexable_articles_q(), distinct=True)
            )
            .filter(pub_count__gt=0)
            .order_by('name')
        )
