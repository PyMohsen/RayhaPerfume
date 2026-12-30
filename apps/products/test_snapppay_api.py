import json

from django.test import Client, TestCase, override_settings

from apps.products.models import (
    Gender,
    Nature,
    Perfume,
    PerfumeVariant,
    Scent,
    ScentFamily,
    PerfumeScentScore,
)


class SnappPaySearchApiTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='men-sp')
        self.nature = Nature.objects.create(name='خنک', slug='cool-sp')
        self.family = ScentFamily.objects.create(name='چوبی', slug='woody-sp')
        self.scent = Scent.objects.create(name='میوه‌ای', slug='fruity-sp')

        self.perfume = Perfume.objects.create(
            name='اونتوس',
            name_en='Aventus',
            slug='aventus-sp',
            brand='کرید',
            gender=self.gender,
            nature=self.nature,
            short_description='عطر مردانه لوکس با ماندگاری بالا.',
            description='<p>توضیحات کامل عطر اونتوس</p>',
            is_active=True,
        )
        self.perfume.scent_families.add(self.family)
        PerfumeScentScore.objects.create(perfume=self.perfume, scent=self.scent, percent=80)

        self.v50 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=5000000,
            discount_percent=20,
            stock=4,
            sku='AVENTUS-SP-50',
        )
        self.v100 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=9000000,
            discount_percent=0,
            stock=0,
            sku='AVENTUS-SP-100',
        )

        inactive = Perfume.objects.create(
            name='غیرفعال',
            name_en='Inactive',
            slug='inactive-sp',
            brand='تست',
            gender=self.gender,
            is_active=False,
        )
        PerfumeVariant.objects.create(
            perfume=inactive,
            size=50,
            price=1000000,
            stock=10,
            sku='INACTIVE-SP-50',
        )

    def _post(self, body=None, api_key=None, raw=False, path='/snapppay/v1/product/feed'):
        headers = {}
        if api_key is not None:
            headers['HTTP_X_API_KEY'] = api_key
        data = body if raw else json.dumps(body or {})
        return self.client.post(
            path,
            data=data,
            content_type='application/json',
            **headers,
        )

    @override_settings(SNAPPPAY_SEARCH_API_KEY='')
    def test_post_all_products_and_schema(self):
        response = self._post({'page': 1, 'limit': 10})
        self.assertEqual(response.status_code, 200)
        data = response.json()

        self.assertEqual(data['count'], 2)
        self.assertEqual(data['max_pages'], 1)
        self.assertEqual(data['current_page'], 1)
        self.assertEqual(len(data['products']), 2)

        by_id = {item['id']: item for item in data['products']}
        self.assertIn('AVENTUS-SP-50', by_id)
        self.assertIn('AVENTUS-SP-100', by_id)
        self.assertNotIn('INACTIVE-SP-50', by_id)

        p50 = by_id['AVENTUS-SP-50']
        self.assertEqual(p50['slug'], 'aventus-sp')
        self.assertEqual(p50['title'], 'عطر کرید اونتوس حجم 50 میلی لیتر')
        self.assertEqual(p50['subtitle'], 'Aventus')
        self.assertIn('/products/aventus-sp/?size=50', p50['link'])
        self.assertEqual(p50['availability'], 'instock')
        self.assertEqual(p50['regular_price'], 5000000)
        self.assertEqual(p50['sale_price'], 4000000)
        self.assertEqual(p50['category'], ['عطر و ادکلن', 'عطر مردانه'])
        self.assertEqual(p50['brand'], 'کرید')
        self.assertEqual(p50['size'], '50 میلی لیتر')
        self.assertIsInstance(p50['image_link'], list)
        self.assertIsInstance(p50['description'], dict)
        self.assertEqual(p50['description']['برند'], 'کرید')
        self.assertEqual(p50['description']['جنسیت'], 'مردانه')
        self.assertEqual(p50['description']['طبع'], 'خنک')
        self.assertEqual(p50['description']['گروه بویایی'], 'چوبی')
        self.assertEqual(p50['description']['رایحه'], 'میوه‌ای')
        self.assertNotIn('content', p50)

        p100 = by_id['AVENTUS-SP-100']
        self.assertEqual(p100['availability'], 'outofstock')
        self.assertEqual(p100['regular_price'], 9000000)
        self.assertEqual(p100['sale_price'], 9000000)

    @override_settings(SNAPPPAY_SEARCH_API_KEY='')
    def test_get_pagination_with_size_param(self):
        response = self.client.get('/snapppay/v1/product/feed?page=1&size=1')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['count'], 2)
        self.assertEqual(data['max_pages'], 2)
        self.assertEqual(data['current_page'], 1)
        self.assertEqual(len(data['products']), 1)

        response2 = self.client.get('/snapppay/v1/product/feed/?page=2&size=1')
        self.assertEqual(response2.status_code, 200)
        data2 = response2.json()
        self.assertEqual(data2['current_page'], 2)
        self.assertEqual(len(data2['products']), 1)
        self.assertNotEqual(data['products'][0]['id'], data2['products'][0]['id'])

    @override_settings(SNAPPPAY_SEARCH_API_KEY='')
    def test_lookup_by_products_and_id(self):
        resp = self._post({'products': 'AVENTUS-SP-50'})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['products'][0]['id'], 'AVENTUS-SP-50')

        resp_id = self.client.get(f'/snapppay/v1/product/feed?id={self.v100.pk}')
        self.assertEqual(resp_id.status_code, 200)
        data_id = resp_id.json()
        self.assertEqual(data_id['count'], 1)
        self.assertEqual(data_id['products'][0]['id'], 'AVENTUS-SP-100')

    @override_settings(SNAPPPAY_SEARCH_API_KEY='')
    def test_lookup_by_slugs_and_include_content(self):
        resp = self._post({'slugs': 'aventus-sp', 'include_content': True})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data['count'], 2)
        self.assertIn('توضیحات کامل عطر اونتوس', data['products'][0]['content'])

        resp_single = self.client.get('/snapppay/v1/product/feed?slug=aventus-sp')
        self.assertEqual(resp_single.status_code, 200)
        self.assertEqual(resp_single.json()['count'], 2)

    @override_settings(SNAPPPAY_SEARCH_API_KEY='secret-snapp-key')
    def test_api_key_authentication(self):
        # Missing key -> 401
        resp = self._post({'page': 1})
        self.assertEqual(resp.status_code, 401)

        # Wrong key -> 401
        resp = self._post({'page': 1}, api_key='wrong-key')
        self.assertEqual(resp.status_code, 401)

        # Correct key -> 200
        resp = self._post({'page': 1}, api_key='secret-snapp-key')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()['count'], 2)

    @override_settings(SNAPPPAY_SEARCH_API_KEY='')
    def test_invalid_inputs_and_method_not_allowed(self):
        self.assertEqual(self._post('{bad json', raw=True).status_code, 400)
        self.assertEqual(self._post({'page': 0}).status_code, 400)
        self.assertEqual(self._post({'size': -5}).status_code, 400)
        self.assertEqual(self.client.delete('/snapppay/v1/product/feed').status_code, 405)
