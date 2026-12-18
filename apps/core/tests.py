import json

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase, Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse, resolve

from apps.core.models import SiteSettings, FAQCategory, FAQ
from apps.core.views import return_policy_view, faq_view
from apps.products.models import Perfume, Gender, PerfumeVariant

class ReturnPolicyViewTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.settings = SiteSettings.get_settings()

    def test_terms_url_does_not_exist(self):
        """مطمئن شویم که آدرس قوانین و مقررات دیگر وجود ندارد"""
        response = self.client.get('/terms/')
        self.assertEqual(response.status_code, 404)

    def test_return_policy_url_resolves(self):
        """مطمئن شویم که URL شرایط مرجوعی کالا به درستی resolve می‌شود"""
        url = reverse('core:return_policy')
        self.assertEqual(url, '/return-policy/')
        resolved = resolve(url)
        self.assertEqual(resolved.func, return_policy_view)

    def test_return_policy_page_default_content(self):
        """مطمئن شویم صفحه شرایط مرجوعی با محتوای پیش‌فرض لود می‌شود"""
        self.settings.return_policy = ''
        self.settings.save()

        response = self.client.get(reverse('core:return_policy'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'core/return_policy.html')
        self.assertContains(response, 'شرایط مرجوعی کالا')

    def test_return_policy_page_custom_content(self):
        """مطمئن شویم متن تنظیم‌شده در SiteSettings در صفحه نمایش داده می‌شود"""
        self.settings.return_policy = '<p>قوانین اختصاصی مرجوعی <strong>تست رایحا</strong></p>'
        self.settings.save()

        response = self.client.get(reverse('core:return_policy'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<p>قوانین اختصاصی مرجوعی <strong>تست رایحا</strong></p>', html=False)

    def test_footer_contains_return_policy_link(self):
        """مطمئن شویم لینک فوتر به شرایط مرجوعی تغییر یافته و لینک قوانین حذف شده است"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('core:return_policy'))
        self.assertContains(response, 'شرایط مرجوعی کالا')
        self.assertNotContains(response, '/terms/')

    def test_sitemap_contains_return_policy(self):
        """مطمئن شویم در sitemap آدرس return-policy قرار دارد و terms نیست"""
        from apps.core.sitemaps import StaticViewSitemap
        sitemap = StaticViewSitemap()
        self.assertIn('core:return_policy', sitemap.items())
        self.assertNotIn('core:terms', sitemap.items())


class SeoAndSerpLeakTests(TestCase):
    def setUp(self):
        self.client = Client()

    def test_footer_has_data_nosnippet(self):
        """مطمئن شویم فوتر دارای صفت data-nosnippet است تا توسط گوگل در اسنیپت SERP ایندکس نشود"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<footer class="footer" data-nosnippet>')

    def test_live_search_raw_text_not_in_dom(self):
        """مطمئن شویم متن‌های استاتیک سرچ زنده در DOM اولیه وجود ندارند"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'در حال جستجو...')
        self.assertNotContains(response, 'نتیجه‌ای یافت نشد')
        self.assertNotContains(response, 'مشاهده همه نتایج')

    def test_cart_notification_raw_text_not_in_dom(self):
        """مطمئن شویم متن نوتیفیکیشن سبد خرید در DOM اولیه صفحات وجود ندارد"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'کالا اضافه شد!')
        self.assertNotContains(response, 'برو به سبد خرید')

    def test_dedicated_meta_descriptions(self):
        """مطمئن شویم صفحات اصلی دارای تگ meta description اختصاصی هستند"""
        pages = [
            (reverse('core:home'), 'فروشگاه اینترنتی عطر رایحا'),
            (reverse('core:about'), 'آشنایی با فروشگاه اینترنتی عطر رایحا'),
            (reverse('core:contact'), 'اطلاعات تماس با عطر رایحا'),
            (reverse('core:faq'), 'پاسخ به متداول‌ترین سوالات کاربران'),
            (reverse('core:return_policy'), 'قوانین، ضوابط و شرایط بازگشت و مرجوعی کالا'),
            (reverse('products:list'), 'فروشگاه آنلاین عطر رایحا'),
        ]
        for url, expected_phrase in pages:
            with self.subTest(url=url):
                res = self.client.get(url)
                self.assertEqual(res.status_code, 200)
                content = res.content.decode('utf-8')
                self.assertIn('<meta name="description" content="', content)
                self.assertIn(expected_phrase, content)


class HomePageStockFilteringTests(TestCase):
    """تست‌های عدم نمایش محصولات ناموجود در صفحه اصلی"""

    def setUp(self):
        self.client = Client()
        self.gender_male = Gender.objects.create(name='مردانه', slug='مردانه')
        self.gender_female = Gender.objects.create(name='زنانه', slug='زنانه')

        # Available men's perfume, featured and popular.
        self.perfume_in_stock_men = Perfume.objects.create(
            name='عطر موجود مردانه',
            name_en='In Stock Men Perfume',
            slug='in-stock-men-perfume',
            brand='برند تست ۱',
            gender=self.gender_male,
            is_active=True,
            is_featured=True,
            views_count=100,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume_in_stock_men,
            size=50,
            price=2000000,
            stock=5,
            sku='SKU-MEN-IN-STOCK',
        )

        # Available women's perfume with a discount.
        self.perfume_in_stock_women = Perfume.objects.create(
            name='عطر موجود زنانه',
            name_en='In Stock Women Perfume',
            slug='in-stock-women-perfume',
            brand='برند تست ۲',
            gender=self.gender_female,
            is_active=True,
            is_featured=True,
            views_count=80,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume_in_stock_women,
            size=100,
            price=3000000,
            discount_percent=15,
            stock=3,
            sku='SKU-WOMEN-IN-STOCK',
        )

        # Unavailable perfume with zero stock.
        self.perfume_out_of_stock = Perfume.objects.create(
            name='عطر ناموجود تستی',
            name_en='Out Of Stock Perfume',
            slug='out-of-stock-perfume',
            brand='برند تست ۳',
            gender=self.gender_male,
            is_active=True,
            is_featured=True,
            views_count=200,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume_out_of_stock,
            size=50,
            price=1500000,
            stock=0,
            sku='SKU-OUT-OF-STOCK',
        )

        # Discounted perfume with no stock.
        self.perfume_discounted_out_of_stock = Perfume.objects.create(
            name='عطر تخفیف‌دار ناموجود',
            name_en='Discounted Out Of Stock Perfume',
            slug='discounted-out-of-stock-perfume',
            brand='برند تست ۴',
            gender=self.gender_female,
            is_active=True,
            is_featured=True,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume_discounted_out_of_stock,
            size=50,
            price=2500000,
            discount_percent=20,
            stock=0,
            sku='SKU-DISCOUNTED-OUT-OF-STOCK',
        )

        # Perfume without variants.
        self.perfume_no_variants = Perfume.objects.create(
            name='عطر بدون واریانت',
            name_en='No Variants Perfume',
            slug='no-variants-perfume',
            brand='برند تست ۵',
            gender=self.gender_male,
            is_active=True,
            is_featured=True,
        )

    def test_out_of_stock_perfumes_excluded_from_homepage_context(self):
        """مطمئن شویم محصولات ناموجود در هیچ‌کدام از بخش‌های صفحه اصلی قرار ندارند"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)

        context_keys = [
            'featured_perfumes',
            'latest_perfumes',
            'popular_perfumes',
            'discounted_perfumes',
            'men_perfumes',
            'women_perfumes',
        ]

        for key in context_keys:
            perfumes_in_section = list(response.context[key])
            self.assertNotIn(
                self.perfume_out_of_stock,
                perfumes_in_section,
                f"{self.perfume_out_of_stock.name} نباید در {key} باشد."
            )
            self.assertNotIn(
                self.perfume_discounted_out_of_stock,
                perfumes_in_section,
                f"{self.perfume_discounted_out_of_stock.name} نباید در {key} باشد."
            )
            self.assertNotIn(
                self.perfume_no_variants,
                perfumes_in_section,
                f"{self.perfume_no_variants.name} نباید در {key} باشد."
            )

    def test_in_stock_perfumes_included_in_homepage(self):
        """محصولات موجود در صفحه اصلی نمایش داده می‌شوند"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)

        # Available men's perfume.
        self.assertIn(self.perfume_in_stock_men, list(response.context['men_perfumes']))

        # Available women's perfume.
        self.assertIn(self.perfume_in_stock_women, list(response.context['women_perfumes']))

        # Available discounted perfume.
        self.assertIn(self.perfume_in_stock_women, list(response.context['discounted_perfumes']))

    def test_out_of_stock_perfumes_not_rendered_in_html(self):
        """مطمئن شویم نام عطرهای ناموجود در محتوای HTML صفحه اصلی رندر نمی‌شود"""
        response = self.client.get(reverse('core:home'))
        self.assertEqual(response.status_code, 200)

        content = response.content.decode('utf-8')
        self.assertNotIn('عطر ناموجود تستی', content)
        self.assertNotIn('عطر تخفیف‌دار ناموجود', content)
        self.assertNotIn('عطر بدون واریانت', content)

        self.assertIn('عطر موجود مردانه', content)
        self.assertIn('عطر موجود زنانه', content)


class FAQModelTests(TestCase):
    """تست‌های مدل‌های دسته‌بندی و سؤالات متداول"""

    def test_category_auto_slug_and_uniqueness_for_persian_titles(self):
        cat1 = FAQCategory.objects.create(title='ارسال و تحویل', icon='truck', order=1)
        cat2 = FAQCategory.objects.create(title='ارسال و تحویل', icon='package', order=2)

        self.assertEqual(cat1.slug, 'ارسال-و-تحویل')
        self.assertEqual(cat2.slug, 'ارسال-و-تحویل-1')
        self.assertIsNotNone(cat1.created_at)
        self.assertIsNotNone(cat1.updated_at)

    def test_category_clean_generates_slug_before_unique_validation(self):
        cat = FAQCategory(title='ضمانت اصالت کالا', slug='', icon='shield-check')
        cat.full_clean()
        self.assertEqual(cat.slug, 'ضمانت-اصالت-کالا')
        cat.save()

        duplicate = FAQCategory(title='دوم', slug='ضمانت-اصالت-کالا')
        with self.assertRaises(ValidationError):
            duplicate.full_clean()

    def test_faq_ordering_and_cascade(self):
        cat = FAQCategory.objects.create(title='خرید و پرداخت', order=1)
        faq2 = FAQ.objects.create(category=cat, question='سؤال دوم', answer='پاسخ دوم', order=2)
        faq1 = FAQ.objects.create(category=cat, question='سؤال اول', answer='پاسخ اول', order=1)

        self.assertEqual(list(cat.faqs.all()), [faq1, faq2])
        self.assertIsNotNone(faq1.created_at)
        self.assertIsNotNone(faq1.updated_at)

        cat.delete()
        self.assertEqual(FAQ.objects.count(), 0)


class FAQViewAndSecurityTests(TestCase):
    """تست‌های نمایش داینامیک، فیلتر، ترتیب، کارایی کوئری، SEO و امنیت XSS در صفحه FAQ"""

    def setUp(self):
        self.client = Client()
        self.faq_url = reverse('core:faq')

    def test_faq_url_and_empty_state(self):
        resolved = resolve(self.faq_url)
        self.assertEqual(resolved.func, faq_view)

        response = self.client.get(self.faq_url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'core/faq.html')
        content = response.content.decode('utf-8')

        self.assertIn('سؤالات متداول', content)
        self.assertIn('پاسخ پرسش‌های شما درباره محصولات، خرید و خدمات عطر رایحا', content)
        self.assertIn('هنوز پاسخ سؤالتان را پیدا نکرده‌اید؟', content)
        self.assertIn('ما اینجا هستیم تا برای انتخاب بهترین رایحه و تجربه خریدی مطمئن همراهتان باشیم.', content)
        self.assertIn('ارتباط با پشتیبانی', content)
        self.assertIn(f'href="{reverse("core:contact")}"', content)
        self.assertIn('در حال حاضر پرسش و پاسخی ثبت نشده است', content)
        self.assertNotIn('application/ld+json', content)

    def test_active_filtering_empty_category_exclusion_and_ordering(self):
        cat_second = FAQCategory.objects.create(
            title='دسته دوم نمایشی',
            description='توضیح دسته دوم',
            icon='credit-card',
            is_active=True,
            order=20,
        )
        cat_first = FAQCategory.objects.create(
            title='دسته اول نمایشی',
            description='توضیح دسته اول',
            icon='truck',
            is_active=True,
            order=10,
        )
        cat_inactive = FAQCategory.objects.create(
            title='دسته غیرفعال',
            is_active=False,
            order=1,
        )
        cat_no_active_faq = FAQCategory.objects.create(
            title='دسته بدون سؤال فعال',
            is_active=True,
            order=2,
        )

        # Questions for the first category in reverse creation order.
        FAQ.objects.create(category=cat_first, question='سؤال ۱-۲', answer='پاسخ ۱-۲', is_active=True, order=20)
        FAQ.objects.create(category=cat_first, question='سؤال ۱-۱', answer='پاسخ ۱-۱', is_active=True, order=10)
        FAQ.objects.create(category=cat_first, question='سؤال غیرفعال ۱', answer='نباید دیده شود', is_active=False, order=1)

        # Question for the second category.
        FAQ.objects.create(category=cat_second, question='سؤال ۲-۱', answer='پاسخ ۲-۱', is_active=True, order=1)

        # An active question in an inactive category and an inactive question in an otherwise empty category.
        FAQ.objects.create(category=cat_inactive, question='سؤال در دسته غیرفعال', answer='مخفی', is_active=True, order=1)
        FAQ.objects.create(category=cat_no_active_faq, question='سؤال غیرفعال تنها', answer='مخفی', is_active=False, order=1)

        response = self.client.get(self.faq_url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')

        # Hide inactive categories and categories without active questions.
        self.assertNotIn('دسته غیرفعال', content)
        self.assertNotIn('سؤال در دسته غیرفعال', content)
        self.assertNotIn('دسته بدون سؤال فعال', content)
        self.assertNotIn('سؤال غیرفعال تنها', content)
        self.assertNotIn('سؤال غیرفعال ۱', content)

        # Show active categories with active questions in their specified order.
        categories_ctx = list(response.context['categories'])
        self.assertEqual(categories_ctx, [cat_first, cat_second])
        self.assertEqual(categories_ctx[0].active_faq_count, 2)
        self.assertEqual(categories_ctx[1].active_faq_count, 1)

        # Check category and question order in the rendered HTML.
        self.assertLess(content.index('دسته اول نمایشی'), content.index('دسته دوم نمایشی'))
        self.assertLess(content.index('سؤال ۱-۱'), content.index('سؤال ۱-۲'))
        self.assertIn('۲ پرسش', content)
        self.assertIn('۱ پرسش', content)

        # Check SEO JSON-LD.
        self.assertIn('application/ld+json', content)
        self.assertIn('"@type": "FAQPage"', content)

    def test_query_count_scales_with_zero_n_plus_one(self):

        # Warm the site settings singleton so its creation query is excluded from the comparison.
        SiteSettings.get_settings()

        # Two categories and four questions.
        for c_idx in range(2):
            cat = FAQCategory.objects.create(title=f'دسته {c_idx}', is_active=True, order=c_idx)
            for f_idx in range(2):
                FAQ.objects.create(category=cat, question=f'سؤال {c_idx}-{f_idx}', answer='پاسخ', is_active=True, order=f_idx)

        with CaptureQueriesContext(connection) as ctx_small:
            res_small = self.client.get(self.faq_url)
            self.assertEqual(res_small.status_code, 200)

        # Increase to seven categories and 35 questions.
        for c_idx in range(2, 7):
            cat = FAQCategory.objects.create(title=f'دسته {c_idx}', is_active=True, order=c_idx)
            for f_idx in range(6):
                FAQ.objects.create(category=cat, question=f'سؤال {c_idx}-{f_idx}', answer='پاسخ', is_active=True, order=f_idx)

        with CaptureQueriesContext(connection) as ctx_large:
            res_large = self.client.get(self.faq_url)
            self.assertEqual(res_large.status_code, 200)

        self.assertEqual(len(ctx_small), len(ctx_large))

    def test_multiline_formatting_and_xss_sanitization(self):
        cat = FAQCategory.objects.create(title='امنیت و قالب‌بندی', is_active=True, order=1)
        FAQ.objects.create(
            category=cat,
            question='سؤال چندخطی با تگ خطرناک؟ </script><script>alert(9)</script>',
            answer=(
                'پاراگراف اول\nخط دوم\n\n'
                '- مورد یک\n- مورد دو\n\n'
                '<script>alert("xss1")</script>'
                '<img src="x" onerror="alert(2)">'
                '<p onclick="alert(3)">متن مجاز</p>'
                '<a href="javascript:alert(4)">لینک خطرناک</a> '
                '<a href="https://rayhaperfume.ir/products/">مشاهده فروشگاه</a>'
            ),
            is_active=True,
            order=1,
        )

        # Test a multiline plain text answer without HTML.
        FAQ.objects.create(
            category=cat,
            question='سؤال متن ساده چندخطی',
            answer='خط نخست\nخط دوم\n\n- نکته اول\n- نکته دوم',
            is_active=True,
            order=2,
        )

        response = self.client.get(self.faq_url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')

        self.assertNotIn('<script>alert', content)
        self.assertNotIn('onerror=', content)
        self.assertNotIn('onclick=', content)
        self.assertNotIn('javascript:', content)
        self.assertIn('متن مجاز', content)
        self.assertIn('لینک خطرناک', content)
        self.assertIn('href="https://rayhaperfume.ir/products/"', content)
        self.assertIn('rel="noopener noreferrer"', content)

        # Format multiple lines and lists in plain text.
        self.assertIn('<p>خط نخست<br>خط دوم</p>', content)
        self.assertIn('<ul><li>نکته اول</li><li>نکته دوم</li></ul>', content)

        # Check that the JSON-LD structure remains valid.
        schema_marker = '<script type="application/ld+json">'
        start = content.index(schema_marker) + len(schema_marker)
        end = content.index('</script>', start)
        schema_data = json.loads(content[start:end])
        self.assertEqual(schema_data['@type'], 'FAQPage')
        self.assertEqual(len(schema_data['mainEntity']), 2)


class FAQAdminWorkflowTests(TestCase):
    """تست چرخه کامل مدیریت دسته‌بندی و سؤالات از طریق Django Admin بدون تغییر کد"""

    def setUp(self):
        User = get_user_model()
        self.admin_user = User.objects.create_superuser(
            phone_number='09120000001',
            password='AdminPassword123!',
            full_name='مدیر تست',
        )
        self.client = Client()
        self.client.force_login(self.admin_user)
        self.public_client = Client()

    def test_full_admin_crud_move_filter_search_and_live_site_reflection(self):

        # 1. Add two categories in Django Admin with blank slugs and Persian titles.
        res_cat1 = self.client.post(
            reverse('admin:core_faqcategory_add'),
            data={
                'title': 'ارسال و بسته‌بندی',
                'slug': '',
                'description': 'اطلاعات ارسال مرسولات',
                'icon': 'truck',
                'is_active': 'on',
                'order': '2',
                'faqs-TOTAL_FORMS': '0',
                'faqs-INITIAL_FORMS': '0',
                'faqs-MIN_NUM_FORMS': '0',
                'faqs-MAX_NUM_FORMS': '1000',
            },
        )
        self.assertEqual(res_cat1.status_code, 302)

        res_cat2 = self.client.post(
            reverse('admin:core_faqcategory_add'),
            data={
                'title': 'اصالت و گارانتی',
                'slug': '',
                'description': '',
                'icon': 'shield-check',
                'is_active': 'on',
                'order': '1',
                'faqs-TOTAL_FORMS': '0',
                'faqs-INITIAL_FORMS': '0',
                'faqs-MIN_NUM_FORMS': '0',
                'faqs-MAX_NUM_FORMS': '1000',
            },
        )
        self.assertEqual(res_cat2.status_code, 302)

        cat_shipping = FAQCategory.objects.get(title='ارسال و بسته‌بندی')
        cat_auth = FAQCategory.objects.get(title='اصالت و گارانتی')

        # 2. Add a question and answer in Django Admin.
        res_faq1 = self.client.post(
            reverse('admin:core_faq_add'),
            data={
                'category': str(cat_shipping.pk),
                'question': 'زمان تحویل سفارش چقدر است؟',
                'answer': 'سفارش‌ها در تهران ۱ تا ۲ روز کاری ارسال می‌شوند.\nدر سایر شهرها ۲ تا ۴ روز کاری.',
                'is_active': 'on',
                'order': '1',
            },
        )
        self.assertEqual(res_faq1.status_code, 302)
        faq1 = FAQ.objects.get(question='زمان تحویل سفارش چقدر است؟')

        # Check that the FAQ page reflects changes immediately.
        site_res = self.public_client.get(reverse('core:faq'))
        self.assertContains(site_res, 'ارسال و بسته‌بندی')
        self.assertContains(site_res, 'زمان تحویل سفارش چقدر است؟')
        self.assertContains(site_res, 'سفارش‌ها در تهران ۱ تا ۲ روز کاری ارسال می‌شوند.')

        # The second category has no questions and should remain hidden.
        self.assertNotContains(site_res, 'اصالت و گارانتی')

        # 3. Test search and filtering in Django Admin.
        search_res = self.client.get(reverse('admin:core_faq_changelist'), {'q': 'تهران'})
        self.assertEqual(search_res.status_code, 200)
        self.assertContains(search_res, 'زمان تحویل سفارش چقدر است؟')

        filter_res = self.client.get(
            reverse('admin:core_faq_changelist'),
            {'is_active__exact': '1', 'category__id__exact': str(cat_shipping.pk)},
        )
        self.assertEqual(filter_res.status_code, 200)
        self.assertContains(filter_res, 'زمان تحویل سفارش چقدر است؟')

        # Test category autocomplete in the admin.
        auto_res = self.client.get(
            reverse('admin:autocomplete'),
            {'app_label': 'core', 'model_name': 'faq', 'field_name': 'category', 'term': 'اصالت'},
        )
        self.assertEqual(auto_res.status_code, 200)
        auto_texts = [item['text'] for item in auto_res.json()['results']]
        self.assertIn('اصالت و گارانتی', auto_texts)

        # 4. Move the question to another category in Django Admin.
        res_move = self.client.post(
            reverse('admin:core_faq_change', args=[faq1.pk]),
            data={
                'category': str(cat_auth.pk),
                'question': 'زمان تحویل سفارش چقدر است؟',
                'answer': 'پاسخ به‌روزرسانی‌شده پس از انتقال دسته‌بندی.',
                'is_active': 'on',
                'order': '1',
            },
        )
        self.assertEqual(res_move.status_code, 302)

        site_after_move = self.public_client.get(reverse('core:faq'))
        self.assertContains(site_after_move, 'اصالت و گارانتی')
        self.assertContains(site_after_move, 'پاسخ به‌روزرسانی‌شده پس از انتقال دسته‌بندی.')
        self.assertNotContains(site_after_move, 'ارسال و بسته‌بندی')

        # 5. Deactivate the question and check that it disappears from the site.
        res_deactivate = self.client.post(
            reverse('admin:core_faq_change', args=[faq1.pk]),
            data={
                'category': str(cat_auth.pk),
                'question': 'زمان تحویل سفارش چقدر است؟',
                'answer': 'پاسخ به‌روزرسانی‌شده پس از انتقال دسته‌بندی.',
                'order': '1',
            },
        )
        self.assertEqual(res_deactivate.status_code, 302)

        site_after_deactivate = self.public_client.get(reverse('core:faq'))
        self.assertNotContains(site_after_deactivate, 'زمان تحویل سفارش چقدر است؟')
        self.assertNotContains(site_after_deactivate, 'اصالت و گارانتی')

        # 6. Delete the question and category through Django Admin.
        res_del_faq = self.client.post(
            reverse('admin:core_faq_delete', args=[faq1.pk]),
            data={'post': 'yes'},
        )
        self.assertEqual(res_del_faq.status_code, 302)
        self.assertFalse(FAQ.objects.filter(pk=faq1.pk).exists())

        res_del_cat = self.client.post(
            reverse('admin:core_faqcategory_delete', args=[cat_shipping.pk]),
            data={'post': 'yes'},
        )
        self.assertEqual(res_del_cat.status_code, 302)
        self.assertFalse(FAQCategory.objects.filter(pk=cat_shipping.pk).exists())

