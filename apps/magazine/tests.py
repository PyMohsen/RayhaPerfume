"""تست‌های جامع سیستم مجله تخصصی عطر رایحا (CMS، سئو، امنیت، ویرایشگر و کارت عطر زنده)."""

import json
import shutil
import tempfile
from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.products.models import Gender, Perfume, PerfumeImage, PerfumeVariant

from .models import (
    Article,
    ArticleBookmark,
    ArticleComment,
    ArticleSource,
    Author,
    MagazineCategory,
    Tag,
)
from .services import render_article_content, sanitize_magazine_html

def _make_test_image_bytes(fmt='PNG', size=(120, 90), color=(120, 60, 140)):
    buf = BytesIO()
    img = Image.new('RGB', size, color=color)
    img.save(buf, format=fmt)
    buf.seek(0)
    return buf.getvalue()


class MagazineModelAndSeedingTests(TestCase):
    """تست مدل‌ها، دسته‌بندی‌های اولیه و منطق اسلاگ و زمان‌بندی انتشار."""

    def test_initial_eight_categories_seeded_by_migration(self):
        titles = list(MagazineCategory.objects.values_list('title', flat=True))
        expected = [
            'دنیای عطر و ادکلن',
            'راهنمای خرید عطر',
            'معرفی عطرهای مردانه',
            'معرفی عطرهای زنانه',
            'نت‌های عطر و رایحه‌شناسی',
            'آموزش و نگهداری عطر',
            'عطرهای مناسب فصل',
            'مقایسه و بررسی عطرها',
        ]
        for title in expected:
            self.assertIn(title, titles)

    def test_persian_and_english_slug_generation_and_reserved_block(self):
        cat = MagazineCategory.objects.first()
        a1 = Article.objects.create(
            title='راهنمای انتخاب عطر زمستانی',
            category=cat,
            content='<p>محتوای تخصصی</p>',
            status=Article.Status.PUBLISHED,
        )
        a2 = Article.objects.create(
            title='راهنمای انتخاب عطر زمستانی',
            category=cat,
            content='<p>محتوای دوم</p>',
            status=Article.Status.PUBLISHED,
        )
        self.assertEqual(a1.slug, 'راهنمای-انتخاب-عطر-زمستانی')
        self.assertEqual(a2.slug, 'راهنمای-انتخاب-عطر-زمستانی-1')

        a3 = Article.objects.create(
            title='مقاله انگلیسی',
            slug='best-winter-perfumes-2026',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.DRAFT,
        )
        self.assertEqual(a3.slug, 'best-winter-perfumes-2026')

        reserved_article = Article(
            title='تست رزرو',
            slug='search',
            category=cat,
            content='<p>متن</p>',
        )
        with self.assertRaises(ValidationError):
            reserved_article.full_clean()

    def test_scheduled_draft_archived_visibility(self):
        cat = MagazineCategory.objects.first()
        now = timezone.now()

        draft_art = Article.objects.create(
            title='مقاله پیش‌نویس',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.DRAFT,
        )
        future_art = Article.objects.create(
            title='مقاله زمان‌بندی آینده',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.SCHEDULED,
            published_at=now + timedelta(days=2),
        )
        due_scheduled_art = Article.objects.create(
            title='مقاله زمان‌بندی سررسیده',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.SCHEDULED,
            published_at=now - timedelta(minutes=5),
        )
        archived_art = Article.objects.create(
            title='مقاله آرشیوشده',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.ARCHIVED,
        )
        published_art = Article.objects.create(
            title='مقاله منتشرشده',
            category=cat,
            content='<p>متن</p>',
            status=Article.Status.PUBLISHED,
        )

        pub_qs = list(Article.objects.published())
        self.assertIn(published_art, pub_qs)
        self.assertIn(due_scheduled_art, pub_qs)
        self.assertNotIn(draft_art, pub_qs)
        self.assertNotIn(future_art, pub_qs)
        self.assertNotIn(archived_art, pub_qs)


