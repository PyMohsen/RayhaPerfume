import json
import time
from datetime import datetime

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.test import Client, TestCase, override_settings

from apps.products.models import Gender, Nature, Perfume, PerfumeVariant


def _generate_ed25519_keypair():
    private_key = Ed25519PrivateKey.generate()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode('ascii')
    return private_key, public_pem


def _sign_token(private_key, aud='testserver', exp_offset=300, nbf_offset=-10):
    now = int(time.time())
    payload = {
        'aud': aud,
        'nbf': now + nbf_offset,
        'exp': now + exp_offset,
    }
    return jwt.encode(payload, private_key, algorithm='EdDSA')


class TorobApiV3Tests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.private_key, cls.public_pem = _generate_ed25519_keypair()

    def setUp(self):
        self.client = Client()
        self.gender = Gender.objects.create(name='مردانه', slug='men-v3')
        self.nature = Nature.objects.create(name='خنک', slug='cool-v3')
        self.perfume = Perfume.objects.create(
            name='اونتوس',
            name_en='Aventus',
            slug='aventus-v3',
            brand='کرید',
            gender=self.gender,
            nature=self.nature,
            short_description='عطر مردانه لوکس با ماندگاری بالا.',
            is_active=True,
        )
        self.v50 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=5000000,
            discount_percent=20,
            stock=4,
            sku='AVENTUS-V3-50',
        )
        self.v100 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=9000000,
            discount_percent=0,
            stock=0,
            sku='AVENTUS-V3-100',
        )
        inactive = Perfume.objects.create(
            name='غیرفعال',
            name_en='Inactive',
            slug='inactive-v3',
            brand='تست',
            gender=self.gender,
            is_active=False,
        )
        PerfumeVariant.objects.create(
            perfume=inactive,
            size=50,
            price=1000000,
            stock=10,
            sku='INACTIVE-V3-50',
        )

    def _post(self, body, token=None, raw=False, path='/torob_api/v3/products'):
        headers = {'HTTP_X_TOROB_TOKEN_VERSION': '1'}
        if token is not None:
            headers['HTTP_X_TOROB_TOKEN'] = token
        data = body if raw else json.dumps(body)
        return self.client.post(
            path,
            data=data,
            content_type='application/json',
            **headers,
        )

    def test_get_method_not_allowed(self):
        response = self.client.get('/torob_api/v3/products')
        self.assertEqual(response.status_code, 405)

    def test_jwt_verification_enforced(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            # Missing token -> 401
            resp = self._post({'page': 1, 'sort': 'date_added_desc'})
            self.assertEqual(resp.status_code, 401)
            self.assertIn('error', resp.json())

            # Expired token -> 401
            expired = _sign_token(self.private_key, exp_offset=-60, nbf_offset=-120)
            resp = self._post({'page': 1, 'sort': 'date_added_desc'}, token=expired)
            self.assertEqual(resp.status_code, 401)

            # Future nbf -> 401
            future = _sign_token(self.private_key, exp_offset=600, nbf_offset=300)
            resp = self._post({'page': 1, 'sort': 'date_added_desc'}, token=future)
            self.assertEqual(resp.status_code, 401)

            # Wrong audience -> 401
            wrong_aud = _sign_token(self.private_key, aud='other.example.com')
            resp = self._post({'page': 1, 'sort': 'date_added_desc'}, token=wrong_aud)
            self.assertEqual(resp.status_code, 401)

            # Wrong signature -> 401
            other_priv, _ = _generate_ed25519_keypair()
            bad_sig = _sign_token(other_priv, aud='testserver')
            resp = self._post({'page': 1, 'sort': 'date_added_desc'}, token=bad_sig)
            self.assertEqual(resp.status_code, 401)

            # Valid token -> 200
            valid = _sign_token(self.private_key, aud='testserver')
            resp = self._post({'page': 1, 'sort': 'date_added_desc'}, token=valid)
            self.assertEqual(resp.status_code, 200)

    def test_page_pagination_and_schema(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
            TOROBPAY_CLIENT_ID='demo-client',
        ):
            token = _sign_token(self.private_key)
            resp = self._post({'page': 1, 'sort': 'date_updated_desc'}, token=token)
            self.assertEqual(resp.status_code, 200)
            data = resp.json()

            self.assertEqual(data['api_version'], 'torob_api_v3')
            self.assertEqual(data['current_page'], 1)
            self.assertEqual(data['total'], 2)
            self.assertEqual(data['count'], 2)
            self.assertEqual(data['max_pages'], 1)
            self.assertIsNone(data['next_cursor'])

            by_sku = {p['page_unique']: p for p in data['products']}
            self.assertEqual(set(by_sku.keys()), {'AVENTUS-V3-50', 'AVENTUS-V3-100'})

            p50 = by_sku['AVENTUS-V3-50']
            self.assertEqual(p50['product_group_id'], str(self.perfume.pk))
            self.assertEqual(p50['subtitle'], 'Aventus')
            self.assertIsInstance(p50['current_price'], int)
            self.assertEqual(p50['current_price'], 4000000)
            self.assertEqual(p50['old_price'], 5000000)
            self.assertIs(p50['availability'], True)
            self.assertEqual(p50['installment_providers'], ['torobpay'])
            self.assertTrue(p50['page_url'].endswith('/products/aventus-v3/?size=50'))
            self.assertIsNotNone(datetime.fromisoformat(p50['date_added']).tzinfo)
            self.assertIsNotNone(datetime.fromisoformat(p50['date_updated']).tzinfo)

            p100 = by_sku['AVENTUS-V3-100']
            self.assertIs(p100['availability'], False)
            self.assertIsNone(p100['old_price'])
            self.assertEqual(p100['current_price'], 9000000)

    def test_lookup_by_page_urls(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            token = _sign_token(self.private_key)
            resp = self._post(
                {
                    'page_urls': [
                        'http://testserver/products/aventus-v3/?size=50',
                        'http://testserver/products/inactive-v3/?size=50',
                    ]
                },
                token=token,
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['products'][0]['page_unique'], 'AVENTUS-V3-50')

    def test_lookup_by_page_uniques(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            token = _sign_token(self.private_key)
            resp = self._post(
                {'page_uniques': ['AVENTUS-V3-100', 'INACTIVE-V3-50']},
                token=token,
            )
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data['total'], 1)
            self.assertEqual(data['products'][0]['page_unique'], 'AVENTUS-V3-100')

    def test_cursor_pagination(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            token = _sign_token(self.private_key)
            resp = self._post({'sort': 'product_id_desc'}, token=token)
            self.assertEqual(resp.status_code, 200)
            data = resp.json()
            self.assertEqual(data['api_version'], 'torob_api_v3')
            self.assertIsNone(data['next_cursor'])
            self.assertEqual(len(data['products']), 2)
            # Ordered descending by variant PK
            self.assertEqual(
                [p['page_unique'] for p in data['products']],
                ['AVENTUS-V3-100', 'AVENTUS-V3-50'],
            )

    def test_validation_errors(self):
        with override_settings(
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            token = _sign_token(self.private_key)
            bad_payloads = [
                ('{}', True),
                ('not-json', True),
                ({'page_urls': []}, False),
                ({'page_uniques': []}, False),
                ({'page': 0, 'sort': 'date_added_desc'}, False),
                ({'page': 1, 'sort': 'invalid_sort'}, False),
                ({'sort': 'product_id_desc', 'page': 1}, False),
                ({'sort': 'product_id_desc', 'limit': 10}, False),
                ({'sort': 'product_id_desc', 'size': 10}, False),
                ({'page': 1, 'sort': 'date_added_desc', 'page_uniques': ['AVENTUS-V3-50']}, False),
                ({'sort': 'product_id_desc', 'cursor': 'not-valid-base64!'}, False),
            ]
            for payload, raw in bad_payloads:
                resp = self._post(payload, token=token, raw=raw)
                self.assertEqual(resp.status_code, 400, f'Expected 400 for {payload!r}')
                self.assertIn('error', resp.json())
