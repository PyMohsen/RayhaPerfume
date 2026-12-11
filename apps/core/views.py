import json

from django.contrib import messages
from django.db.models import Count, Prefetch, Q
from django.http import HttpResponse
from django.conf import settings
from django.shortcuts import render, redirect
from django.utils.safestring import mark_safe
from django.views.decorators.clickjacking import xframe_options_exempt

from apps.magazine.models import Article
from apps.products.models import Perfume, Gender, Nature, Taste, Season
from apps.orders.eitaayar import notify_admin_contact_message
from .forms import ContactForm
from .models import SiteSettings, Slider, FAQCategory, FAQ
from .templatetags.faq_tags import extract_faq_plain_text


@xframe_options_exempt
def home_view(request):
    """صفحه اصلی"""
    sliders = Slider.objects.filter(is_active=True)

    # فقط عطرهای فعال با موجودی بیشتر از صفر در صفحه اصلی نمایش داده می‌شوند
    available_perfumes = Perfume.objects.filter(
        is_active=True,
        variants__stock__gt=0,
    )

    featured_perfumes = (
        available_perfumes.filter(is_featured=True)
        .prefetch_related('variants', 'images')
        .distinct()[:8]
    )

    latest_perfumes = (
        available_perfumes
        .prefetch_related('variants', 'images')
        .order_by('-created_at')
        .distinct()[:8]
    )

    popular_perfumes = (
        available_perfumes
        .prefetch_related('variants', 'images')
        .order_by('-views_count')
        .distinct()[:8]
    )

    # دسته‌بندی‌ها
    genders = Gender.objects.all()
    natures = Nature.objects.all()
    tastes = Taste.objects.all()
    seasons = Season.objects.all()

    # عطرهای تخفیف‌دار موجود (تخفیف بیشتر از صفر و موجودی انبار بیشتر از صفر)
    discounted_perfumes = (
        Perfume.objects.filter(
            is_active=True,
            variants__discount_percent__gt=0,
            variants__stock__gt=0,
        )
        .prefetch_related('variants', 'images')
        .distinct()[:8]
    )

    # عطرهای مردانه موجود
    men_perfumes = (
        available_perfumes.filter(
            Q(gender__slug='مردانه')
        )
        .prefetch_related('variants', 'images')
        .order_by('-created_at')
        .distinct()[:8]
    )

    # عطرهای زنانه موجود
    women_perfumes = (
        available_perfumes.filter(
            Q(gender__slug='زنانه')
        )
        .prefetch_related('variants', 'images')
        .order_by('-created_at')
        .distinct()[:8]
    )

    # آخرین مقالات مجله عطر
    latest_magazine_articles = list(
        Article.objects.published()
        .select_related('category', 'author')
        .order_by('-published_at', '-created_at')[:3]
    )

    context = {
        'sliders': sliders,
        'featured_perfumes': featured_perfumes,
        'latest_perfumes': latest_perfumes,
        'popular_perfumes': popular_perfumes,
        'discounted_perfumes': discounted_perfumes,
        'genders': genders,
        'natures': natures,
        'tastes': tastes,
        'seasons': seasons,
        'men_perfumes': men_perfumes,
        'women_perfumes': women_perfumes,
        'latest_magazine_articles': latest_magazine_articles,
    }
    return render(request, 'core/home.html', context)


def about_view(request):
    """درباره ما"""
    settings_obj = SiteSettings.get_settings()
    return render(request, 'core/about.html', {'site_settings': settings_obj})


def contact_view(request):
    """تماس با ما"""
    if request.method == 'POST':
        form = ContactForm(request.POST)
        if form.is_valid():
            contact_msg = form.save()
            notify_admin_contact_message(contact_msg.id)
            messages.success(request, 'پیام شما با موفقیت ارسال شد. با تشکر!')
            return redirect('core:contact')
    else:
        form = ContactForm()

    settings_obj = SiteSettings.get_settings()
    return render(request, 'core/contact.html', {
        'form': form,
        'site_settings': settings_obj,
    })


def faq_view(request):
    """سوالات متداول"""
    active_faqs_qs = (
        FAQ.objects.filter(is_active=True)
        .select_related('category')
        .order_by('order', 'id')
    )
    categories = list(
        FAQCategory.objects.filter(is_active=True)
        .annotate(
            active_faq_count=Count('faqs', filter=Q(faqs__is_active=True), distinct=True)
        )
        .filter(active_faq_count__gt=0)
        .prefetch_related(
            Prefetch('faqs', queryset=active_faqs_qs, to_attr='active_faqs')
        )
        .order_by('order', 'id')
    )
    faqs = [faq for category in categories for faq in category.active_faqs]
    total_faq_count = len(faqs)

    faq_schema_json = ''
    if faqs:
        schema_payload = {
            '@context': 'https://schema.org',
            '@type': 'FAQPage',
            'mainEntity': [
                {
                    '@type': 'Question',
                    'name': faq.question,
                    'acceptedAnswer': {
                        '@type': 'Answer',
                        'text': extract_faq_plain_text(faq.answer),
                    },
                }
                for faq in faqs
            ],
        }
        serialized = json.dumps(schema_payload, ensure_ascii=False)
        faq_schema_json = mark_safe(
            serialized.replace('<', '\\u003c')
            .replace('>', '\\u003e')
            .replace('&', '\\u0026')
        )

    return render(request, 'core/faq.html', {
        'categories': categories,
        'faqs': faqs,
        'total_faq_count': total_faq_count,
        'faq_schema_json': faq_schema_json,
    })


def return_policy_view(request):
    """شرایط مرجوعی کالا"""
    settings_obj = SiteSettings.get_settings()
    return render(request, 'core/return_policy.html', {'site_settings': settings_obj})


def robots_txt_view(request):
    """فایل راهنمای موتورهای جستجو (robots.txt)"""
    lines = [
        "User-agent: *",
        "Disallow: /admin/",
        "Disallow: /cart/",
        "Disallow: /orders/",
        "Disallow: /accounts/",
        "Disallow: /products/search/",
        "Disallow: /products/api/",
        "Disallow: /products/wishlist/",
        "Disallow: /magazine/search/",
        "Disallow: /magazine/api/",
        "Disallow: /magazine/preview/",
        "Disallow: /magazine/bookmarks/",
        "Disallow: /*?sort=*",
        "Disallow: /*?*next=*",
        "Allow: /",
        "",
        f"Sitemap: https://{settings.SITE_DOMAIN}/sitemap.xml",
    ]
    return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")