class MagazineSecuritySanitizerAndTOCTests(TestCase):
    """تست پاک‌سازی HTML، جلوگیری از XSS، ساخت TOC، جدول ریسپانسیو و بلوک‌های سفارشی."""

    def test_xss_vectors_stripped_while_preserving_editorial_blocks(self):
        raw = (
            '<h1>تیتر اول نباید H1 بماند</h1>'
            '<p onclick="alert(1)">متن اصلی با <a href="javascript:alert(2)">لینک خطرناک</a> و '
            '<a href="https://example.com/guide">لینک خارجی مجاز</a></p>'
            '<script>alert("xss")</script>'
            '<img src="/media/test.webp" alt="عطر" onerror="alert(3)">'
            '<iframe src="https://evil.example/payload"></iframe>'
            '<aside class="editorial-callout editorial-callout--tip" data-callout="tip"><p>نکته مهم</p></aside>'
            '<figure class="editorial-video" data-video-url="https://www.aparat.com/v/abc123" data-caption="تست ویدئو"></figure>'
            '<div class="editorial-cta-block" data-cta-style="gold"><a href="/products/" class="editorial-cta-btn editorial-cta-btn--gold">خرید عطر</a></div>'
            '<table><thead><tr><th>نام</th><th>طبع</th></tr></thead><tbody><tr><td>اونتوس</td><td>خنک</td></tr></tbody></table>'
        )
        sanitized = sanitize_magazine_html(raw)
        self.assertNotIn('<script', sanitized)
        self.assertNotIn('onclick=', sanitized)
        self.assertNotIn('onerror=', sanitized)
        self.assertNotIn('javascript:', sanitized)
        self.assertNotIn('evil.example', sanitized)
        self.assertNotIn('<h1>', sanitized)
        self.assertIn('<h2>تیتر اول نباید H1 بماند</h2>', sanitized)
        self.assertIn('rel="noopener noreferrer"', sanitized)
        self.assertIn('editorial-callout--tip', sanitized)
        self.assertIn('data-video-url="https://www.aparat.com/v/abc123"', sanitized)

        rendered = render_article_content(sanitized)
        html_out = str(rendered['html'])
        self.assertIn('id="sec-1"', html_out)
        self.assertEqual(len(rendered['toc_items']), 1)
        self.assertEqual(rendered['toc_items'][0]['text'], 'تیتر اول نباید H1 بماند')
        self.assertEqual(rendered['toc_items'][0]['level'], 2)
        self.assertIn('<div class="article-table-responsive"><table>', html_out)
        self.assertIn('https://www.aparat.com/video/video/embed/videohash/abc123/vt/frame', html_out)

    def test_toc_builds_nested_h2_h3_h4_hierarchy(self):
        html = (
            '<h2>معرفی کلی</h2><p>متن</p>'
            '<h3>نت‌های آغازی</h3><p>ترنج</p>'
            '<h4>توصیه استفاده</h4><p>شب‌ها</p>'
            '<h2>جمع‌بندی</h2><p>پایان</p>'
        )
        rendered = render_article_content(html)
        self.assertEqual(
            rendered['toc_items'],
            [
                {'id': 'sec-1', 'level': 2, 'text': 'معرفی کلی'},
                {'id': 'sec-2', 'level': 3, 'text': 'نت‌های آغازی'},
                {'id': 'sec-3', 'level': 4, 'text': 'توصیه استفاده'},
                {'id': 'sec-4', 'level': 2, 'text': 'جمع‌بندی'},
            ],
        )


