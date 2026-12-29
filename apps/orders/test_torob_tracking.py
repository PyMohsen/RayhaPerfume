import time
from datetime import datetime, timedelta, timezone as dt_timezone

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from apps.orders.models import Order, OrderItem, PaymentSession
from apps.orders.torob_tracking import TOROB_CLID_COOKIE_NAME, TOROB_CLID_MAX_AGE_SECONDS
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


def _to_iso_utc(dt):
    return dt.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


class TorobOrderTrackingTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.private_key, cls.public_pem = _generate_ed25519_keypair()

    def setUp(self):
        self.client = Client()
        User = get_user_model()
        self.user = User.objects.create_user(
            phone_number='09123456789',
            password='TestPassword123!',
            full_name='کاربر تست',
        )
        self.gender = Gender.objects.create(name='مردانه', slug='men-tt')
        self.nature = Nature.objects.create(name='خنک', slug='cool-tt')
        self.perfume = Perfume.objects.create(
            name='اونتوس',
            name_en='Aventus',
            slug='aventus-tt',
            brand='کرید',
            gender=self.gender,
            nature=self.nature,
            short_description='توضیح تست',
            is_active=True,
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=5000000,
            discount_percent=10,
            stock=5,
            sku='AVENTUS-TT-50',
        )

    def _create_order(
        self,
        *,
        torob_clid='',
        status=Order.Status.PROCESSING,
        payment_method=Order.PaymentMethod.TOROBPAY,
        shipping_cost=148000,
        final_price=4648000,
        created_at=None,
        updated_at=None,
    ):
        order = Order.objects.create(
            user=self.user,
            full_name='کاربر تست',
            phone_number='09123456789',
            province='تهران',
            city='تهران',
            address='خیابان ولیعصر',
            postal_code='1234567890',
            total_price=5000000,
            discount_amount=500000,
            coupon_discount=0,
            shipping_cost=shipping_cost,
            final_price=final_price,
            status=status,
            payment_method=payment_method,
            torob_clid=torob_clid,
        )
        OrderItem.objects.create(
            order=order,
            variant=self.variant,
            perfume_name=self.perfume.name,
            size=self.variant.size,
            quantity=1,
            price=self.variant.price,
            discount_percent=self.variant.discount_percent,
        )
        if created_at is not None or updated_at is not None:
            updates = {}
            if created_at is not None:
                updates['created_at'] = created_at
            if updated_at is not None:
                updates['updated_at'] = updated_at
            Order.objects.filter(pk=order.pk).update(**updates)
            order.refresh_from_db()
        return order

    def _get_orders(self, params=None, token=None, path='/torob/v1/orders'):
        headers = {'HTTP_X_TOROB_TOKEN_VERSION': '1'}
        if token is not None:
            headers['HTTP_X_TOROB_TOKEN'] = token
        return self.client.get(path, params or {}, **headers)

    def test_middleware_captures_torob_clid_in_cookie(self):
        response = self.client.get('/robots.txt?torob_clid=abc-123-xyz')
        self.assertEqual(response.status_code, 200)
        cookie = response.cookies.get(TOROB_CLID_COOKIE_NAME)
        self.assertIsNotNone(cookie)
        self.assertEqual(cookie.value, 'abc-123-xyz')
        self.assertEqual(int(cookie['max-age']), TOROB_CLID_MAX_AGE_SECONDS)
        self.assertTrue(cookie['httponly'])

    def test_middleware_ignores_blank_or_oversized_torob_clid(self):
        resp_blank = self.client.get('/robots.txt?torob_clid=%20%20')
        self.assertNotIn(TOROB_CLID_COOKIE_NAME, resp_blank.cookies)

        too_long = 'x' * 300
        resp_long = self.client.get(f'/robots.txt?torob_clid={too_long}')
        self.assertNotIn(TOROB_CLID_COOKIE_NAME, resp_long.cookies)

    def test_disabled_feature_returns_403(self):
        token = _sign_token(self.private_key)
        with override_settings(
            TOROB_ORDER_TRACKING_ENABLED=False,
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            resp = self._get_orders(
                {'purchase_timestamp_gt': '2025-01-01T00:00:00.000000Z', 'limit': '10'},
                token=token,
            )
            self.assertEqual(resp.status_code, 403)
            self.assertFalse(resp.json()['success'])

    def test_jwt_verification_enforced(self):
        params = {'purchase_timestamp_gt': '2025-01-01T00:00:00.000000Z', 'limit': '10'}
        with override_settings(
            TOROB_ORDER_TRACKING_ENABLED=True,
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            self.assertEqual(self._get_orders(params).status_code, 401)
            expired = _sign_token(self.private_key, exp_offset=-60, nbf_offset=-120)
            self.assertEqual(self._get_orders(params, token=expired).status_code, 401)
            wrong_aud = _sign_token(self.private_key, aud='evil.example.com')
            self.assertEqual(self._get_orders(params, token=wrong_aud).status_code, 401)

    def test_post_method_not_allowed(self):
        resp = self.client.post('/torob/v1/orders')
        self.assertEqual(resp.status_code, 405)

    def test_validation_errors_for_params(self):
        token = _sign_token(self.private_key)
        with override_settings(
            TOROB_ORDER_TRACKING_ENABLED=True,
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            self.assertEqual(self._get_orders({'limit': '10'}, token=token).status_code, 400)
            self.assertEqual(
                self._get_orders({'purchase_timestamp_gt': 'not-a-date', 'limit': '10'}, token=token).status_code,
                400,
            )
            self.assertEqual(
                self._get_orders({'purchase_timestamp_gt': '2025-01-01T00:00:00', 'limit': '10'}, token=token).status_code,
                400,
            )
            self.assertEqual(
                self._get_orders({'purchase_timestamp_gt': '2025-01-01T00:00:00Z', 'limit': '0'}, token=token).status_code,
                400,
            )
            self.assertEqual(
                self._get_orders({'purchase_timestamp_gt': '2025-01-01T00:00:00Z', 'limit': '1001'}, token=token).status_code,
                400,
            )

    def test_returns_only_attributed_orders_sorted_ascending_with_expected_schema(self):
        base_time = datetime(2026, 1, 10, 12, 0, 0, tzinfo=dt_timezone.utc)
        self._create_order(torob_clid='', created_at=base_time + timedelta(minutes=1))
        o1 = self._create_order(
            torob_clid='clid-first',
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.TOROBPAY,
            created_at=base_time + timedelta(minutes=2),
            updated_at=base_time + timedelta(minutes=2),
        )
        o2 = self._create_order(
            torob_clid='clid-second',
            status=Order.Status.CANCELLED,
            payment_method=Order.PaymentMethod.SEP,
            created_at=base_time + timedelta(minutes=5),
            updated_at=base_time + timedelta(minutes=30),
        )
        self._create_order(
            torob_clid='clid-third',
            status=Order.Status.DELIVERED,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            created_at=base_time + timedelta(minutes=10),
        )

        token = _sign_token(self.private_key)
        with override_settings(
            TOROB_ORDER_TRACKING_ENABLED=True,
            TOROB_API_VERIFY_TOKEN=True,
            TOROB_API_PUBLIC_KEY=self.public_pem,
        ):
            resp = self._get_orders(
                {'purchase_timestamp_gt': _to_iso_utc(base_time), 'limit': '2'},
                token=token,
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertTrue(body['success'])
            self.assertEqual(len(body['data']), 2)

            first, second = body['data']
            self.assertEqual(first['torob_clid'], o1.torob_clid)
            self.assertEqual(first['status'], 'completed')
            self.assertEqual(first['psp'], 'torobpay')
            self.assertEqual(first['order_value'], 4500000)
            self.assertEqual(first['shipping_amount'], 148000)
            self.assertEqual(first['phone_number'], '09123456789')
            self.assertEqual(first['purchase_timestamp'], _to_iso_utc(o1.created_at))
            self.assertEqual(first['last_updated_timestamp'], _to_iso_utc(o1.updated_at))
            self.assertEqual(len(first['products']), 1)
            self.assertIn(f'?size={self.variant.size}', first['products'][0]['product_url'])
            self.assertEqual(first['products'][0]['product_price'], 4500000)
            self.assertEqual(first['products'][0]['quantity'], 1)

            self.assertEqual(second['torob_clid'], o2.torob_clid)
            self.assertEqual(second['status'], 'cancelled')
            self.assertEqual(second['psp'], 'sep')
            self.assertEqual(second['last_updated_timestamp'], _to_iso_utc(o2.updated_at))

            # Trailing slash route should also work.
            resp_slash = self._get_orders(
                {'purchase_timestamp_gt': _to_iso_utc(base_time + timedelta(hours=1)), 'limit': '10'},
                token=token,
                path='/torob/v1/orders/',
            )
            self.assertEqual(resp_slash.status_code, 200)
            self.assertEqual(resp_slash.json(), {'success': True, 'data': []})

    def test_payment_session_has_torob_clid_field(self):
        ps = PaymentSession.objects.create(
            session_key='RP-TESTCLID',
            user=self.user,
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
            torob_clid='clid-session-1',
        )
        self.assertEqual(ps.torob_clid, 'clid-session-1')
