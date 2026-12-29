from django.test import TestCase, Client
from django.urls import reverse
from apps.products.models import Perfume, Gender, PerfumeVariant, PerfumeImage

class PerfumeSeoTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='مردانه')

    def test_seo_description_with_short_description(self):
        perfume = Perfume.objects.create(
            name='اونتوس',
            name_en='Aventus',
            slug='aventus',
            brand='کرید',
            gender=self.gender,
            short_description='عطر مردانه بسیار جذاب و پرطرفدار با ماندگاری بالا.',
        )
        self.assertEqual(perfume.seo_description, 'عطر مردانه بسیار جذاب و پرطرفدار با ماندگاری بالا.')

    def test_seo_description_with_html_description(self):
        perfume = Perfume.objects.create(
            name='ساواج',
            name_en='Sauvage',
            slug='sauvage',
            brand='دیور',
            gender=self.gender,
            description='<p>عطر دیور ساواج با رایحه <strong>خنک و تند</strong> مناسب فصول گرم سال است.</p>',
        )
        self.assertEqual(
            perfume.seo_description,
            'عطر دیور ساواج با رایحه خنک و تند مناسب فصول گرم سال است.'
        )

    def test_seo_description_fallback_when_empty(self):
        perfume = Perfume.objects.create(
            name='بلو شنل',
            name_en='Bleu de Chanel',
            slug='bleu-de-chanel',
            brand='شنل',
            gender=self.gender,
        )
        self.assertIn('خرید آنلاین عطر مردانه بلو شنل از برند شنل', perfume.seo_description)
        self.assertIn('ضمانت ۱۰۰٪ اصالت کالا', perfume.seo_description)

    def test_product_detail_page_meta_description_rendered(self):
        perfume = Perfume.objects.create(
            name='تست عطر',
            name_en='Test Perfume',
            slug='test-perfume',
            brand='برند تست',
            gender=self.gender,
            short_description='توضیحات کوتاه برای تست سئو و اسنیپت گوگل.',
            is_active=True,
        )
        PerfumeVariant.objects.create(perfume=perfume, size=100, price=5000000, stock=10)

        response = self.client.get(reverse('products:detail', kwargs={'slug': perfume.slug}))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('<meta name="description" content="توضیحات کوتاه برای تست سئو و اسنیپت گوگل.">', content)
        self.assertIn('<meta property="og:title"', content)
        self.assertIn('<meta property="og:description"', content)