class MagazineDynamicPerfumeCardTests(TestCase):
    """تست کارت معرفی عطر زنده متصل به دیتابیس درون مقالات."""

    def setUp(self):
        self.client = Client()
        self.category = MagazineCategory.objects.first()
        self.gender = Gender.objects.create(name='مردانه', slug='مردانه')
        self.perfume1 = Perfume.objects.create(
            name='عطر تست اول',
            name_en='First Test Perfume',
            slug='first-test-perfume',
            brand='برند لوکس ۱',
            short_description='توضیح کوتاه عطر اول',
            gender=self.gender,
            is_active=True,
        )
        self.variant1 = PerfumeVariant.objects.create(
            perfume=self.perfume1,
            size=50,
            price=4500000,
            discount_percent=10,
            stock=6,
            sku='MAG-PERF-1',
        )
        PerfumeImage.objects.create(
            perfume=self.perfume1,
            image='perfumes/test1.jpg',
            is_primary=True,
        )

        self.perfume2 = Perfume.objects.create(
            name='عطر تست دوم',
            name_en='Second Test Perfume',
            slug='second-test-perfume',
            brand='برند لوکس ۲',
            gender=self.gender,
            is_active=True,
        )
        self.variant2 = PerfumeVariant.objects.create(
            perfume=self.perfume2,
            size=100,
            price=6000000,
            stock=4,
            sku='MAG-PERF-2',
        )

        self.article = Article.objects.create(
            title='بررسی دو عطر منتخب سال',
            slug='two-selected-perfumes',
            category=self.category,
            content=(
                '<h2>عطر اول</h2>'
                f'<div class="rayha-perfume-embed" data-perfume-id="{self.perfume1.pk}" data-custom-note="انتخاب سردبیر"></div>'
                '<h2>عطر دوم</h2>'
                f'<div class="rayha-perfume-embed" data-perfume-id="{self.perfume2.pk}"></div>'
            ),
            status=Article.Status.PUBLISHED,
        )

    def test_embedded_perfume_cards_reflect_live_price_stock_and_status(self):
        url = self.article.get_absolute_url()
        res1 = self.client.get(url)
        self.assertEqual(res1.status_code, 200)
        html1 = res1.content.decode('utf-8')
        self.assertIn('عطر تست اول', html1)
        self.assertIn('عطر تست دوم', html1)
        self.assertIn('انتخاب سردبیر', html1)

        # Price after a 10% discount: 4,500,000 to 4,050,000.
        self.assertIn('۴,۰۵۰,۰۰۰ تومان', html1)
        self.assertIn(self.perfume1.get_absolute_url(), html1)
        self.assertIn('عطرهای معرفی‌شده در این مقاله', html1)

        # Change the database price without editing the article.
        self.variant1.price = 5000000
        self.variant1.discount_percent = 0
        self.variant1.save()
        res2 = self.client.get(url)
        html2 = res2.content.decode('utf-8')
        self.assertIn('۵,۰۰۰,۰۰۰ تومان', html2)

        # Mark the second product out of stock in the database.
        self.variant2.stock = 0
        self.variant2.save()
        res3 = self.client.get(url)
        html3 = res3.content.decode('utf-8')
        self.assertIn('ناموجود', html3)

        # Deactivate the first product in the database.
        self.perfume1.is_active = False
        self.perfume1.save()
        res4 = self.client.get(url)
        html4 = res4.content.decode('utf-8')
        self.assertIn('غیرفعال در فروشگاه', html4)

    def test_batched_query_for_multiple_embedded_perfumes(self):

        # Compare rendering query counts for one and five embedded products.
        extra_perfumes = [self.perfume1, self.perfume2]
        for idx in range(3, 6):
            p = Perfume.objects.create(
                name=f'عطر تست {idx}',
                name_en=f'Perfume {idx}',
                slug=f'perfume-batch-{idx}',
                brand='برند تست',
                gender=self.gender,
                is_active=True,
            )
            PerfumeVariant.objects.create(
                perfume=p, size=50, price=1000000 * idx, stock=2, sku=f'BATCH-{idx}'
            )
            extra_perfumes.append(p)

        single_html = f'<div class="rayha-perfume-embed" data-perfume-id="{self.perfume1.pk}"></div>'
        five_html = ''.join(
            f'<div class="rayha-perfume-embed" data-perfume-id="{p.pk}"></div>'
            for p in extra_perfumes
        )

        with CaptureQueriesContext(connection) as ctx1:
            res1 = render_article_content(single_html)
        with CaptureQueriesContext(connection) as ctx5:
            res5 = render_article_content(five_html)

        self.assertEqual(len(res1['embedded_perfumes']), 1)
        self.assertEqual(len(res5['embedded_perfumes']), 5)
        self.assertEqual(len(ctx1), len(ctx5))


