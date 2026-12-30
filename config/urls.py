from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import path, include

# Admin panel settings.
admin.site.site_header = 'پنل مدیریت عطر رایحا'
admin.site.site_title = 'عطر رایحا'
admin.site.index_title = 'مدیریت فروشگاه'

from django.views.generic import RedirectView
from django.contrib.sitemaps.views import sitemap
from apps.core.sitemaps import StaticViewSitemap
from apps.products.sitemaps import PerfumeSitemap
from apps.magazine.sitemaps import (
    ArticleSitemap,
    MagazineCategorySitemap,
    MagazineHomeSitemap,
    MagazineTagSitemap,
)
from apps.core.views import robots_txt_view
from apps.orders.views import direct_pay_view
from apps.orders.torob_tracking import torob_order_tracking_view
from apps.products.torob_api import torob_api_v3_products_view
from apps.products.snapppay_api import snapppay_product_feed_view

sitemaps = {
    'static': StaticViewSitemap,
    'perfumes': PerfumeSitemap,
    'magazine_home': MagazineHomeSitemap,
    'magazine_articles': ArticleSitemap,
    'magazine_categories': MagazineCategorySitemap,
    'magazine_tags': MagazineTagSitemap,
}

urlpatterns = [
    path('admin/', admin.site.urls),
    path('', include('apps.core.urls')),
    path('accounts/', include('apps.accounts.urls')),
    path('products/', include('apps.products.urls')),
    path('magazine/', include('apps.magazine.urls')),
    path('cart/', include('apps.cart.urls')),
    path('orders/', include('apps.orders.urls')),
    path('pay/', include('apps.orders.pay_urls')),
    path('pay', direct_pay_view),
    path('torob_api/v3/products', torob_api_v3_products_view, name='torob_api_v3_products'),
    path('torob_api/v3/products/', torob_api_v3_products_view),
    path('torob/v1/orders', torob_order_tracking_view, name='torob_v1_orders'),
    path('torob/v1/orders/', torob_order_tracking_view),
    path('snapppay/v1/product/feed', snapppay_product_feed_view, name='snapppay_product_feed'),
    path('snapppay/v1/product/feed/', snapppay_product_feed_view),
    path('ckeditor5/', include('django_ckeditor_5.urls')),

    # SEO sitemap and robots.txt routes.
    path('sitemap.xml', sitemap, {'sitemaps': sitemaps}, name='django.contrib.sitemaps.views.sitemap'),
    path('robots.txt', robots_txt_view, name='robots_txt'),

    # Favicon routes at the site root.
    path('favicon-96x96.png', RedirectView.as_view(url=settings.STATIC_URL + 'images/favicon-96x96.png', permanent=True)),
    path('favicon.svg', RedirectView.as_view(url=settings.STATIC_URL + 'images/favicon.svg', permanent=True)),
    path('favicon.ico', RedirectView.as_view(url=settings.STATIC_URL + 'images/favicon.ico', permanent=True)),
    path('apple-touch-icon.png', RedirectView.as_view(url=settings.STATIC_URL + 'images/apple-touch-icon.png', permanent=True)),
    path('site.webmanifest', RedirectView.as_view(url=settings.STATIC_URL + 'images/site.webmanifest', permanent=True)),
]

# Serve static and media files in development.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