class ProductListStockOrderingTests(TestCase):
    """تست‌های نمایش محصولات ناموجود در انتهای لیست در صفحه محصولات"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='مردانه')

        # Product 1: in stock, high price, low view count.
        self.p_in_stock_expensive = Perfume.objects.create(
            name='عطر موجود گران',
            name_en='In Stock Expensive',
            slug='in-stock-expensive',
            brand='برند A',
            gender=self.gender,
            is_active=True,
            views_count=10,
        )
        PerfumeVariant.objects.create(
            perfume=self.p_in_stock_expensive,
            size=50,
            price=10000000,
            stock=5,
            sku='SKU-EXP-50',
        )

        # Product 2: in stock, medium price, high view count.
        self.p_in_stock_cheap = Perfume.objects.create(
            name='عطر موجود ارزان',
            name_en='In Stock Cheap',
            slug='in-stock-cheap',
            brand='برند B',
            gender=self.gender,
            is_active=True,
            views_count=100,
        )
        PerfumeVariant.objects.create(
            perfume=self.p_in_stock_cheap,
            size=50,
            price=2000000,
            stock=10,
            sku='SKU-CHP-50',
        )

        # Product 3: out of stock, lowest price, highest view count.
        self.p_out_of_stock = Perfume.objects.create(
            name='عطر ناموجود خیلی ارزان',
            name_en='Out Of Stock Super Cheap',
            slug='out-of-stock-super-cheap',
            brand='برند C',
            gender=self.gender,
            is_active=True,
            views_count=999,
        )
        PerfumeVariant.objects.create(
            perfume=self.p_out_of_stock,
            size=50,
            price=500000,  # Lowest price of all products.
            stock=0,  # Out of stock.
            sku='SKU-OOS-50',
        )

    def test_out_of_stock_is_last_in_default_sort(self):
        """در مرتب‌سازی پیش‌فرض (جدیدترین)، محصول ناموجود باید در انتهای لیست باشد"""
        response = self.client.get(reverse('products:list'))
        self.assertEqual(response.status_code, 200)

        perfumes = list(response.context['perfumes'])
        self.assertEqual(perfumes[-1], self.p_out_of_stock)
        self.assertIn(self.p_in_stock_expensive, perfumes[:-1])
        self.assertIn(self.p_in_stock_cheap, perfumes[:-1])

    def test_out_of_stock_is_last_in_price_low_sort(self):
        """حتی با مرتب‌سازی ارزان‌ترین، محصول ناموجود ارزان‌قیمت باید در انتهای لیست باشد"""
        response = self.client.get(reverse('products:list') + '?sort=price_low')
        self.assertEqual(response.status_code, 200)

        perfumes = list(response.context['perfumes'])
        self.assertEqual(perfumes[-1], self.p_out_of_stock)
        self.assertEqual(perfumes[0], self.p_in_stock_cheap)
        self.assertEqual(perfumes[1], self.p_in_stock_expensive)

    def test_out_of_stock_is_last_in_price_high_sort(self):
        """در مرتب‌سازی گران‌ترین، محصول ناموجود در انتهای لیست باشد"""
        response = self.client.get(reverse('products:list') + '?sort=price_high')
        self.assertEqual(response.status_code, 200)

        perfumes = list(response.context['perfumes'])
        self.assertEqual(perfumes[-1], self.p_out_of_stock)
        self.assertEqual(perfumes[0], self.p_in_stock_expensive)
        self.assertEqual(perfumes[1], self.p_in_stock_cheap)

    def test_out_of_stock_is_last_in_popular_sort(self):
        """حتی با بالاترین بازدید، محصول ناموجود باید در انتهای لیست محبوب‌ترین باشد"""
        response = self.client.get(reverse('products:list') + '?sort=popular')
        self.assertEqual(response.status_code, 200)

        perfumes = list(response.context['perfumes'])
        self.assertEqual(perfumes[-1], self.p_out_of_stock)
        self.assertEqual(perfumes[0], self.p_in_stock_cheap)
        self.assertEqual(perfumes[1], self.p_in_stock_expensive)

    def test_filter_only_available_excludes_out_of_stock(self):
        """با فعال‌سازی فیلتر 'فقط کالاهای موجود'، محصول ناموجود به کل حذف می‌شود"""
        response = self.client.get(reverse('products:list') + '?available=1')
        self.assertEqual(response.status_code, 200)

        perfumes = list(response.context['perfumes'])
        self.assertNotIn(self.p_out_of_stock, perfumes)
        self.assertIn(self.p_in_stock_cheap, perfumes)
        self.assertIn(self.p_in_stock_expensive, perfumes)


class ProductPaginationTests(TestCase):
    """تست‌های کامل سیستم صفحه‌بندی محصولات"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='یونیسکس', slug='unisex')

        # Create 28 test perfumes.
        self.perfumes = []
        for i in range(1, 29):
            p = Perfume.objects.create(
                name=f'عطر شماره {i}',
                name_en=f'Perfume {i}',
                slug=f'perfume-{i}',
                brand='رایحا',
                gender=self.gender,
                is_active=True,
            )
            PerfumeVariant.objects.create(
                perfume=p,
                size=50,
                price=1000000 * i,
                stock=5,
                sku=f'SKU-TEST-{i}',
            )
            self.perfumes.append(p)

    def test_pagination_page_1_has_12_items_and_total_count(self):
        """صفحه اول شامل ۱۲ محصول است و total_count کل محصولات را برمی‌گرداند"""
        response = self.client.get(reverse('products:list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_count'], 28)
        self.assertEqual(len(response.context['page_obj']), 12)
        self.assertEqual(response.context['page_obj'].number, 1)
        self.assertEqual(response.context['paginator'].num_pages, 3)

        content = response.content.decode('utf-8')

        # Check the total count in the header.
        self.assertIn('۲۸ عطر یافت شد', content)

        # Check navigation on the first page. The previous button should be disabled.
        self.assertIn('pagination-btn-prev is-disabled', content)

        # The next button should be enabled.
        self.assertIn('pagination-btn-next', content)
        self.assertNotIn('pagination-btn-next is-disabled', content)

    def test_pagination_page_2(self):
        """صفحه دوم شامل ۱۲ محصول بعدی است"""
        response = self.client.get(reverse('products:list') + '?page=2')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['total_count'], 28)
        self.assertEqual(len(response.context['page_obj']), 12)
        self.assertEqual(response.context['page_obj'].number, 2)

        content = response.content.decode('utf-8')

        # Both previous and next buttons should be enabled.
        self.assertNotIn('pagination-btn-prev is-disabled', content)
        self.assertNotIn('pagination-btn-next is-disabled', content)

    def test_pagination_last_page(self):
        """صفحه آخر شامل محصولات باقیمانده (۴ محصول) است و دکمه بعدی غیرفعال است"""
        response = self.client.get(reverse('products:list') + '?page=3')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context['page_obj']), 4)
        self.assertEqual(response.context['page_obj'].number, 3)

        content = response.content.decode('utf-8')

        # The next button should be disabled.
        self.assertIn('pagination-btn-next is-disabled', content)

        # The previous button should be enabled.
        self.assertNotIn('pagination-btn-prev is-disabled', content)

    def test_invalid_page_number_falls_back_to_page_1(self):
        """ورود شماره صفحه نامعتبر (رشته یا منفی) بدون خطا صفحه اول را لود می‌کند"""
        response = self.client.get(reverse('products:list') + '?page=invalid')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 1)

    def test_out_of_range_page_number_falls_back_to_last_page(self):
        """ورود شماره صفحه فراتر از محدوده، صفحه آخر را لود می‌کند"""
        response = self.client.get(reverse('products:list') + '?page=9999')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['page_obj'].number, 3)

    def test_url_replace_template_tag_preserves_multiple_filters(self):
        """تگ url_replace تمام پارامترهای GET شامل فیلترهای چند مقداره را حفظ کرده و فقط page را جایگزین می‌کند"""
        from django.test import RequestFactory
        from apps.products.templatetags.product_tags import url_replace
        factory = RequestFactory()
        request = factory.get('/products/?gender=men&gender=women&sort=popular&page=1')
        context = {'request': request}
        new_qs = url_replace(context, page=2)
        self.assertIn('gender=men', new_qs)
        self.assertIn('gender=women', new_qs)
        self.assertIn('sort=popular', new_qs)
        self.assertIn('page=2', new_qs)
        self.assertNotIn('page=1', new_qs)

    def test_single_page_hides_pagination_block(self):
        """اگر تعداد کل محصولات کمتر یا مساوی ۱۲ باشد، کل بلاک صفحه‌بندی مخفی می‌شود"""
        Perfume.objects.filter(id__gt=self.perfumes[4].id).delete()
        self.assertEqual(Perfume.objects.count(), 5)

        response = self.client.get(reverse('products:list'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['paginator'].num_pages, 1)
        content = response.content.decode('utf-8')
        self.assertNotIn('pagination-wrapper', content)
        self.assertNotIn('pagination-nav', content)


class ProductCardSecondaryImageTests(TestCase):
    """تست‌های تصویر دوم عطر و نمایش آن روی کارت محصول"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='مردانه')
        self.perfume = Perfume.objects.create(
            name='عطر تست دو تصویر',
            name_en='Dual Image Perfume',
            slug='dual-image-perfume',
            brand='رایحا',
            gender=self.gender,
            is_active=True,
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=2500000,
            stock=5,
            sku='SKU-DUAL-50',
        )

    def test_secondary_image_none_when_zero_or_one_image(self):
        self.assertIsNone(self.perfume.primary_image)
        self.assertIsNone(self.perfume.secondary_image)

        img1 = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/img1.jpg',
            is_primary=True,
            order=0,
        )
        self.assertEqual(self.perfume.primary_image, img1)
        self.assertIsNone(self.perfume.secondary_image)

    def test_secondary_image_picks_second_ordered_image(self):
        img_second = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/second.jpg',
            is_primary=False,
            order=1,
        )
        img_third = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/third.jpg',
            is_primary=False,
            order=2,
        )
        img_primary = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/primary.jpg',
            is_primary=True,
            order=5,
        )

        # Without prefetching.
        self.assertEqual(self.perfume.primary_image, img_primary)
        self.assertEqual(self.perfume.secondary_image, img_second)
        self.assertNotEqual(self.perfume.secondary_image, img_third)

        # With prefetching and no extra query.
        prefetched = Perfume.objects.prefetch_related('images').get(pk=self.perfume.pk)
        with self.assertNumQueries(0):
            self.assertEqual(prefetched.primary_image, img_primary)
            self.assertEqual(prefetched.secondary_image, img_second)

    def test_secondary_image_without_primary_flag(self):
        img1 = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/first_no_flag.jpg',
            is_primary=False,
            order=0,
        )
        img2 = PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/second_no_flag.jpg',
            is_primary=False,
            order=1,
        )

        prefetched = Perfume.objects.prefetch_related('images').get(pk=self.perfume.pk)
        self.assertEqual(prefetched.primary_image, img1)
        self.assertEqual(prefetched.secondary_image, img2)

    def test_product_card_renders_secondary_image_when_present(self):
        PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/card_primary.jpg',
            is_primary=True,
            order=0,
        )
        PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/card_secondary.jpg',
            is_primary=False,
            order=1,
        )

        response = self.client.get(reverse('products:list'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('has-secondary-image', content)
        self.assertIn('product-card-img-primary', content)
        self.assertIn('product-card-img-secondary', content)
        self.assertIn('card_primary.jpg', content)
        self.assertIn('card_secondary.jpg', content)

    def test_product_card_without_secondary_image_omits_secondary_markup(self):
        PerfumeImage.objects.create(
            perfume=self.perfume,
            image='perfumes/only_primary.jpg',
            is_primary=True,
            order=0,
        )

        response = self.client.get(reverse('products:list'))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('product-card-img-primary', content)
        self.assertIn('only_primary.jpg', content)
        self.assertNotIn('has-secondary-image', content)
        self.assertNotIn('product-card-img-secondary', content)


class PerfumeSpecsVolumeTests(TestCase):
    """تست‌های نمایش حجم در مشخصات محصول"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='men')
        self.perfume = Perfume.objects.create(
            name='بلو شنل',
            name_en='Bleu de Chanel',
            slug='bleu-de-chanel',
            brand='شنل',
            gender=self.gender,
            is_active=True,
        )

    def test_volume_when_both_50ml_and_100ml_in_stock(self):

        # Both 50 ml and 100 ml are available. Return 50 ml.
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=5, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=10, sku='CHANEL-100')

        self.assertEqual(self.perfume.specs_volume, '50 میلی لیتر')
        self.assertEqual(self.perfume.volume_display, '50 میلی لیتر')

    def test_volume_when_only_50ml_in_stock(self):

        # 50 ml is available and 100 ml is unavailable. Return 50 ml.
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=5, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=0, sku='CHANEL-100')

        self.assertEqual(self.perfume.specs_volume, '50 میلی لیتر')
        self.assertEqual(self.perfume.volume_display, '50 میلی لیتر')

    def test_volume_when_50ml_out_of_stock_and_100ml_in_stock(self):

        # 50 ml is unavailable and 100 ml is available. Return 100 ml.
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=0, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=5, sku='CHANEL-100')

        self.assertEqual(self.perfume.specs_volume, '100 میلی لیتر')

    def test_volume_when_only_100ml_exists_and_in_stock(self):

        # Only 100 ml is available.
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=5, sku='CHANEL-100')

        self.assertEqual(self.perfume.specs_volume, '100 میلی لیتر')

    def test_volume_when_all_variants_out_of_stock(self):

        # Both variants are unavailable. Return unavailable.
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=0, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=0, sku='CHANEL-100')

        self.assertEqual(self.perfume.specs_volume, 'ناموجود')

    def test_volume_when_no_variants_exist(self):

        # There are no variants.
        self.assertEqual(self.perfume.specs_volume, 'ناموجود')

    def test_volume_rendered_in_variant_options(self):

        # Volume is shown in the variant selector.
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=3, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=5, sku='CHANEL-100')

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<span class="variant-size">۵۰ میلی‌لیتر</span>')
        self.assertContains(response, '<span class="variant-size">۱۰۰ میلی‌لیتر</span>')

    def test_variants_rendered_as_unavailable_when_out_of_stock(self):
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=0, sku='CHANEL-50')
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=5000000, stock=0, sku='CHANEL-100')

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<span class="variant-unavailable">ناموجود</span>', count=2)

    def test_specs_table_rendered_with_volume_after_notes(self):
        PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=3000000, stock=3, sku='CHANEL-50')

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')
        self.assertIn('id="specs"', html)
        self.assertIn('<th>حجم</th>', html)
        self.assertIn('<td>50 میلی لیتر</td>', html)
        self.assertLess(html.index('id="specs"'), html.index('id="description"'))