class MagazineAdminEditorAndUploadTests(TestCase):
    """تست امنیت پنل مدیریت، آپلود WebP، جستجوی عطر ویرایشگر و چرخه کامل CMS."""

    def setUp(self):
        self.temp_media = tempfile.mkdtemp()
        User = get_user_model()
        self.normal_user = User.objects.create_user(
            phone_number='09120000010',
            password='UserPass123!',
            full_name='کاربر عادی',
        )
        self.staff_user = User.objects.create_superuser(
            phone_number='09120000011',
            password='StaffPass123!',
            full_name='سردبیر مدیر',
        )
        self.gender = Gender.objects.create(name='زنانه', slug='زنانه')
        self.perfume = Perfume.objects.create(
            name='کوکو مادمازل',
            name_en='Coco Mademoiselle',
            slug='coco-mademoiselle',
            brand='شنل',
            gender=self.gender,
            is_active=True,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume, size=100, price=9000000, stock=3, sku='COCO-100'
        )
        self.category = MagazineCategory.objects.first()

    def tearDown(self):
        shutil.rmtree(self.temp_media, ignore_errors=True)

    def test_non_staff_blocked_from_admin_apis_and_preview(self):
        article = Article.objects.create(
            title='پیشنویس مخفی',
            category=self.category,
            content='<p>محرمانه</p>',
            status=Article.Status.DRAFT,
        )
        anon = Client()
        self.assertEqual(anon.get(reverse('magazine:admin_perfume_search')).status_code, 403)
        self.assertEqual(anon.post(reverse('magazine:admin_upload_image')).status_code, 403)
        self.assertEqual(anon.get(reverse('magazine:article_preview', args=[article.pk])).status_code, 302)
        self.assertEqual(anon.get(article.get_absolute_url()).status_code, 404)

        user_client = Client()
        user_client.force_login(self.normal_user)
        self.assertEqual(user_client.get(reverse('magazine:admin_perfume_search')).status_code, 403)
        self.assertEqual(user_client.post(reverse('magazine:admin_upload_image')).status_code, 403)
        self.assertEqual(user_client.get(reverse('magazine:article_preview', args=[article.pk])).status_code, 302)

    def test_staff_perfume_search_and_webp_upload_and_executable_rejection(self):
        staff_client = Client()
        staff_client.force_login(self.staff_user)

        # Search for a product for the perfume card.
        res_search = staff_client.get(reverse('magazine:admin_perfume_search'), {'q': 'کوکو'})
        self.assertEqual(res_search.status_code, 200)
        data = res_search.json()
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['id'], self.perfume.pk)
        self.assertEqual(data['results'][0]['final_price'], 9000000)

        with override_settings(MEDIA_ROOT=self.temp_media):

            # Convert a valid uploaded PNG to WebP automatically.
            img_file = SimpleUploadedFile(
                'bottle.png',
                _make_test_image_bytes('PNG', size=(200, 150)),
                content_type='image/png',
            )
            res_upload = staff_client.post(
                reverse('magazine:admin_upload_image'),
                {'upload': img_file},
            )
            self.assertEqual(res_upload.status_code, 200)
            up_data = res_upload.json()
            self.assertTrue(up_data['url'].endswith('.webp'))
            self.assertEqual(up_data['width'], 200)
            self.assertEqual(up_data['height'], 150)

            bad_exe = SimpleUploadedFile('shell.php', b'<?php echo 1; ?>', content_type='application/x-php')
            res_bad_ext = staff_client.post(reverse('magazine:admin_upload_image'), {'upload': bad_exe})
            self.assertEqual(res_bad_ext.status_code, 400)

            fake_jpg = SimpleUploadedFile('fake.jpg', b'not-really-an-image', content_type='image/jpeg')
            res_bad_img = staff_client.post(reverse('magazine:admin_upload_image'), {'upload': fake_jpg})
            self.assertEqual(res_bad_img.status_code, 400)

    def test_full_admin_cms_crud_workflow(self):
        staff_client = Client()
        staff_client.force_login(self.staff_user)
        author = Author.objects.create(name='مریم راد', role_title='کارشناس عطر')
        tag = Tag.objects.create(name='تابستانی')

        # 1. Check the article creation page and CKEditor block studio settings.
        from django.conf import settings as django_settings
        def _assert_no_none(obj):
            if isinstance(obj, dict):
                for v in obj.values():
                    _assert_no_none(v)
            elif isinstance(obj, (list, tuple)):
                for v in obj:
                    _assert_no_none(v)
            else:
                self.assertIsNotNone(obj, 'تنظیمات CKEditor 5 نباید مقدار None/null داشته باشد')
        _assert_no_none(django_settings.CKEDITOR_5_CONFIGS['magazine'])

        add_page = staff_client.get(reverse('admin:magazine_article_add'))
        self.assertEqual(add_page.status_code, 200)
        add_html = add_page.content.decode('utf-8')
        self.assertIn('RAYHA_MAGAZINE_CONFIG', add_html)
        self.assertIn('callback:rayhaMagazineEditorPlugin', add_html)
        self.assertIn('magazine_editor.js', add_html)

        # 2. Create a draft article through the admin.
        with override_settings(MEDIA_ROOT=self.temp_media):
            featured = SimpleUploadedFile(
                'cover.jpg',
                _make_test_image_bytes('JPEG', size=(400, 260)),
                content_type='image/jpeg',
            )
            add_res = staff_client.post(
                reverse('admin:magazine_article_add'),
                data={
                    'title': 'راهنمای انتخاب عطرهای تابستانی',
                    'slug': '',
                    'category': str(self.category.pk),
                    'author': str(author.pk),
                    'tags': [str(tag.pk)],
                    'excerpt': 'خلاصه مقاله برای معرفی عطرهای خنک تابستانی.',
                    'content': (
                        '<h2>معرفی رایحه‌های خنک</h2>'
                        '<p>عطرهای مرکباتی بهترین گزینه برای فصل گرما هستند.</p>'
                        f'<div class="rayha-perfume-embed" data-perfume-id="{self.perfume.pk}"></div>'
                    ),
                    'featured_image': featured,
                    'featured_image_alt': 'شیشه عطر تابستانی',
                    'status': Article.Status.DRAFT,
                    'seo_title': 'بهترین عطرهای تابستانی ۱۴۰۵ | مجله رایحا',
                    'meta_description': 'معرفی و راهنمای خرید بهترین عطرهای خنک و تابستانی اصل.',
                    'focus_keyword': 'عطر تابستانی',
                    'allow_index': 'on',
                    'allow_comments': 'on',
                    'sources-TOTAL_FORMS': '0',
                    'sources-INITIAL_FORMS': '0',
                    'sources-MIN_NUM_FORMS': '0',
                    'sources-MAX_NUM_FORMS': '1000',
                    '_save_draft': '1',
                },
            )
            self.assertEqual(add_res.status_code, 302)

        article = Article.objects.get(title='راهنمای انتخاب عطرهای تابستانی')
        self.assertEqual(article.status, Article.Status.DRAFT)
        self.assertTrue(article.featured_image.name.endswith('.webp'))

        # 2. Preview is available to staff before publication and returns 404 for the public.
        public_client = Client()
        self.assertEqual(public_client.get(article.get_absolute_url()).status_code, 404)
        preview_res = staff_client.get(reverse('magazine:article_preview', args=[article.pk]))
        self.assertEqual(preview_res.status_code, 200)
        self.assertEqual(preview_res['X-Robots-Tag'], 'noindex, nofollow')
        self.assertContains(preview_res, 'کوکو مادمازل')

        # 3. Publish immediately from the admin.
        pub_res = staff_client.post(
            reverse('admin:magazine_article_change', args=[article.pk]),
            data={
                'title': article.title,
                'slug': article.slug,
                'category': str(self.category.pk),
                'author': str(author.pk),
                'tags': [str(tag.pk)],
                'excerpt': article.excerpt,
                'content': article.content,
                'featured_image_alt': article.featured_image_alt,
                'status': Article.Status.DRAFT,
                'allow_index': 'on',
                'allow_comments': 'on',
                'sources-TOTAL_FORMS': '0',
                'sources-INITIAL_FORMS': '0',
                'sources-MIN_NUM_FORMS': '0',
                'sources-MAX_NUM_FORMS': '1000',
                '_publish_now': '1',
            },
        )
        self.assertEqual(pub_res.status_code, 302)
        article.refresh_from_db()
        self.assertEqual(article.status, Article.Status.PUBLISHED)

        # 4. Check the public article and delete it from the admin.
        live_res = public_client.get(article.get_absolute_url())
        self.assertEqual(live_res.status_code, 200)
        self.assertContains(live_res, 'کوکو مادمازل')

        del_res = staff_client.post(
            reverse('admin:magazine_article_delete', args=[article.pk]),
            data={'post': 'yes'},
        )
        self.assertEqual(del_res.status_code, 302)
        self.assertFalse(Article.objects.filter(pk=article.pk).exists())


