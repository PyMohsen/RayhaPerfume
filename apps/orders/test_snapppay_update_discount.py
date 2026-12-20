from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.orders.models import CouponCode, Order, OrderItem
from apps.products.models import Perfume, PerfumeVariant


class SnapppayUpdateDiscountTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = CustomUser.objects.create_superuser(
            phone_number='09000000001', password='test-password'
        )
        cls.customer = CustomUser.objects.create_user(phone_number='09123456780')
        perfume = Perfume.objects.create(name='Test', slug='snapppay-update-test')
        cls.variant = PerfumeVariant.objects.create(
            perfume=perfume, size=50, price=100003, stock=5, sku='update-test-50'
        )
        cls.other_variant = PerfumeVariant.objects.create(
            perfume=perfume, size=100, price=70000, stock=5, sku='update-test-100'
        )
        now = timezone.now()
        cls.coupon = CouponCode.objects.create(
            code='UPDATE20', discount_percent=20, max_discount=40000,
            min_order_amount=100000, usage_limit=1, used_count=1,
            valid_from=now - timedelta(days=2), valid_to=now - timedelta(days=1),
        )
        cls.order = Order.objects.create(
            user=cls.customer, order_number='RP-UPDATE-DISCOUNT', full_name='Customer',
            phone_number='09123456780', province='Tehran', city='Tehran',
            address='Street', postal_code='1234567890', total_price=270006,
            discount_amount=20000, coupon=cls.coupon, coupon_discount=40000,
            shipping_cost=10000, final_price=220006,
            payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token='test-token',
        )
        cls.item = OrderItem.objects.create(
            order=cls.order, variant=cls.variant, perfume_name='Test', size=50,
            quantity=2, price=100003, discount_percent=10,
        )
        cls.other_item = OrderItem.objects.create(
            order=cls.order, variant=cls.other_variant, perfume_name='Test', size=100,
            quantity=1, price=70000,
        )

    def setUp(self):
        self.client.force_login(self.admin)
        self.url = reverse('admin:orders_order_snapppay_update', args=[self.order.pk])

    def test_initial_discount_uses_existing_coupon_even_if_expired_or_exhausted(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['coupon_discount'], 40000)
        self.assertEqual(response.context['coupon_discount_mode'], 'auto')
        self.assertContains(response, 'data-coupon-percent="20"')
        self.assertContains(response, 'data-coupon-min="100000"')
        self.assertEqual(self.coupon.calculate_discount(250006), 0)

    @patch('apps.orders.admin.SnappPayService.update')
    def test_auto_recalculates_from_discounted_items_on_submit(self, update):
        response = self.client.post(self.url, {
            f'qty_{self.item.pk}': 1, f'qty_{self.other_item.pk}': 1,
            'shipping_cost': 10000, 'coupon_discount': 40000,
            'coupon_discount_mode': 'auto', 'confirm_irreversible': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(update.call_args.kwargs['discount_amount_toman'], 32000)
        self.assertEqual(update.call_args.kwargs['amount_toman'], 138003)
        self.order.refresh_from_db()
        self.assertEqual(self.order.coupon_discount, 32000)
        self.assertEqual(self.order.final_price, 138003)

    @patch('apps.orders.admin.SnappPayService.update')
    def test_auto_removes_discount_below_minimum(self, update):
        response = self.client.post(self.url, {
            f'qty_{self.item.pk}': 1, f'qty_{self.other_item.pk}': 0,
            'shipping_cost': 10000, 'coupon_discount_mode': 'auto',
            'confirm_irreversible': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(update.call_args.kwargs['discount_amount_toman'], 0)
        self.assertEqual(update.call_args.kwargs['amount_toman'], 100003)

    @patch('apps.orders.admin.SnappPayService.update')
    def test_manual_discount_is_preserved(self, update):
        response = self.client.post(self.url, {
            f'qty_{self.item.pk}': 1, f'qty_{self.other_item.pk}': 1,
            'shipping_cost': 10000, 'coupon_discount': 12345,
            'coupon_discount_mode': 'manual', 'confirm_irreversible': 'on',
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(update.call_args.kwargs['discount_amount_toman'], 12345)
        self.assertEqual(update.call_args.kwargs['amount_toman'], 157658)
        self.order.refresh_from_db()
        self.assertEqual(self.order.coupon_discount, 12345)

    @patch('apps.orders.admin.SnappPayService.update')
    def test_manual_discount_cannot_exceed_subtotal(self, update):
        response = self.client.post(self.url, {
            f'qty_{self.item.pk}': 1, f'qty_{self.other_item.pk}': 0,
            'shipping_cost': 10000, 'coupon_discount': 90004,
            'coupon_discount_mode': 'manual', 'confirm_irreversible': 'on',
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['coupon_discount_mode'], 'manual')
        self.assertEqual(response.context['coupon_discount'], 90004)
        update.assert_not_called()

    def test_missing_coupon_keeps_previous_discount_up_to_subtotal(self):
        self.order.coupon = None
        self.order.coupon_discount = 300000
        self.order.save(update_fields=['coupon', 'coupon_discount'])
        response = self.client.get(self.url)
        self.assertEqual(response.context['coupon_discount'], 250006)