class ProductDetailInstallmentCardsTests(TestCase):
    """تست نمایش کارت‌های خرید اقساطی ترب‌پی و اسنپ‌پی در صفحه جزئیات محصول"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='مردانه')
        self.perfume = Perfume.objects.create(
            name='اونتوس تست',
            name_en='Aventus Test',
            slug='aventus-test',
            brand='کرید',
            gender=self.gender,
            is_active=True,
        )

    def test_both_installment_cards_rendered_when_variant_available(self):
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=4000000, stock=5, sku='AVN-100')

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('id="installment-cards"', content)
        self.assertIn('id="torob-installment-card"', content)
        self.assertIn('id="snapppay-installment-card"', content)
        self.assertIn('هر قسط با ترب‌پی:', content)
        self.assertIn('هر قسط با اسنپ‌پی:', content)
        self.assertIn('id="snapppay-installment-amount">۱,۰۰۰,۰۰۰ تومان</strong>', content)
        self.assertNotIn('id="snapppay-installment-card" data-eligible-url="/orders/snapppay/eligible/" aria-label="خرید اقساطی با اسنپ‌پی" style="display: none;"', content)

    def test_installment_cards_hidden_when_unavailable(self):
        PerfumeVariant.objects.create(perfume=self.perfume, size=100, price=4000000, stock=0, sku='AVN-100-OOS')

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode('utf-8')
        self.assertIn('id="installment-cards" style="display: none;"', content)
        self.assertIn('id="torob-installment-card" aria-label="خرید اقساطی با ترب‌پی" style="display: none;"', content)
        self.assertIn('id="snapppay-installment-card"', content)


class ProductDetailTorobMetaAndSchemaTests(TestCase):
    """تست متاتگ‌های ترب و اسکیمای JSON-LD محصول در صفحه جزئیات"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='men-torob')
        self.perfume = Perfume.objects.create(
            name='ساواج',
            name_en='Sauvage',
            slug='sauvage-torob-test',
            brand='دیور',
            gender=self.gender,
            is_active=True,
        )

    def _extract_json_ld(self, html):
        import json
        import re
        match = re.search(
            r'<script type="application/ld\+json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertIsNotNone(match, 'JSON-LD script tag not found')
        return json.loads(match.group(1))

    def test_meta_tags_and_schema_when_in_stock_with_discount(self):
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=4000000,
            discount_percent=25,
            stock=4,
            sku='SAUVAGE-50',
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=7000000,
            stock=2,
            sku='SAUVAGE-100',
        )

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')

        self.assertIn('<meta name="product_id" content="SAUVAGE-50">', html)
        self.assertIn('<meta name="product_name" content="ساواج حجم 50 میلی لیتر">', html)
        self.assertIn('<meta name="product_price" content="3000000">', html)
        self.assertIn('<meta name="product_old_price" content="4000000">', html)
        self.assertIn('<meta name="availability" content="instock">', html)

        schema = self._extract_json_ld(html)
        self.assertEqual(schema['@type'], 'Product')
        self.assertEqual(schema['name'], 'ساواج حجم 50 میلی لیتر')
        self.assertEqual(schema['sku'], 'SAUVAGE-50')
        self.assertEqual(schema['brand'], {'@type': 'Brand', 'name': 'دیور'})
        self.assertEqual(
            schema['additionalProperty'],
            [{'@type': 'PropertyValue', 'name': 'حجم', 'value': '50 میلی لیتر'}],
        )
        self.assertEqual(schema['offers']['price'], 30000000)
        self.assertEqual(schema['offers']['priceCurrency'], 'IRR')
        self.assertEqual(schema['offers']['availability'], 'https://schema.org/InStock')

    def test_meta_tags_and_schema_fall_back_to_100ml_when_50ml_out_of_stock(self):
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=4000000,
            stock=0,
            sku='SAUVAGE-50-OOS',
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=7000000,
            stock=3,
            sku='SAUVAGE-100-IN',
        )

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')

        self.assertIn('<meta name="product_id" content="SAUVAGE-100-IN">', html)
        self.assertIn('<meta name="product_name" content="ساواج حجم 100 میلی لیتر">', html)
        self.assertIn('<meta name="product_price" content="7000000">', html)
        self.assertNotIn('name="product_old_price"', html)
        self.assertIn('<meta name="availability" content="instock">', html)

        schema = self._extract_json_ld(html)
        self.assertEqual(schema['sku'], 'SAUVAGE-100-IN')
        self.assertEqual(schema['offers']['price'], 70000000)
        self.assertEqual(schema['offers']['availability'], 'https://schema.org/InStock')
        self.assertEqual(schema['additionalProperty'][0]['value'], '100 میلی لیتر')

    def test_meta_tags_and_schema_when_out_of_stock(self):
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=4000000,
            stock=0,
            sku='SAUVAGE-50-OOS',
        )

        response = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(response.status_code, 200)
        html = response.content.decode('utf-8')

        self.assertIn('<meta name="availability" content="outofstock">', html)
        schema = self._extract_json_ld(html)
        self.assertEqual(schema['offers']['availability'], 'https://schema.org/OutOfStock')

    def test_size_query_param_renders_independent_50ml_and_100ml_records(self):
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=4000000,
            discount_percent=10,
            stock=0,
            sku='SAUVAGE-50',
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=7000000,
            stock=3,
            sku='SAUVAGE-100',
        )

        # ?size=50 shows the 50ml variant even though it is out of stock.
        resp_50 = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}) + '?size=50')
        self.assertEqual(resp_50.status_code, 200)
        html_50 = resp_50.content.decode('utf-8')
        self.assertIn('<meta name="product_id" content="SAUVAGE-50">', html_50)
        self.assertIn('<meta name="product_name" content="ساواج حجم 50 میلی لیتر">', html_50)
        self.assertIn('<meta name="product_price" content="3600000">', html_50)
        self.assertIn('<meta name="product_old_price" content="4000000">', html_50)
        self.assertIn('<meta name="availability" content="outofstock">', html_50)
        self.assertIn('<td>50 میلی لیتر</td>', html_50)
        self.assertIn('?size=50">', html_50)
        schema_50 = self._extract_json_ld(html_50)
        self.assertEqual(schema_50['sku'], 'SAUVAGE-50')
        self.assertEqual(schema_50['offers']['price'], 36000000)
        self.assertEqual(schema_50['offers']['availability'], 'https://schema.org/OutOfStock')
        self.assertTrue(schema_50['url'].endswith('?size=50'))

        # ?size=100 shows the 100ml variant independently with its own price and SKU.
        resp_100 = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}) + '?size=100')
        self.assertEqual(resp_100.status_code, 200)
        html_100 = resp_100.content.decode('utf-8')
        self.assertIn('<meta name="product_id" content="SAUVAGE-100">', html_100)
        self.assertIn('<meta name="product_name" content="ساواج حجم 100 میلی لیتر">', html_100)
        self.assertIn('<meta name="product_price" content="7000000">', html_100)
        self.assertNotIn('name="product_old_price"', html_100)
        self.assertIn('<meta name="availability" content="instock">', html_100)
        self.assertIn('<td>100 میلی لیتر</td>', html_100)
        schema_100 = self._extract_json_ld(html_100)
        self.assertEqual(schema_100['sku'], 'SAUVAGE-100')
        self.assertEqual(schema_100['offers']['price'], 70000000)
        self.assertEqual(schema_100['offers']['availability'], 'https://schema.org/InStock')
        self.assertTrue(schema_100['url'].endswith('?size=100'))

    def test_invalid_size_query_param_falls_back_to_default_variant(self):
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=4000000,
            stock=0,
            sku='SAUVAGE-50-OOS',
        )
        PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=7000000,
            stock=3,
            sku='SAUVAGE-100-IN',
        )

        resp = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}) + '?size=abc')
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('<meta name="product_id" content="SAUVAGE-100-IN">', html)
        schema = self._extract_json_ld(html)
        self.assertFalse(schema['url'].endswith('?size=abc'))