class MagazinePublicViewsSeoAndInteractionTests(TestCase):
    """تست صفحات عمومی مجله، جستجو، صفحه‌بندی، نقشه سایت، Schema، دیدگاه و بوکمارک."""

    def setUp(self):
        self.client = Client()
        User = get_user_model()
        self.user = User.objects.create_user(
            phone_number='09120000022',
            password='UserPass123!',
            full_name='سارا احمدی',
        )
        self.author = Author.objects.create(name='امیرحسین علوی', role_title='پژوهشگر رایحه')
        self.category = MagazineCategory.objects.first()
        self.tag = Tag.objects.create(name='عود', slug='عود')

        # Create 12 published articles to test pagination at nine per page.
        self.articles = []
        for idx in range(1, 13):
            art = Article.objects.create(
                title=f'مقاله تخصصی شماره {idx} درباره عطر عود',
                slug=f'oud-article-{idx}',
                excerpt=f'توضیح کوتاه مقاله شماره {idx}',
                content=(
                    '<h2>مقدمه رایحه‌شناسی</h2><p>توضیح کامل درباره عطر و اسانس.</p>'
                    '<h3>نحوه ماندگاری</h3><p>جزئیات بیشتر.</p>'
                ),
                category=self.category,
                author=self.author,
                status=Article.Status.PUBLISHED,
                is_featured=(idx <= 2),
                is_recommended=(idx in (3, 4)),
                views_count=idx * 10,
                allow_index=(idx != 12),
            )
            art.tags.add(self.tag)
            self.articles.append(art)

        ArticleSource.objects.create(
            article=self.articles[0],
            title='دانشنامه رایحه فرگرنتیکا',
            url='https://www.fragrantica.com/',
            order=1,
        )

    def test_navbar_links_and_homepage_latest_articles(self):
        home_res = self.client.get(reverse('core:home'))
        self.assertEqual(home_res.status_code, 200)
        html = home_res.content.decode('utf-8')
        self.assertIn(f'href="{reverse("magazine:home")}"', html)
        self.assertIn('مجله عطر', html)
        self.assertIn('تازه‌های مجله عطر رایحا', html)

    def test_magazine_home_pagination_category_tag_author_search(self):
        res_home = self.client.get(reverse('magazine:home'))
        self.assertEqual(res_home.status_code, 200)
        self.assertEqual(len(res_home.context['page_obj']), 9)
        self.assertEqual(res_home.context['paginator'].num_pages, 2)
        self.assertContains(res_home, 'rel="next"')

        res_p2 = self.client.get(reverse('magazine:home') + '?page=2')
        self.assertEqual(res_p2.status_code, 200)
        self.assertEqual(len(res_p2.context['page_obj']), 3)
        self.assertContains(res_p2, 'rel="prev"')

        res_cat = self.client.get(self.category.get_absolute_url())
        self.assertEqual(res_cat.status_code, 200)
        self.assertContains(res_cat, self.category.title)

        res_tag = self.client.get(self.tag.get_absolute_url())
        self.assertEqual(res_tag.status_code, 200)
        self.assertContains(res_tag, self.tag.name)

        res_author = self.client.get(self.author.get_absolute_url())
        self.assertEqual(res_author.status_code, 200)
        self.assertContains(res_author, self.author.name)

        res_search = self.client.get(reverse('magazine:search'), {'q': 'عود'})
        self.assertEqual(res_search.status_code, 200)
        self.assertContains(res_search, 'noindex, follow')
        self.assertGreater(res_search.context['total_count'], 0)

    def test_article_detail_schema_seo_views_and_sources(self):
        art = self.articles[0]
        res = self.client.get(art.get_absolute_url())
        self.assertEqual(res.status_code, 200)
        content = res.content.decode('utf-8')

        # Count the first view and avoid repeated refreshes in the same session.
        art.refresh_from_db()
        self.assertEqual(art.views_count, 11)
        self.client.get(art.get_absolute_url())
        art.refresh_from_db()
        self.assertEqual(art.views_count, 11)

        # Article sources, table of contents, and sharing.
        self.assertIn('دانشنامه رایحه فرگرنتیکا', content)
        self.assertIn('فهرست مطالب', content)
        self.assertIn('href="#sec-1"', content)

        # Check JSON-LD for BlogPosting and BreadcrumbList without Product Schema.
        marker = '<script type="application/ld+json">'
        start = content.index(marker) + len(marker)
        end = content.index('</script>', start)
        schemas = json.loads(content[start:end])
        types = [s.get('@type') for s in schemas]
        self.assertIn('BlogPosting', types)
        self.assertIn('BreadcrumbList', types)
        self.assertNotIn('Product', types)

        # Check the noindex page when allow_index is False.
        noindex_res = self.client.get(self.articles[-1].get_absolute_url())
        self.assertContains(noindex_res, 'noindex, follow')

    def test_sitemap_includes_magazine_and_excludes_noindex_and_draft(self):
        draft = Article.objects.create(
            title='مقاله پیش‌نویس در نقشه سایت نباشد',
            slug='draft-excluded',
            category=self.category,
            content='<p>متن</p>',
            status=Article.Status.DRAFT,
        )
        res = self.client.get('/sitemap.xml')
        self.assertEqual(res.status_code, 200)
        xml = res.content.decode('utf-8')
        self.assertIn('/magazine/', xml)
        self.assertIn('/magazine/oud-article-1/', xml)
        self.assertNotIn('/magazine/oud-article-12/', xml)  # allow_index=False
        self.assertNotIn(draft.slug, xml)

    @override_settings(EITAAYAR_ENABLED=False)
    def test_comments_moderation_likes_and_bookmarks(self):
        art = self.articles[0]

        # Submit a guest comment for approval.
        comment_res = self.client.post(
            reverse('magazine:add_comment', args=[art.slug]),
            data={'author_name': 'زهرا', 'body': 'مقاله بسیار کاربردی بود!'},
        )
        self.assertEqual(comment_res.status_code, 302)
        comment = ArticleComment.objects.get(article=art)
        self.assertFalse(comment.is_approved)

        # Hide the comment before staff approval.
        self.assertNotContains(self.client.get(art.get_absolute_url()), 'مقاله بسیار کاربردی بود!')

        # Show the comment after staff approval.
        comment.is_approved = True
        comment.save()
        self.assertContains(self.client.get(art.get_absolute_url()), 'مقاله بسیار کاربردی بود!')

        # Like and bookmark the article.
        like_res = self.client.post(reverse('magazine:toggle_like', args=[art.slug]))
        self.assertEqual(like_res.status_code, 200)
        self.assertEqual(like_res.json()['status'], 'liked')

        bm_anon = self.client.post(reverse('magazine:toggle_bookmark', args=[art.slug]))
        self.assertEqual(bm_anon.status_code, 401)

        self.client.force_login(self.user)
        bm_auth = self.client.post(reverse('magazine:toggle_bookmark', args=[art.slug]))
        self.assertEqual(bm_auth.status_code, 200)
        self.assertEqual(bm_auth.json()['status'], 'saved')
        self.assertTrue(ArticleBookmark.objects.filter(user=self.user, article=art).exists())

        bm_page = self.client.get(reverse('magazine:bookmarks'))
        self.assertEqual(bm_page.status_code, 200)
        self.assertContains(bm_page, art.title)

    def test_category_page_links_ignore_wsgi_script_url_prefix(self):
        cat_url = self.category.get_absolute_url()
        res = self.client.get(
            cat_url,
            SCRIPT_URL=cat_url,
            REDIRECT_URL=cat_url,
            SCRIPT_NAME=cat_url,
        )
        self.assertEqual(res.status_code, 200)
        art = res.context['articles'][0]
        html = res.content.decode('utf-8')
        self.assertIn(f'href="{art.get_absolute_url()}"', html)
        self.assertIn(f'href="{self.author.get_absolute_url()}"', html)
        self.assertNotIn(f'{cat_url.rstrip("/")}/magazine/', html)