class TorobProductsApiTests(TestCase):
    """تست API رسمی ترب برای ثبت مستقل هر حجم (۵۰ و ۱۰۰ میل)"""

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='men-torob-api')
        self.perfume = Perfume.objects.create(
            name='اونتوس',
            name_en='Aventus',
            slug='aventus-torob-api',
            brand='کرید',
            gender=self.gender,
            is_active=True,
        )
        self.v50 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=5000000,
            discount_percent=20,
            stock=4,
            sku='AVENTUS-50',
        )
        self.v100 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=9000000,
            discount_percent=0,
            stock=0,
            sku='AVENTUS-100',
        )
        inactive = Perfume.objects.create(
            name='غیرفعال',
            name_en='Inactive',
            slug='inactive-torob-api',
            brand='تست',
            gender=self.gender,
            is_active=False,
        )
        PerfumeVariant.objects.create(
            perfume=inactive,
            size=50,
            price=1000000,
            stock=10,
            sku='INACTIVE-50',
        )

    def test_api_lists_each_volume_as_separate_record(self):
        response = self.client.get(reverse('products:torob_api'))
        self.assertEqual(response.status_code, 200)
        data = response.json()

        self.assertEqual(data['api_version'], 'torob_api_v3')
        self.assertEqual(data['current_page'], 1)
        self.assertEqual(data['total'], 2)
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['max_pages'], 1)
        self.assertEqual(len(data['products']), 2)

        by_sku = {item['page_unique']: item for item in data['products']}
        self.assertIn('AVENTUS-50', by_sku)
        self.assertIn('AVENTUS-100', by_sku)

        p50 = by_sku['AVENTUS-50']
        self.assertEqual(p50['title'], 'اونتوس حجم 50 میلی لیتر')
        self.assertEqual(p50['current_price'], 4000000)
        self.assertEqual(p50['old_price'], 5000000)
        self.assertEqual(p50['availability'], 'instock')
        self.assertTrue(p50['page_url'].endswith('/products/aventus-torob-api/?size=50'))
        self.assertEqual(p50['spec']['حجم'], '50 میلی لیتر')

        p100 = by_sku['AVENTUS-100']
        self.assertEqual(p100['title'], 'اونتوس حجم 100 میلی لیتر')
        self.assertEqual(p100['current_price'], 9000000)
        self.assertEqual(p100['old_price'], 0)
        self.assertEqual(p100['availability'], 'outofstock')
        self.assertTrue(p100['page_url'].endswith('/products/aventus-torob-api/?size=100'))
        self.assertEqual(p100['spec']['حجم'], '100 میلی لیتر')

    def test_api_post_filter_by_page_unique(self):
        import json
        response = self.client.post(
            reverse('products:torob_api'),
            data=json.dumps({'page_unique': 'AVENTUS-100'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['products'][0]['page_unique'], 'AVENTUS-100')
        self.assertEqual(data['products'][0]['current_price'], 9000000)

    def test_api_post_filter_by_page_url(self):
        import json
        response = self.client.post(
            reverse('products:torob_api'),
            data=json.dumps({'page_url': 'http://testserver/products/aventus-torob-api/?size=50'}),
            content_type='application/json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['products'][0]['page_unique'], 'AVENTUS-50')
        self.assertEqual(data['products'][0]['current_price'], 4000000)


