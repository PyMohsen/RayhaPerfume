import io
from unittest.mock import patch
from PIL import Image

from django.conf import settings
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import CustomUser, UserAddress
from apps.orders.models import (
    Order,
    OrderItem,
    PaymentSession,
    DirectPayment,
    PaymentResultGrant,
    CouponCode,
)
from apps.products.models import Perfume, PerfumeVariant

@override_settings(SECURE_SSL_REDIRECT=False)
class OrderPaymentFlowTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09123456789',
            full_name='Test User',
            email='testuser@example.com'
        )
        self.client.force_login(self.user)

        self.address = UserAddress.objects.create(
            user=self.user,
            title='Home',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890'
        )

        self.perfume = Perfume.objects.create(
            name='Test Perfume',
            slug='test-perfume',
            brand='Test Brand',
            description='Test Description'
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=100000,
            stock=10,
            sku='test-sku'
        )

        session = self.client.session
        session['cart'] = {
            str(self.variant.id): {
                'quantity': 2,
                'price': 100000
            }
        }
        session.save()

        self.create_url = reverse('orders:create')
        self.checkout_url = reverse('orders:checkout')
        self.callback_url = reverse('orders:payment_callback')
        self.failure_url = reverse('orders:payment_failure')

    def test_create_order_without_address_id(self):
        """Submitting without address when multiple addresses exist redirects with error."""
        UserAddress.objects.create(
            user=self.user,
            title='Work',
            full_name='Test User 2',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 2',
            postal_code='1234567891'
        )
        response = self.client.post(self.create_url, {})
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.checkout_url)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(PaymentSession.objects.count(), 0)

    def test_create_order_with_invalid_address_id(self):
        """Submitting with an invalid address_id redirects with error."""
        response = self.client.post(self.create_url, {'address_id': 99999})
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.checkout_url)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(PaymentSession.objects.count(), 0)

    @patch('apps.orders.views.SepPaymentService')
    def test_create_order_creates_payment_session_and_NO_order(self, mock_sep_cls):
        """Clicking submit order creates a PaymentSession, but absolutely NO Order yet."""
        mock_instance = mock_sep_cls.return_value
        mock_instance.request_payment.return_value = {
            'success': True,
            'token': 'sep-token-123',
            'url': 'https://sep.shaparak.ir/OnlinePG/OnlinePG'
        }

        response = self.client.post(self.create_url, {'address_id': self.address.id})
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/redirect_to_gateway.html')

        # NO Order registered before payment
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)

        # PaymentSession was created
        self.assertEqual(PaymentSession.objects.count(), 1)
        ps = PaymentSession.objects.first()
        self.assertEqual(ps.user, self.user)
        self.assertEqual(ps.payment_token, 'sep-token-123')
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)
        self.assertEqual(ps.final_price, 200000 + getattr(settings, 'SHIPPING_COST', 0))

        # Stock is NOT deducted yet
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)

    @patch('apps.orders.views.SepPaymentService')
    def test_create_order_gateway_failure_registers_NO_order(self, mock_sep_cls):
        """If IPG token request fails, no order is created and session is marked failed."""
        mock_instance = mock_sep_cls.return_value
        mock_instance.request_payment.return_value = {
            'success': False,
            'error': 'Terminal inactive'
        }

        response = self.client.post(self.create_url, {'address_id': self.address.id})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.count(), 0)

        ps = PaymentSession.objects.first()
        self.assertEqual(ps.status, PaymentSession.Status.FAILED)

    def _make_coupon(self, code, *, usage_limit, used_count):
        from datetime import timedelta
        from django.utils import timezone

        now = timezone.now()
        return CouponCode.objects.create(
            code=code,
            discount_percent=20,
            usage_limit=usage_limit,
            used_count=used_count,
            is_active=True,
            valid_from=now - timedelta(days=1),
            valid_to=now + timedelta(days=1),
        )

    def test_exhausted_coupon_is_removed_before_checkout_submission(self):
        coupon = self._make_coupon('FULL1', usage_limit=1, used_count=1)
        session = self.client.session
        session['coupon_code'] = coupon.code
        session.save()

        with patch('apps.orders.coupon_accounting.create_checkout_reservation') as mock_reserve:
            with patch('apps.orders.views.TorobPayService.create_payment') as mock_create:
                response = self.client.post(self.create_url, {
                    'address_id': self.address.id,
                    'payment_method': Order.PaymentMethod.TOROBPAY,
                })

        self.assertRedirects(response, self.checkout_url, fetch_redirect_response=False)
        mock_reserve.assert_not_called()
        mock_create.assert_not_called()
        self.assertEqual(PaymentSession.objects.count(), 0)
        self.assertNotIn('coupon_code', self.client.session)

        snapp_result = {'eligible': False, 'title_message': '', 'description': ''}
        with patch('apps.orders.views.SnappPayService.check_eligibility', return_value=snapp_result):
            with patch('apps.orders.views.TorobPayService.is_eligible', return_value=False):
                page = self.client.get(self.checkout_url)
        self.assertContains(page, 'کد تخفیف FULL1 به سقف استفاده رسیده')

    def test_fully_reserved_coupon_is_removed_before_reservation(self):
        coupon = self._make_coupon('RESERVED', usage_limit=1, used_count=0)
        CouponCode.objects.filter(pk=coupon.pk).update(reserved_count=1)
        session = self.client.session
        session['coupon_code'] = coupon.code
        session.save()

        with patch('apps.orders.coupon_accounting.create_checkout_reservation') as mock_reserve:
            with patch('apps.orders.views.TorobPayService.create_payment') as mock_create:
                response = self.client.post(self.create_url, {
                    'address_id': self.address.id,
                    'payment_method': Order.PaymentMethod.TOROBPAY,
                })

        self.assertRedirects(response, self.checkout_url, fetch_redirect_response=False)
        mock_reserve.assert_not_called()
        mock_create.assert_not_called()
        self.assertEqual(PaymentSession.objects.count(), 0)
        self.assertNotIn('coupon_code', self.client.session)

    def test_checkout_page_removes_exhausted_coupon_and_shows_full_amount(self):
        coupon = self._make_coupon('FULLPAGE', usage_limit=1, used_count=1)
        session = self.client.session
        session['coupon_code'] = coupon.code
        session.save()

        snapp_result = {'eligible': False, 'title_message': '', 'description': ''}
        with patch('apps.orders.views.SnappPayService.check_eligibility', return_value=snapp_result):
            with patch('apps.orders.views.TorobPayService.is_eligible', return_value=False):
                response = self.client.get(self.checkout_url)

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context['coupon'])
        self.assertEqual(response.context['coupon_discount'], 0)
        self.assertNotIn('coupon_code', self.client.session)
        self.assertContains(response, 'کد تخفیف FULLPAGE به سقف استفاده رسیده')

    def test_valid_coupon_is_kept_and_reservation_created(self):
        coupon = self._make_coupon('OPEN10', usage_limit=5, used_count=0)
        session = self.client.session
        session['coupon_code'] = coupon.code
        session.save()

        create_result = {
            'payment_token': 'torob-token',
            'payment_page_url': 'https://torob.example/pay',
        }
        with patch('apps.orders.views.TorobPayService.is_eligible', return_value=True):
            with patch('apps.orders.views.TorobPayService.create_payment', return_value=create_result) as mock_create:
                with patch('apps.orders.coupon_accounting.create_checkout_reservation') as mock_reserve:
                    mock_reserve.return_value.action = 'reservation_created'
                    response = self.client.post(self.create_url, {
                        'address_id': self.address.id,
                        'payment_method': Order.PaymentMethod.TOROBPAY,
                    })

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/redirect_to_gateway.html')
        ps = PaymentSession.objects.get()
        self.assertEqual(ps.coupon_id, coupon.pk)
        self.assertEqual(ps.coupon_discount, 40000)
        mock_reserve.assert_called_once_with(ps.pk, coupon.pk)
        mock_create.assert_called_once()
        self.assertIn('coupon_code', self.client.session)

    def test_torobpay_failure_redirect_includes_session_key(self):
        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-FAILPARAM',
            payment_method=Order.PaymentMethod.TOROBPAY,
            address_data={'full_name': 'Test User', 'phone_number': '09123456789'},
            items_data=[],
            total_price=200000,
            final_price=200000,
            torob_payment_token='torob-token-fail',
            status=PaymentSession.Status.PENDING,
        )

        response = self.client.get(self.callback_url, {
            'transactionId': ps.session_key,
            'state': 'CANCELED',
            'amount': '2000000',
        })

        self.assertRedirects(
            response,
            f'{self.failure_url}?session={ps.session_key}',
            fetch_redirect_response=False,
        )
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.FAILED)

    def test_failure_page_redirects_to_success_after_background_finalization(self):
        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-LATECOMPLETE',
            payment_method=Order.PaymentMethod.TOROBPAY,
            address_data={'full_name': 'Test User', 'phone_number': '09123456789'},
            items_data=[],
            total_price=200000,
            final_price=200000,
            torob_payment_token='torob-token-complete',
            status=PaymentSession.Status.COMPLETED,
        )
        order = Order.objects.create(
            user=self.user,
            order_number=ps.session_key,
            full_name='Test User',
            phone_number='09123456789',
            total_price=200000,
            final_price=200000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.TOROBPAY,
        )
        ps.order = order
        ps.save(update_fields=['order', 'updated_at'])

        response = self.client.get(self.failure_url, {'session': ps.session_key})

        self.assertRedirects(
            response,
            reverse('orders:payment_result', kwargs={'order_number': order.order_number}),
            fetch_redirect_response=False,
        )

    def test_callback_cancelled_by_user_registers_NO_order(self):
        """If user cancels on IPG or payment fails, NO order is created."""
        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-TEST1234',
            payment_method=Order.PaymentMethod.SEP,
            address_data={'full_name': 'Test User', 'phone_number': '09123456789'},
            items_data=[{
                'variant_id': self.variant.id,
                'perfume_name': 'Test Perfume',
                'size': 100,
                'quantity': 2,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=200000,
            final_price=200000,
            status=PaymentSession.Status.PENDING,
        )

        response = self.client.post(self.callback_url, {
            'ResNum': ps.session_key,
            'State': 'CanceledByUser',
            'RefNum': '',
        })
        self.assertRedirects(
            response,
            f'{self.failure_url}?session={ps.session_key}',
            fetch_redirect_response=False,
        )

        # Confirm NO Order created
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(OrderItem.objects.count(), 0)

        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.FAILED)

        # Stock untouched
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)

    @patch('apps.orders.views.SepPaymentService')
    def test_callback_successful_payment_registers_order_in_processing_status(self, mock_sep_cls):
        """Successful payment creates Order directly with 'processing' status and deducts stock."""
        mock_instance = mock_sep_cls.return_value
        mock_instance.verify_payment.return_value = {
            'success': True,
            'ref_id': 'RRN-999888',
            'payment_ref_num': 'REF-111222',
            'amount_rial': 2000000,
        }

        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-TEST5678',
            payment_method=Order.PaymentMethod.SEP,
            address_data={
                'full_name': 'Test User',
                'phone_number': '09123456789',
                'province': 'Tehran',
                'city': 'Tehran',
                'address': 'Street 1',
                'postal_code': '1234567890',
            },
            items_data=[{
                'variant_id': self.variant.id,
                'perfume_name': 'Test Perfume',
                'size': 100,
                'quantity': 2,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=200000,
            final_price=200000,
            payment_token='sep-token-123',
            status=PaymentSession.Status.PENDING,
        )

        from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot
        create_active_snapshot(ps, content=build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon=None,
        ))

        response = self.client.post(self.callback_url, {
            'ResNum': ps.session_key,
            'State': 'OK',
            'RefNum': 'REF-111222',
        })

        # Order created!
        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.first()
        self.assertEqual(order.order_number, ps.session_key)
        self.assertEqual(order.status, Order.Status.PROCESSING)  # Processing.
        self.assertEqual(order.payment_ref_num, 'REF-111222')
        self.assertEqual(order.ref_id, 'RRN-999888')

        # OrderItem created
        self.assertEqual(order.items.count(), 1)
        self.assertEqual(order.items.first().quantity, 2)

        # Stock deducted
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 8)

        # Session linked
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.COMPLETED)
        self.assertEqual(ps.order, order)

        # Redirected to success page
        self.assertRedirects(response, reverse('orders:payment_result', kwargs={'order_number': order.order_number}))

    @patch('apps.orders.views.TorobPayService')
    def test_torobpay_successful_callback_creates_order_in_processing_status(self, mock_torob_cls):
        """TorobPay successful payment creates Order directly in processing status."""
        mock_instance = mock_torob_cls.return_value
        mock_instance.get_status.return_value = {
            'status': 'SETTLE',
            'amount': 2000000,  # 200,000 toman in rials
            'transactionId': 'RP-TOROB123',
        }

        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-TOROB123',
            payment_method=Order.PaymentMethod.TOROBPAY,
            address_data={
                'full_name': 'Test User',
                'phone_number': '09123456789',
                'province': 'Tehran',
                'city': 'Tehran',
                'address': 'Street 1',
                'postal_code': '1234567890',
            },
            items_data=[{
                'variant_id': self.variant.id,
                'perfume_name': 'Test Perfume',
                'size': 100,
                'quantity': 2,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=200000,
            final_price=200000,
            torob_payment_token='torob-token-123',
            status=PaymentSession.Status.PENDING,
        )

        from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot
        create_active_snapshot(ps, content=build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon=None,
        ))

        response = self.client.get(self.callback_url, {
            'transactionId': ps.session_key,
            'state': 'OK',
            'amount': '2000000',
        })

        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.first()
        self.assertEqual(order.order_number, ps.session_key)
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.assertEqual(order.payment_method, Order.PaymentMethod.TOROBPAY)
        self.assertEqual(order.torob_transaction_id, 'RP-TOROB123')

        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.COMPLETED)
        self.assertEqual(ps.order, order)

        self.assertRedirects(response, reverse('orders:payment_result', kwargs={'order_number': order.order_number}))

    def test_order_status_choices_exclude_pending_and_paid(self):
        """Neither 'pending' nor 'paid' exists in Order.Status choices."""
        status_keys = [choice[0] for choice in Order.Status.choices]
        self.assertNotIn('pending', status_keys)
        self.assertNotIn('paid', status_keys)
        self.assertIn('processing', status_keys)
        self.assertIn('shipped', status_keys)
        self.assertIn('delivered', status_keys)
        self.assertIn('return_requested', status_keys)
        self.assertIn('cancelled', status_keys)
        self.assertIn('refunded', status_keys)

    def test_cancel_processing_order_restores_stock(self):
        """User can cancel an order in processing status, which restores stock."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-CANCEL1',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=200000,
            final_price=200000,
            status=Order.Status.PROCESSING,
        )
        OrderItem.objects.create(
            order=order,
            variant=self.variant,
            perfume_name='Test Perfume',
            size=100,
            quantity=2,
            price=100000,
        )
        self.variant.stock = 8
        self.variant.save()

        self.assertTrue(order.can_cancel)

        cancel_url = reverse('orders:cancel', kwargs={'order_number': order.order_number})
        response = self.client.post(cancel_url)
        self.assertEqual(response.status_code, 302)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 10)  # Stock restored

    def test_return_request_success(self):
        """User can submit return request with a reason for an eligible order."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET1',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )
        self.assertTrue(order.can_return)

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        reason = 'محصول دچار شکستگی شیشه در حین ارسال شده است.'
        response = self.client.post(return_url, {'return_reason': reason})

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.RETURN_REQUESTED)
        self.assertEqual(order.return_reason, reason)
        self.assertIsNotNone(order.return_requested_at)
        self.assertFalse(order.can_return)
        self.assertFalse(order.can_cancel)

    def test_return_request_without_reason_fails(self):
        """Submitting return request without reason redirects with error and leaves status unchanged."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET2',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {'return_reason': '   '})

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)
        self.assertEqual(order.return_reason, '')
        self.assertIsNone(order.return_requested_at)

    def test_return_request_on_cancelled_order_fails(self):
        """User cannot submit return request for a cancelled order."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET3',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.CANCELLED,
        )
        self.assertFalse(order.can_return)

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {'return_reason': 'علت لغو قبلی'})

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

    def test_return_request_hidden_and_blocked_when_processing(self):
        """Return request button is hidden and POST is rejected when order is processing."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-PROC',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.PROCESSING,
        )
        self.assertFalse(order.can_return)

        detail_url = reverse('orders:detail', kwargs={'order_number': order.order_number})
        detail_response = self.client.get(detail_url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertNotContains(detail_response, 'btnOpenReturnModal')
        self.assertNotContains(detail_response, 'درخواست مرجوعی')

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        post_response = self.client.post(return_url, {'return_reason': 'علت مرجوعی در حال پردازش'})
        self.assertRedirects(post_response, detail_url)

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PROCESSING)

    def test_return_request_by_another_user_returns_404(self):
        """User cannot submit return request on another user's order."""
        other_user = CustomUser.objects.create_user(
            phone_number='09999999999',
            full_name='Other User',
        )
        order = Order.objects.create(
            user=other_user,
            order_number='RP-RET4',
            full_name='Other User',
            phone_number='09999999999',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {'return_reason': 'تلاش کاربر دیگر'})
        self.assertEqual(response.status_code, 404)
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)

    def test_cancel_return_request_restores_previous_status(self):
        """User can cancel return request, reverting order to its previous status."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-CANCEL',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.RETURN_REQUESTED,
            pre_return_status=Order.Status.SHIPPED,
            return_reason='انصراف دادم',
        )
        self.assertTrue(order.can_cancel_return)

        cancel_return_url = reverse('orders:cancel_return', kwargs={'order_number': order.order_number})
        response = self.client.post(cancel_return_url)

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.SHIPPED)
        self.assertEqual(order.pre_return_status, '')
        self.assertEqual(order.return_reason, '')
        self.assertIsNone(order.return_requested_at)

    def test_cancel_return_request_on_non_return_requested_order_fails(self):
        """Cannot cancel return request if order is not in RETURN_REQUESTED status."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-INVALID',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.PROCESSING,
        )
        self.assertFalse(order.can_cancel_return)

        cancel_return_url = reverse('orders:cancel_return', kwargs={'order_number': order.order_number})
        response = self.client.post(cancel_return_url)

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PROCESSING)

    @staticmethod
    def _create_test_image(format='JPEG', size=(50, 50), color=(255, 0, 0)):
        buffer = io.BytesIO()
        image = Image.new('RGB', size, color=color)
        image.save(buffer, format=format)
        buffer.seek(0)
        return buffer.getvalue()

    def test_return_request_with_valid_image_success(self):
        """User can submit return request with a reason and a valid uploaded image."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-IMG1',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        image_data = self._create_test_image(format='JPEG')
        uploaded_image = SimpleUploadedFile(
            name='damaged_bottle.jpg',
            content=image_data,
            content_type='image/jpeg'
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        reason = 'شیشه عطر هنگام تحویل ترک خورده و نشتی دارد.'
        response = self.client.post(return_url, {
            'return_reason': reason,
            'return_image': uploaded_image,
        })

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.RETURN_REQUESTED)
        self.assertEqual(order.return_reason, reason)
        self.assertTrue(bool(order.return_image))
        # Verify safe filename is used instead of user-supplied name
        self.assertNotIn('damaged_bottle.jpg', order.return_image.name)
        self.assertTrue(order.return_image.name.startswith(f'returns/{order.order_number}/'))
        self.assertTrue(order.return_image.name.endswith('.jpg'))
        self.assertTrue(default_storage.exists(order.return_image.name))

        # Cleanup test image from disk
        order.return_image.delete(save=False)

    def test_return_request_with_oversized_image_fails(self):
        """Uploading an image larger than 5MB fails validation and does not update order."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-OVERSIZE',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        # 5MB + 1024 bytes
        large_content = b'0' * (5 * 1024 * 1024 + 1024)
        uploaded_image = SimpleUploadedFile(
            name='large.jpg',
            content=large_content,
            content_type='image/jpeg'
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {
            'return_reason': 'محصول مغایرت دارد و حجم عکس زیاد است.',
            'return_image': uploaded_image,
        })

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)
        self.assertFalse(bool(order.return_image))

    def test_return_request_with_disallowed_extension_fails(self):
        """Uploading an executable/disallowed extension fails validation."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-EXT',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        uploaded_file = SimpleUploadedFile(
            name='malicious.php',
            content=b'<?php phpinfo(); ?>',
            content_type='application/x-php'
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {
            'return_reason': 'تست آپلود غیرمجاز با فایل نامعتبر',
            'return_image': uploaded_file,
        })

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)
        self.assertFalse(bool(order.return_image))

    def test_return_request_with_fake_image_fails_pillow_check(self):
        """Uploading a non-image file renamed with .jpg extension fails deep validation."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-FAKE',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        fake_image = SimpleUploadedFile(
            name='not_an_image.jpg',
            content=b'<script>alert("xss")</script>',
            content_type='image/jpeg'
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        response = self.client.post(return_url, {
            'return_reason': 'تست تصویر جعلی با کد مخرب درون هدر',
            'return_image': fake_image,
        })

        self.assertRedirects(response, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)
        self.assertFalse(bool(order.return_image))

    def test_cancel_return_request_cleans_up_uploaded_image(self):
        """Cancelling return request deletes the uploaded image from disk storage."""
        order = Order.objects.create(
            user=self.user,
            order_number='RP-RET-CLEAN',
            full_name='Test User',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.DELIVERED,
        )

        image_data = self._create_test_image(format='PNG')
        uploaded_image = SimpleUploadedFile(
            name='item_photo.png',
            content=image_data,
            content_type='image/png'
        )

        return_url = reverse('orders:request_return', kwargs={'order_number': order.order_number})
        self.client.post(return_url, {
            'return_reason': 'کالای ارسالی با فاکتور مطابقت ندارد.',
            'return_image': uploaded_image,
        })

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.RETURN_REQUESTED)
        self.assertTrue(bool(order.return_image))
        image_path = order.return_image.name
        self.assertTrue(default_storage.exists(image_path))

        # Now cancel the return request
        cancel_url = reverse('orders:cancel_return', kwargs={'order_number': order.order_number})
        cancel_res = self.client.post(cancel_url)
        self.assertRedirects(cancel_res, reverse('orders:detail', kwargs={'order_number': order.order_number}))

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.DELIVERED)
        self.assertFalse(bool(order.return_image))
        # Verify file is deleted from disk
        self.assertFalse(default_storage.exists(image_path))


@override_settings(SECURE_SSL_REDIRECT=False)
class DirectPaymentTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09123456789',
            full_name='محمد رضایی',
            email='mohammad@example.com'
        )
        self.other_user = CustomUser.objects.create_user(
            phone_number='09987654321',
            full_name='علی احمدی',
            email='ali@example.com'
        )
        self.admin_user = CustomUser.objects.create_superuser(
            phone_number='09000000000',
            full_name='مدیر سیستم',
            password='admin_password_123'
        )
        self.client.force_login(self.user)

    def test_pay_page_requires_login(self):
        """ورود به صفحه /pay بدون لاگین به صفحه ورود هدایت می‌شود"""
        self.client.logout()
        response = self.client.get('/pay/')
        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response.url)

    def test_pay_page_renders_for_logged_in_user(self):
        """کاربر لاگین کرده به صفحه پرداخت دسترسی دارد و اطلاعات وی نمایش داده می‌شود"""
        self.client.force_login(self.user)
        response = self.client.get('/pay/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/pay.html')
        self.assertContains(response, 'محمد رضایی')
        self.assertContains(response, 'درگاه بانکی سپ')
        self.assertContains(response, 'پرداخت اعتباری ترب‌پی')

    @patch('apps.orders.views.SepPaymentService.request_payment')
    def test_pay_submission_with_sep(self, mock_request_payment):
        """ارسال فرم با درگاه سپ، رکورد پرداخت در وضعیت PENDING می‌سازد و به درگاه هدایت می‌کند"""
        mock_request_payment.return_value = {
            'success': True,
            'token': 'mock_sep_token_999',
            'url': 'https://sep.shaparak.ir/OnlinePG/OnlinePG'
        }
        self.client.force_login(self.user)
        response = self.client.post('/pay/', {
            'amount': '۵۰,۰۰۰',  # Persian input with a comma.
            'payment_method': 'sep',
            'description': 'بابت تست درگاه سپ'
        })
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/redirect_to_gateway.html')

        payment = DirectPayment.objects.filter(user=self.user).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.amount, 50000)
        self.assertEqual(payment.payment_method, 'sep')
        self.assertEqual(payment.description, 'بابت تست درگاه سپ')
        self.assertEqual(payment.status, DirectPayment.Status.PENDING)
        self.assertEqual(payment.payment_token, 'mock_sep_token_999')

    @patch('apps.orders.views.TorobPayService.create_direct_payment')
    def test_pay_submission_with_torobpay(self, mock_torob_payment):
        """ارسال فرم با ترب‌پی، رکورد پرداخت را ساخته و به درگاه ترب هدایت می‌کند"""
        mock_torob_payment.return_value = {
            'payment_token': 'mock_torob_token_888',
            'payment_page_url': 'https://cpg.torobpay.com/pay/888'
        }
        self.client.force_login(self.user)
        response = self.client.post('/pay/', {
            'amount': '150000',
            'payment_method': 'torobpay',
            'description': 'خرید اقساطی ترب'
        })
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/redirect_to_gateway.html')

        payment = DirectPayment.objects.filter(user=self.user).first()
        self.assertIsNotNone(payment)
        self.assertEqual(payment.amount, 150000)
        self.assertEqual(payment.payment_method, 'torobpay')
        self.assertEqual(payment.torob_payment_token, 'mock_torob_token_888')

    @patch('apps.orders.views.SepPaymentService.verify_payment')
    def test_sep_callback_successful(self, mock_verify):
        """کال‌بک موفق سپ، پرداخت را تکمیل کرده و به صفحه نتیجه هدایت می‌کند"""
        mock_verify.return_value = {
            'success': True,
            'ref_id': 'RRN-998877',
            'payment_ref_num': 'REF-112233'
        }
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            payment_method='sep',
            status=DirectPayment.Status.PENDING
        )

        response = self.client.post('/pay/callback/', {
            'ResNum': payment.tracking_number,
            'State': 'OK',
            'RefNum': 'REF-112233',
            'TerminalId': settings.SEP_TERMINAL_ID,
            'CID': '603799******1234'
        })
        self.assertRedirects(response, f'/pay/result/{payment.tracking_number}/')

        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.COMPLETED)
        self.assertEqual(payment.ref_id, 'RRN-998877')
        self.assertEqual(payment.payment_ref_num, 'REF-112233')
        self.assertEqual(payment.card_number, '603799******1234')
        self.assertIsNotNone(payment.paid_at)

    def test_sep_callback_failed(self):
        """کال‌بک ناموفق سپ، وضعیت پرداخت را FAILED قرار می‌دهد"""
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            payment_method='sep',
            status=DirectPayment.Status.PENDING
        )
        response = self.client.post('/pay/callback/', {
            'ResNum': payment.tracking_number,
            'State': 'CanceledByUser',
            'RefNum': ''
        })
        self.assertRedirects(response, f'/pay/result/{payment.tracking_number}/')
        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.FAILED)

    @patch('apps.orders.views.TorobPayService.get_status')
    def test_torobpay_callback_successful(self, mock_get_status):
        """کال‌بک ترب‌پی در صورت تأیید تسویه، پرداخت را موفق ثبت می‌کند"""
        mock_get_status.return_value = {
            'status': 'SETTLE',
            'amount': 500000,  # Rials.
            'transactionId': 'TX-TOROB-777'
        }
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,  # Tomans.
            payment_method='torobpay',
            torob_payment_token='token_torob_test',
            status=DirectPayment.Status.PENDING
        )

        response = self.client.get(f'/pay/callback/?transactionId={payment.tracking_number}&state=OK&amount=500000')
        self.assertRedirects(response, f'/pay/result/{payment.tracking_number}/')

        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.COMPLETED)
        self.assertEqual(payment.ref_id, 'TX-TOROB-777')
        self.assertIsNotNone(payment.paid_at)

    @override_settings(PAYMENT_CALLBACK_RETRY_DELAYS=(0.01,))
    @patch('apps.orders.views.TorobPayService.get_status')
    def test_torobpay_callback_retries_transient_timeout_and_completes(self, mock_get_status):
        from apps.orders.torobpay import TorobPayTimeoutError

        mock_get_status.side_effect = [
            TorobPayTimeoutError('Read timed out'),
            {
                'status': 'SETTLE',
                'amount': 500000,
                'transactionId': 'TX-RETRY-SUCCESS-123',
            },
        ]
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            payment_method='torobpay',
            torob_payment_token='token_timeout_test',
            status=DirectPayment.Status.PENDING,
        )

        response = self.client.get(
            f'/pay/callback/?transactionId={payment.tracking_number}&state=OK&amount=500000'
        )
        self.assertRedirects(response, f'/pay/result/{payment.tracking_number}/')

        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.COMPLETED)
        self.assertEqual(payment.ref_id, 'TX-RETRY-SUCCESS-123')
        self.assertIsNotNone(payment.paid_at)
        self.assertEqual(mock_get_status.call_count, 2)

    def test_pending_direct_payment_result_is_terminal_ui_and_does_not_query_provider(self):
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            payment_method='torobpay',
            torob_payment_token='tok-pending-result',
            status=DirectPayment.Status.PENDING,
        )

        with patch('apps.orders.views.TorobPayService.get_status') as mock_status:
            res = self.client.get(
                reverse('pay_result', kwargs={'tracking_number': payment.tracking_number})
            )

        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'پرداخت ناموفق')
        self.assertNotContains(res, 'در حال بررسی وضعیت پرداخت')
        mock_status.assert_not_called()
        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.PENDING)

    def test_direct_payment_result_permissions(self):
        """کاربر مالک می‌تواند رسید پرداخت را ببیند، اما کاربر دیگر به خانه هدایت می‌شود"""
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            status=DirectPayment.Status.COMPLETED,
            ref_id='12345678'
        )

        self.client.force_login(self.user)
        response = self.client.get(f'/pay/result/{payment.tracking_number}/')
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/pay_result.html')
        self.assertContains(response, 'پرداخت با موفقیت انجام شد')
        self.assertContains(response, payment.tracking_number)

        self.client.logout()
        grant = PaymentResultGrant.issue_for_direct_payment(payment)
        session = self.client.session
        session['payment_result_grants'] = [grant.token]
        session.save()
        response_session = self.client.get(f'/pay/result/{payment.tracking_number}/')
        self.assertEqual(response_session.status_code, 200)
        self.assertTemplateUsed(response_session, 'orders/pay_result_limited.html')
        self.assertContains(response_session, payment.tracking_number)

        self.client.session.flush()
        response_anon = self.client.get(f'/pay/result/{payment.tracking_number}/')
        self.assertEqual(response_anon.status_code, 302)
        self.assertIn('/accounts/login/', response_anon.url)

        self.client.force_login(self.other_user)
        response_other = self.client.get(f'/pay/result/{payment.tracking_number}/')
        self.assertEqual(response_other.status_code, 302)
        self.assertEqual(response_other.url, '/')

    def test_admin_displays_direct_payments(self):
        """پرداخت‌ها در پنل ادمین ثبت و با فیلدها و بج وضعیت نمایش داده می‌شوند"""
        payment = DirectPayment.objects.create(
            user=self.user,
            amount=75000,
            payment_method='sep',
            status=DirectPayment.Status.COMPLETED,
            ref_id='ADMIN-REF-123',
            description='توضیحات تست در ادمین'
        )

        self.client.force_login(self.admin_user)
        admin_list_url = reverse('admin:orders_directpayment_changelist')
        response = self.client.get(admin_list_url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, payment.tracking_number)
        self.assertContains(response, '75,000 تومان')
        self.assertContains(response, 'موفق')

        admin_detail_url = reverse('admin:orders_directpayment_change', args=[payment.pk])
        detail_response = self.client.get(admin_detail_url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, 'توضیحات تست در ادمین')
        self.assertContains(detail_response, 'ADMIN-REF-123')


class SnappPayServiceTests(TestCase):
    def test_format_snapppay_mobile_normalizes_valid_iranian_numbers(self):
        from apps.orders.snapppay import SnappPayError, format_snapppay_mobile

        self.assertEqual(format_snapppay_mobile('09123456789'), '+989123456789')
        self.assertEqual(format_snapppay_mobile('۰۹۱۲۳۴۵۶۷۸۹'), '+989123456789')
        self.assertEqual(format_snapppay_mobile('989123456789'), '+989123456789')
        self.assertEqual(format_snapppay_mobile('+989123456789'), '+989123456789')
        with self.assertRaises(SnappPayError):
            format_snapppay_mobile('12345')

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    @patch('apps.orders.snapppay.requests.post')
    def test_oauth_token_uses_basic_auth_form_encoded_and_does_not_cache(self, mock_post):
        from django.core.cache import cache
        from apps.orders.snapppay import SnappPayService

        cache.clear()
        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.side_effect = [
            {'access_token': 'jwt-1', 'expires_in': 3600},
            {'access_token': 'jwt-2', 'expires_in': 3600},
        ]

        service = SnappPayService()
        self.assertEqual(service._access_token(), 'jwt-1')
        self.assertEqual(service._access_token(), 'jwt-2')
        self.assertEqual(mock_post.call_count, 2)

        call_kwargs = mock_post.call_args.kwargs
        self.assertEqual(call_kwargs['auth'], ('cid', 'csec'))
        self.assertEqual(
            call_kwargs['data'],
            {
                'grant_type': 'password',
                'scope': 'online-merchant',
                'username': 'usr',
                'password': 'pwd',
            },
        )
        self.assertNotIn('json', call_kwargs)

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
        SNAPPPAY_PAYMENT_METHOD_TYPES='',
    )
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_check_eligibility_returns_dynamic_title_and_description(self, mock_post, mock_request):
        from django.core.cache import cache
        from apps.orders.snapppay import SnappPayService

        cache.clear()
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-abc'}
        mock_request.return_value.ok = True
        mock_request.return_value.status_code = 200
        mock_request.return_value.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': 'پرداخت ۴ قسطه و اعتباری اسنپ‌پی',
                'description': 'قسط اول ۲۵۰,۰۰۰ تومان',
            },
        }

        res = SnappPayService().check_eligibility(100000)
        self.assertTrue(res['eligible'])
        self.assertEqual(res['title_message'], 'پرداخت ۴ قسطه و اعتباری اسنپ‌پی')
        self.assertEqual(res['description'], 'قسط اول ۲۵۰,۰۰۰ تومان')
        self.assertEqual(mock_request.call_args.kwargs['params'], {'amount': 1000000})

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
        SNAPPPAY_PAYMENT_METHOD_TYPES='',
    )
    @patch('apps.orders.snapppay.time.sleep')
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_check_eligibility_caches_by_amount_retries_429_and_uses_stale_fallback(
        self, mock_post, mock_request, mock_sleep
    ):
        from unittest.mock import MagicMock
        from django.core.cache import cache
        from apps.orders.snapppay import SnappPayService

        cache.clear()
        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-elig'}

        resp_429 = MagicMock(status_code=429, ok=False, headers={'Retry-After': '1'})
        resp_429.json.side_effect = ValueError('rate limited')

        resp_ok_100k = MagicMock(status_code=200, ok=True, headers={})
        resp_ok_100k.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': '۴ قسط ۱۰۰ هزار تومان',
                'description': 'قسط اول ۲۵ هزار تومان',
            },
        }

        resp_ok_120k = MagicMock(status_code=200, ok=True, headers={})
        resp_ok_120k.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': '۴ قسط ۱۲۰ هزار تومان',
                'description': 'قسط اول ۳۰ هزار تومان',
            },
        }

        resp_ok_150k = MagicMock(status_code=200, ok=True, headers={})
        resp_ok_150k.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': '۴ قسط ۱۵۰ هزار تومان',
                'description': 'قسط اول ۳۷.۵ هزار تومان',
            },
        }

        service = SnappPayService()

        # 1) Initial 429 on /eligible retries once using the same JWT token and succeeds
        mock_request.side_effect = [resp_429, resp_ok_100k]
        res1 = service.check_eligibility(100000)
        self.assertTrue(res1['eligible'])
        self.assertEqual(res1['title_message'], '۴ قسط ۱۰۰ هزار تومان')
        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(mock_request.call_count, 2)
        mock_sleep.assert_called_with(1.0)

        # 2) Repeated check for the same amount hits fresh cache (0 extra SnappPay HTTP calls)
        res2 = service.check_eligibility(100000)
        self.assertEqual(res2, res1)
        self.assertEqual(mock_post.call_count, 1)
        self.assertEqual(mock_request.call_count, 2)

        # 3) Different amount bypasses cache and calls SnappPay fresh
        mock_request.side_effect = [resp_ok_120k]
        res_120k = service.check_eligibility(120000)
        self.assertEqual(res_120k['title_message'], '۴ قسط ۱۲۰ هزار تومان')
        self.assertEqual(mock_request.call_count, 3)

        # 4) After fresh cache expires, persistent 429 falls back to stale cache for the same amount
        fresh_key, _, _ = service._eligibility_cache_keys(100000 * 10)
        cache.delete(fresh_key)
        mock_request.side_effect = [resp_429, resp_429, resp_429]
        res_stale = service.check_eligibility(100000)
        self.assertEqual(res_stale, res1)

        # 5) Persistent 429 on an uncached amount returns ineligible and does NOT poison cache
        mock_request.side_effect = [resp_429, resp_429, resp_429]
        res_uncached_429 = service.check_eligibility(150000)
        self.assertFalse(res_uncached_429['eligible'])

        mock_request.side_effect = [resp_ok_150k]
        res_recovered = service.check_eligibility(150000)
        self.assertTrue(res_recovered['eligible'])
        self.assertEqual(res_recovered['title_message'], '۴ قسط ۱۵۰ هزار تومان')

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    def test_verify_and_settle_state_machine_sections_11_12(self):
        from apps.orders.snapppay import SnappPayError, SnappPayService, SnappPayTimeoutError

        service = SnappPayService()

        # Case 1: verify times out -> status says VERIFY -> settle succeeds
        with patch.object(service, 'get_status', side_effect=[
            {'status': 'PENDING', 'amount': 2000000, 'transactionId': 'SP12345678'},
            {'status': 'VERIFY', 'amount': 2000000, 'transactionId': 'SP12345678'},
        ]) as mock_status, patch.object(
            service, 'verify', side_effect=SnappPayTimeoutError('timeout')
        ) as mock_verify, patch.object(
            service, 'settle', return_value={'transactionId': 'SP12345678'}
        ) as mock_settle:
            tx = service.verify_and_settle_transaction(
                payment_token='tok-1',
                expected_transaction_id='SP12345678',
                expected_amount_toman=200000,
            )
            self.assertEqual(tx, 'SP12345678')
            self.assertEqual(mock_verify.call_count, 1)
            self.assertEqual(mock_settle.call_count, 1)
            self.assertEqual(mock_status.call_count, 2)

        # Case 2: verify times out -> status PENDING -> retry verify -> settle fails -> status SETTLE
        with patch.object(service, 'get_status', side_effect=[
            {'status': 'PENDING', 'amount': 2000000, 'transactionId': 'SP12345678'},
            {'status': 'PENDING', 'amount': 2000000, 'transactionId': 'SP12345678'},
            {'status': 'SETTLE', 'amount': 2000000, 'transactionId': 'SP12345678'},
        ]), patch.object(
            service, 'verify', side_effect=[SnappPayTimeoutError('timeout'), {'transactionId': 'SP12345678'}]
        ) as mock_verify, patch.object(
            service, 'settle', side_effect=SnappPayError('settle failed')
        ):
            tx = service.verify_and_settle_transaction(
                payment_token='tok-1',
                expected_transaction_id='SP12345678',
                expected_amount_toman=200000,
            )
            self.assertEqual(tx, 'SP12345678')
            self.assertEqual(mock_verify.call_count, 2)

        # Case 3: amount mismatch in status raises SnappPayError
        with patch.object(service, 'get_status', return_value={
            'status': 'SETTLE', 'amount': 1000, 'transactionId': 'SP12345678'
        }):
            with self.assertRaises(SnappPayError):
                service.verify_and_settle_transaction(
                    payment_token='tok-1',
                    expected_transaction_id='SP12345678',
                    expected_amount_toman=200000,
                )

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
        SNAPPPAY_FORCED_PAYMENT_METHOD_TYPES='',
    )
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_create_payment_payload_matches_spec_and_rejects_http_redirect(self, mock_post, mock_request):
        from types import SimpleNamespace
        from apps.orders.snapppay import SnappPayError, SnappPayService

        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-abc'}
        mock_request.return_value.ok = True
        mock_request.return_value.status_code = 200
        mock_request.return_value.json.return_value = {
            'successful': True,
            'response': {
                'paymentToken': 'snapp-tok-999',
                'paymentPageUrl': 'https://checkout.snapppay.example/p/999',
            },
        }

        perfume = Perfume.objects.create(name='عطر', slug='atr-spec', brand='B', description='D')
        variant = PerfumeVariant.objects.create(
            perfume=perfume, size=50, price=100000, discount_percent=10, stock=5, sku='sku-spec'
        )
        # 2 * 100,000 = 200,000 gross toman; item discount = 20,000 -> net item
        # amount 180,000. Product discounts are embedded in cart item amounts, so
        # SnappPay's discountAmount is reserved for the coupon only (15,000).
        # cart total = 180,000 + 50,000 shipping = 230,000 toman = 2,300,000 rial
        # final = 230,000 - 15,000 = 215,000 toman = 2,150,000 rial
        ps = SimpleNamespace(
            pk=42,
            user=SimpleNamespace(phone_number='09123456789'),
            phone_number='09123456789',
            total_price=200000,
            discount_amount=20000,
            coupon_discount=15000,
            shipping_cost=50000,
            final_price=215000,
            snapppay_transaction_id='SP98765432',
        )
        items = [{'variant': variant, 'quantity': 2}]

        service = SnappPayService()
        res = service.create_payment(
            payment_session=ps,
            items=items,
            return_url='https://rayhaperfume.ir/orders/payment/callback/',
        )
        self.assertEqual(res['payment_token'], 'snapp-tok-999')

        payload = mock_request.call_args.kwargs['json']
        self.assertEqual(payload['amount'], 2150000)
        self.assertEqual(payload['discountAmount'], 150000)
        self.assertEqual(payload['externalSourceAmount'], 0)
        self.assertEqual(payload['mobile'], '+989123456789')
        self.assertEqual(payload['transactionId'], 'SP98765432')
        self.assertNotIn('forcedPaymentMethodTypes', payload)
        cart = payload['cartList'][0]
        self.assertEqual(cart['cartId'], 42)
        self.assertEqual(cart['shippingAmount'], 500000)
        self.assertEqual(cart['totalAmount'], 2300000)
        self.assertEqual(cart['totalAmount'] - payload['discountAmount'], payload['amount'])
        self.assertEqual(cart['cartItems'][0]['id'], variant.pk)
        self.assertEqual(cart['cartItems'][0]['commissionType'], 100)
        # Net unit price after the 10% product discount: 90,000 toman = 900,000 rial
        self.assertEqual(cart['cartItems'][0]['amount'], 900000)
        self.assertEqual(cart['cartItems'][0]['count'], 2)

        # Reject non-HTTPS paymentPageUrl (open redirect / insecure scheme protection)
        mock_request.return_value.json.return_value = {
            'successful': True,
            'response': {'paymentToken': 'tok', 'paymentPageUrl': 'http://insecure.example/pay'},
        }
        with self.assertRaises(SnappPayError):
            service.create_payment(
                payment_session=ps,
                items=items,
                return_url='https://rayhaperfume.ir/orders/payment/callback/',
            )

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_update_payload_includes_mobile_and_parses_error_codes(self, mock_post, mock_request):
        from apps.orders.snapppay import SnappPayError, SnappPayService

        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-abc'}
        mock_request.return_value.ok = True
        mock_request.return_value.status_code = 200
        mock_request.return_value.json.return_value = {
            'successful': True,
            'response': {'transactionId': 'SP98765432'},
        }

        service = SnappPayService()
        res = service.update(
            payment_token='snapp-tok-999',
            amount_toman=250000,
            discount_amount_toman=10000,
            cart_id=42,
            items=[{'id': 5, 'name': 'عطر (50ml)', 'quantity': 2, 'price': 100000}],
            shipping_cost_toman=60000,
            mobile='09123456789',
        )
        self.assertEqual(res['transactionId'], 'SP98765432')
        payload = mock_request.call_args.kwargs['json']
        self.assertEqual(payload['mobile'], '+989123456789')
        self.assertEqual(payload['amount'], 2500000)
        self.assertEqual(payload['discountAmount'], 100000)
        self.assertEqual(payload['paymentToken'], 'snapp-tok-999')

        with self.assertRaises(SnappPayError):
            service.update(
                payment_token='snapp-tok-999',
                amount_toman=250000,
                discount_amount_toman=10000,
                cart_id=42,
                items=[{'id': 5, 'name': 'عطر (50ml)', 'quantity': 2, 'price': 100000}],
                shipping_cost_toman=60000,
                mobile='',
            )

        # Error code metadata (e.g. 1078 SnappPay voucher) is preserved on SnappPayError
        mock_request.return_value.ok = False
        mock_request.return_value.status_code = 400
        mock_request.return_value.json.return_value = {
            'successful': False,
            'errorData': {'errorCode': 1078, 'message': 'voucher used'},
        }
        with self.assertRaises(SnappPayError) as ctx:
            service.update(
                payment_token='snapp-tok-999',
                amount_toman=250000,
                discount_amount_toman=10000,
                cart_id=42,
                items=[{'id': 5, 'name': 'عطر (50ml)', 'quantity': 2, 'price': 100000}],
                shipping_cost_toman=60000,
                mobile='09123456789',
            )
        self.assertEqual(ctx.exception.error_code, 1078)
        self.assertEqual(ctx.exception.status_code, 400)

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    @patch('apps.orders.snapppay.time.sleep')
    def test_cancel_transaction_recovers_from_1011_verify_and_1053_ongoing(self, mock_sleep):
        from apps.orders.snapppay import SnappPayError, SnappPayService

        service = SnappPayService()

        # Case 1: 1011 when transaction is still VERIFY -> settle then cancel
        with patch.object(
            service,
            'cancel',
            side_effect=[SnappPayError('invalid status', status_code=400, error_code=1011), {'transactionId': 'SP1'}],
        ) as mock_cancel, patch.object(
            service, 'get_status', return_value={'status': 'VERIFY', 'amount': 100000, 'transactionId': 'SP1'}
        ), patch.object(
            service, 'settle', return_value={'transactionId': 'SP1'}
        ) as mock_settle:
            service.cancel_transaction('tok-verify')
            mock_settle.assert_called_once_with('tok-verify')
            self.assertEqual(mock_cancel.call_count, 2)

        # Case 2: 429 / 1053 lock -> sleeps briefly, checks status (SETTLE), retries cancel
        with patch.object(
            service,
            'cancel',
            side_effect=[SnappPayError('ongoing', status_code=429, error_code=1053), {'transactionId': 'SP2'}],
        ) as mock_cancel, patch.object(
            service, 'get_status', return_value={'status': 'SETTLE', 'amount': 100000, 'transactionId': 'SP2'}
        ):
            service.cancel_transaction('tok-lock')
            mock_sleep.assert_called_once_with(service.ONGOING_RETRY_DELAY)
            self.assertEqual(mock_cancel.call_count, 2)

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    @patch('apps.orders.snapppay.time.sleep')
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_request_retries_429_invalid_json_and_verify_falls_back_on_status_429(
        self, mock_post, mock_request, mock_sleep
    ):
        from unittest.mock import MagicMock
        from apps.orders.snapppay import SnappPayRateLimitError, SnappPayService, SnappPayTimeoutError

        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-scoped'}

        resp_429_html = MagicMock(status_code=429, ok=False, headers={'Retry-After': '1'})
        resp_429_html.json.side_effect = ValueError('Expecting value')

        resp_status_ok = MagicMock(status_code=200, ok=True, headers={})
        resp_status_ok.json.return_value = {
            'successful': True,
            'response': {'transactionId': 'SP1', 'status': 'PENDING', 'amount': 1000000},
        }

        # 1) Transient 429 invalid JSON on /status recovers on retry
        mock_request.side_effect = [resp_429_html, resp_status_ok]
        service = SnappPayService()
        res = service.get_status('tok-1')
        self.assertEqual(res['status'], 'PENDING')
        mock_sleep.assert_called_with(1.0)

        # 2) Persistent 429 invalid JSON raises SnappPayRateLimitError (a SnappPayTimeoutError subclass)
        mock_request.side_effect = [resp_429_html, resp_429_html, resp_429_html]
        with self.assertRaises(SnappPayRateLimitError) as ctx:
            service.get_status('tok-1')
        self.assertIsInstance(ctx.exception, SnappPayTimeoutError)
        self.assertEqual(ctx.exception.status_code, 429)

        # 3) If initial /status stays 429 in verify_and_settle_transaction, it falls back
        #    directly to verify -> settle and reuses the scoped JWT token within the flow.
        mock_post.reset_mock()
        resp_verify_ok = MagicMock(status_code=200, ok=True, headers={})
        resp_verify_ok.json.return_value = {'successful': True, 'response': {'transactionId': 'SP1'}}
        resp_settle_ok = MagicMock(status_code=200, ok=True, headers={})
        resp_settle_ok.json.return_value = {'successful': True, 'response': {'transactionId': 'SP1'}}

        mock_request.side_effect = [
            resp_429_html, resp_429_html, resp_429_html,
            resp_verify_ok,
            resp_settle_ok,
        ]
        tx_id = service.verify_and_settle_transaction(
            payment_token='tok-1',
            expected_transaction_id='SP1',
            expected_amount_toman=100000,
        )
        self.assertEqual(tx_id, 'SP1')
        self.assertEqual(mock_post.call_count, 1)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    TOROBPAY_CLIENT_ID='',
    TOROBPAY_CLIENT_SECRET='',
    TOROBPAY_USERNAME='',
    TOROBPAY_PASSWORD='',
    SNAPPPAY_BASE_URL='',
    SNAPPPAY_CLIENT_ID='',
    SNAPPPAY_CLIENT_SECRET='',
    SNAPPPAY_USERNAME='',
    SNAPPPAY_PASSWORD='',
    SNAPPPAY_MOCK_MODE=False,
)
class SnappPayOrderAndAdminTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09123456789',
            full_name='کاربر تست',
            email='snappuser@example.com',
        )
        self.other_user = CustomUser.objects.create_user(
            phone_number='09987654321',
            full_name='کاربر دیگر',
        )
        self.admin_user = CustomUser.objects.create_superuser(
            phone_number='09000000000',
            full_name='مدیر',
            password='admin_password_123',
        )
        self.address = UserAddress.objects.create(
            user=self.user,
            title='خانه',
            full_name='کاربر تست',
            phone_number='09123456789',
            province='تهران',
            city='تهران',
            address='خیابان اول',
            postal_code='1234567890',
        )
        self.perfume = Perfume.objects.create(
            name='عطر تست اسنپ',
            slug='test-snapp-perfume',
            brand='Test Brand',
            description='Test',
        )
        self.variant1 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=100000,
            stock=10,
            sku='snapp-sku-50',
        )
        self.variant2 = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=200000,
            stock=10,
            sku='snapp-sku-100',
        )
        self.client.force_login(self.user)
        session = self.client.session
        session['cart'] = {
            str(self.variant1.id): {'quantity': 2, 'price': 100000},
        }
        session.save()

    @patch('apps.orders.views.TorobPayService.is_eligible', return_value=False)
    @patch('apps.orders.views.SnappPayService.check_eligibility')
    def test_checkout_renders_and_hides_snapppay_based_on_eligible(self, mock_eligible, _mock_torob):
        mock_eligible.return_value = {
            'eligible': True,
            'title_message': 'پرداخت قسطی اسنپ‌پی داینامیک',
            'description': '۴ قسط ماهانه بدون کارمزد',
        }
        response = self.client.get(reverse('orders:checkout'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'پرداخت قسطی اسنپ‌پی داینامیک')
        self.assertContains(response, '۴ قسط ماهانه بدون کارمزد')
        self.assertContains(response, 'value="snapppay"')

        mock_eligible.return_value = {'eligible': False, 'title_message': '', 'description': ''}
        response_hidden = self.client.get(reverse('orders:checkout'))
        self.assertNotContains(response_hidden, 'value="snapppay"')

    @patch('apps.orders.views.SnappPayService.is_eligible', return_value=False)
    def test_create_order_rejects_snapppay_when_ineligible(self, _mock_eligible):
        response = self.client.post(reverse('orders:create'), {
            'address_id': self.address.id,
            'payment_method': 'snapppay',
        })
        self.assertRedirects(response, reverse('orders:checkout'))
        self.assertEqual(PaymentSession.objects.count(), 0)
        self.assertEqual(Order.objects.count(), 0)

    @patch('apps.orders.views.SnappPayService.is_eligible', return_value=True)
    @patch('apps.orders.views.SnappPayService.create_payment')
    def test_create_order_snapppay_and_callback_creates_order(self, mock_create, _mock_eligible):
        mock_create.return_value = {
            'payment_token': 'snapp-pay-tok-123',
            'payment_page_url': 'https://checkout.snapppay.example/pay/123',
        }
        response = self.client.post(reverse('orders:create'), {
            'address_id': self.address.id,
            'payment_method': 'snapppay',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/redirect_to_gateway.html')
        self.assertContains(response, 'https://checkout.snapppay.example/pay/123')

        ps = PaymentSession.objects.get()
        self.assertEqual(ps.payment_method, Order.PaymentMethod.SNAPPPAY)
        self.assertEqual(ps.snapppay_payment_token, 'snapp-pay-tok-123')
        self.assertTrue(ps.snapppay_transaction_id.startswith('SP'))
        self.assertEqual(len(ps.snapppay_transaction_id), 10)
        self.assertEqual(Order.objects.count(), 0)

        class _Tx(str):
            def __new__(cls, value, amount_rial):
                obj = str.__new__(cls, value)
                obj.amount_rial = amount_rial
                obj.status = 'SETTLE'
                obj.transactionId = value
                return obj
        with patch('apps.orders.views.SnappPayService.verify_and_settle_transaction', return_value=_Tx(ps.snapppay_transaction_id, ps.final_price * 10)), patch(
            'apps.orders.views.SnappPayService.get_status',
            return_value={'status': 'SETTLE', 'amount': ps.final_price * 10, 'transactionId': ps.snapppay_transaction_id},
        ):
            cb_res = self.client.post(reverse('orders:payment_callback'), {
                'transactionId': ps.snapppay_transaction_id,
                'state': 'OK',
                'amount': str(ps.final_price * 10),
            })

        self.assertEqual(Order.objects.count(), 1)
        order = Order.objects.get()
        self.assertRedirects(cb_res, reverse('orders:payment_result', kwargs={'order_number': order.order_number}))
        self.assertEqual(order.payment_method, Order.PaymentMethod.SNAPPPAY)
        self.assertEqual(order.snapppay_transaction_id, ps.snapppay_transaction_id)
        self.assertEqual(order.snapppay_cart_id, ps.pk)
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.variant1.refresh_from_db()
        self.assertEqual(self.variant1.stock, 8)

    @override_settings(PAYMENT_CALLBACK_RETRY_DELAYS=(0.01,))
    def test_snapppay_callback_mismatch_fails_and_timeout_has_no_recheck_ui(self):
        from apps.orders.snapppay import SnappPayTimeoutError
        from django.core.management import call_command
        from io import StringIO

        ps = PaymentSession.objects.create(
            user=self.user,
            session_key='RP-SNAPPTEST1',
            payment_method=Order.PaymentMethod.SNAPPPAY,
            address_data={
                'full_name': 'کاربر تست',
                'phone_number': '09123456789',
                'province': 'تهران',
                'city': 'تهران',
                'address': 'آدرس',
                'postal_code': '1234567890',
            },
            items_data=[{
                'variant_id': self.variant1.id,
                'perfume_name': 'عطر',
                'size': 50,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=100000,
            final_price=100000,
            snapppay_payment_token='tok-timeout',
            snapppay_transaction_id='SPAAAA1111',
            status=PaymentSession.Status.PENDING,
        )

        from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot

        create_active_snapshot(ps, content=build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon=None,
        ))

        # Amount tampering is a definitive failure.
        bad_res = self.client.post(reverse('orders:payment_callback'), {
            'transactionId': 'SPAAAA1111',
            'state': 'OK',
            'amount': '100',
        })
        self.assertRedirects(
            bad_res,
            f"{reverse('orders:payment_failure')}?session={ps.session_key}",
        )
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.FAILED)

        # A transient timeout shows the normal failed page with no recheck controls.
        ps.status = PaymentSession.Status.PENDING
        ps.save(update_fields=['status'])
        with patch(
            'apps.orders.views.SnappPayService.verify_and_settle_transaction',
            side_effect=SnappPayTimeoutError('timed out'),
        ):
            t_res = self.client.post(reverse('orders:payment_callback'), {
                'transactionId': 'SPAAAA1111',
                'state': 'OK',
                'amount': '1000000',
            })
        self.assertRedirects(
            t_res,
            f"{reverse('orders:payment_failure')}?session={ps.session_key}",
        )
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)

        failure_page = self.client.get(reverse('orders:payment_failure'))
        self.assertContains(failure_page, 'پرداخت ناموفق')
        self.assertNotContains(failure_page, 'در حال بررسی وضعیت پرداخت')
        self.assertNotContains(failure_page, 'بررسی مجدد')
        self.assertNotContains(failure_page, 'استعلام مجدد')

        # The background safety net can still finalize a genuinely paid session.
        with patch(
            'apps.orders.reconciliation.SnappPayService.verify_and_settle_transaction',
            return_value='SPAAAA1111',
        ), patch(
            'apps.orders.reconciliation.SnappPayService.get_status',
            return_value={
                'status': 'SETTLE',
                'amount': 1000000,
                'transactionId': 'SPAAAA1111',
            },
        ):
            call_command('check_pending_payments', min_age=0, expire_after=60, stdout=StringIO())
        self.assertTrue(Order.objects.filter(order_number=ps.session_key).exists())

    @patch('apps.orders.views.SnappPayService.check_eligibility')
    def test_direct_pay_snapppay_eligibility_and_submission(self, mock_eligible):
        mock_eligible.return_value = {
            'eligible': True,
            'title_message': 'اسنپ‌پی اقساطی',
            'description': 'پرداخت ۴ قسطه',
        }
        elig_res = self.client.get(reverse('pay_snapppay_eligible'), {'amount': '۵۰۰,۰۰۰'})
        self.assertEqual(elig_res.status_code, 200)
        self.assertTrue(elig_res.json()['eligible'])

        with patch('apps.orders.views.SnappPayService.create_direct_payment', return_value={
            'payment_token': 'direct-snapp-tok',
            'payment_page_url': 'https://checkout.snapppay.example/direct',
        }):
            post_res = self.client.post(reverse('pay'), {
                'amount': '500000',
                'payment_method': 'snapppay',
                'description': 'تست مستقیم',
            })
        self.assertEqual(post_res.status_code, 200)
        dp = DirectPayment.objects.get()
        self.assertEqual(dp.payment_method, Order.PaymentMethod.SNAPPPAY)
        self.assertEqual(dp.snapppay_payment_token, 'direct-snapp-tok')

        # The result page never offers a manual recheck.
        result_page = self.client.get(
            reverse('pay_result', kwargs={'tracking_number': dp.tracking_number})
        )
        self.assertNotContains(result_page, 'بررسی مجدد')
        self.assertNotContains(result_page, 'استعلام مجدد')

        # Owner callback completes DirectPayment
        self.client.force_login(self.user)
        with patch('apps.orders.views.SnappPayService.verify_and_settle_transaction', return_value=dp.snapppay_transaction_id):
            cb_res = self.client.post(reverse('pay_callback'), {
                'transactionId': dp.snapppay_transaction_id,
                'state': 'OK',
                'amount': '5000000',
            })
        self.assertRedirects(cb_res, reverse('pay_result', kwargs={'tracking_number': dp.tracking_number}))
        dp.refresh_from_db()
        self.assertEqual(dp.status, DirectPayment.Status.COMPLETED)

    def test_admin_snapppay_cancel_and_update_require_confirmation(self):
        order = Order.objects.create(
            user=self.user,
            order_number='RP-ADMINSP1',
            full_name='کاربر تست',
            phone_number='09123456789',
            province='تهران',
            city='تهران',
            address='آدرس',
            postal_code='1234567890',
            total_price=400000,
            discount_amount=0,
            coupon_discount=0,
            shipping_cost=100000,
            final_price=500000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            snapppay_payment_token='admin-tok-1',
            snapppay_transaction_id='SPADMIN001',
            snapppay_cart_id=77,
        )
        item1 = OrderItem.objects.create(
            order=order,
            variant=self.variant1,
            perfume_name='عطر تست ۵۰',
            size=50,
            quantity=2,
            price=100000,
        )
        item2 = OrderItem.objects.create(
            order=order,
            variant=self.variant2,
            perfume_name='عطر تست ۱۰۰',
            size=100,
            quantity=1,
            price=200000,
        )
        self.variant1.stock = 8
        self.variant1.save()
        self.variant2.stock = 9
        self.variant2.save()

        self.client.force_login(self.admin_user)
        update_url = reverse('admin:orders_order_snapppay_update', args=[order.pk])
        cancel_url = reverse('admin:orders_order_snapppay_cancel', args=[order.pk])

        # Update without confirmation must NOT call SnappPay update
        with patch('apps.orders.admin.SnappPayService.update') as mock_update:
            res_no_confirm = self.client.post(update_url, {
                f'qty_{item1.pk}': '1',
                f'qty_{item2.pk}': '0',
                'shipping_cost': '100000',
                'coupon_discount': '0',
            })
            self.assertEqual(res_no_confirm.status_code, 200)
            mock_update.assert_not_called()

        # Update with confirmation deletes item2 (qty=0), reduces item1, updates totals & stock
        with patch('apps.orders.admin.SnappPayService.update', return_value={'transactionId': 'SPADMIN001'}) as mock_update:
            res_ok = self.client.post(update_url, {
                f'qty_{item1.pk}': '1',
                f'qty_{item2.pk}': '0',
                'shipping_cost': '100000',
                'coupon_discount': '0',
                'confirm_irreversible': 'on',
            })
            self.assertRedirects(res_ok, reverse('admin:orders_order_change', args=[order.pk]))
            mock_update.assert_called_once()
            sent_items = mock_update.call_args.kwargs['items']
            self.assertEqual(len(sent_items), 1)
            self.assertEqual(sent_items[0]['id'], self.variant1.pk)
            self.assertEqual(mock_update.call_args.kwargs['amount_toman'], 200000)
            self.assertEqual(mock_update.call_args.kwargs['mobile'], self.user.phone_number)

        order.refresh_from_db()
        self.assertEqual(order.final_price, 200000)
        self.assertEqual(order.items.count(), 1)
        self.variant1.refresh_from_db()
        self.variant2.refresh_from_db()
        self.assertEqual(self.variant1.stock, 9)
        self.assertEqual(self.variant2.stock, 10)

        # Cancel requires confirmation and cancels in SnappPay + restores remaining stock
        with patch('apps.orders.admin.SnappPayService.cancel_transaction') as mock_cancel:
            res_cancel_no = self.client.post(cancel_url, {})
            self.assertRedirects(res_cancel_no, cancel_url)
            mock_cancel.assert_not_called()

            res_cancel_yes = self.client.post(cancel_url, {'confirm_irreversible': 'on'})
            self.assertRedirects(res_cancel_yes, reverse('admin:orders_order_change', args=[order.pk]))
            mock_cancel.assert_called_once_with('admin-tok-1')

        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.variant1.refresh_from_db()
        self.assertEqual(self.variant1.stock, 10)

    def test_snapppay_cancel_order_by_user_and_block_on_gateway_failure(self):
        from apps.orders.snapppay import SnappPayError

        order = Order.objects.create(
            user=self.user,
            order_number='RP-USERCN1',
            full_name='کاربر تست',
            phone_number='09123456789',
            province='تهران',
            city='تهران',
            address='آدرس',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            snapppay_payment_token='user-cancel-tok',
            snapppay_transaction_id='SPUSERCN01',
        )
        OrderItem.objects.create(
            order=order,
            variant=self.variant1,
            perfume_name='عطر',
            size=50,
            quantity=2,
            price=100000,
        )
        self.variant1.stock = 8
        self.variant1.save()

        cancel_url = reverse('orders:cancel', kwargs={'order_number': order.order_number})
        with patch('apps.orders.views.SnappPayService.cancel_transaction', side_effect=SnappPayError('denied')):
            fail_res = self.client.post(cancel_url)
        self.assertRedirects(fail_res, reverse('orders:detail', kwargs={'order_number': order.order_number}))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.variant1.refresh_from_db()
        self.assertEqual(self.variant1.stock, 8)

        with patch('apps.orders.views.SnappPayService.cancel_transaction') as mock_cancel:
            ok_res = self.client.post(cancel_url)
        self.assertRedirects(ok_res, reverse('orders:detail', kwargs={'order_number': order.order_number}))
        mock_cancel.assert_called_once_with('user-cancel-tok')
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.variant1.refresh_from_db()
        self.assertEqual(self.variant1.stock, 10)

    @override_settings(DEBUG=True, SNAPPPAY_MOCK_MODE=True, SNAPPPAY_BASE_URL='')
    def test_snapppay_mock_mode_end_to_end_and_security_guards(self):
        from django.core.cache import cache
        from apps.orders.snapppay import SnappPayService

        cache.clear()
        self.assertTrue(SnappPayService().mock_enabled)

        # Eligibility simulates SnappPay test range (4,000 .. 10,000,000 toman)
        self.assertFalse(SnappPayService().is_eligible(3999))
        self.assertTrue(SnappPayService().is_eligible(348000))
        self.assertFalse(SnappPayService().is_eligible(10000001))

        checkout_res = self.client.get(reverse('orders:checkout'))
        self.assertEqual(checkout_res.status_code, 200)
        self.assertContains(checkout_res, 'value="snapppay"')

        create_res = self.client.post(reverse('orders:create'), {
            'address_id': self.address.id,
            'payment_method': 'snapppay',
        })
        self.assertEqual(create_res.status_code, 200)
        ps = PaymentSession.objects.get()
        self.assertTrue(ps.snapppay_payment_token.startswith('MOCK-SP-'))

        # Mock gateway page renders and rejects external returnURL open redirects
        gw_url = reverse('orders:snapppay_mock_gateway')
        bad_gw = self.client.get(gw_url, {
            'paymentToken': ps.snapppay_payment_token,
            'returnURL': 'https://evil.example/steal',
        })
        self.assertEqual(bad_gw.status_code, 404)

        ok_gw = self.client.get(gw_url, {
            'paymentToken': ps.snapppay_payment_token,
            'returnURL': 'http://testserver/orders/payment/callback/',
        })
        self.assertEqual(ok_gw.status_code, 200)
        self.assertTemplateUsed(ok_gw, 'orders/snapppay_mock_gateway.html')

        cb_res = self.client.post(reverse('orders:payment_callback'), {
            'transactionId': ps.snapppay_transaction_id,
            'state': 'OK',
            'amount': str(ps.final_price * 10),
        })
        order = Order.objects.get(order_number=ps.session_key)
        self.assertRedirects(cb_res, reverse('orders:payment_result', kwargs={'order_number': order.order_number}))
        self.assertEqual(order.status, Order.Status.PROCESSING)

        # User cancellation succeeds against mock transaction state
        cancel_res = self.client.post(reverse('orders:cancel', kwargs={'order_number': order.order_number}))
        self.assertRedirects(cancel_res, reverse('orders:detail', kwargs={'order_number': order.order_number}))
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)

        # Production guard: DEBUG=False MUST completely disable mock mode and 404 mock gateway
        with override_settings(DEBUG=False, SNAPPPAY_MOCK_MODE=True, SNAPPPAY_BASE_URL=''):
            self.assertFalse(SnappPayService().mock_enabled)
            self.assertFalse(SnappPayService().is_eligible(348000))
            prod_gw = self.client.get(gw_url, {
                'paymentToken': ps.snapppay_payment_token,
                'returnURL': 'https://rayhaperfume.ir/orders/payment/callback/',
            })
            self.assertEqual(prod_gw.status_code, 404)

    @override_settings(DEBUG=True, SNAPPPAY_MOCK_MODE=True, SNAPPPAY_BASE_URL='')
    def test_failed_snapppay_direct_payment_cannot_succeed_via_retry_or_replay(self):
        from django.core.cache import cache

        cache.clear()
        post_res = self.client.post(reverse('pay'), {
            'amount': '500000',
            'payment_method': 'snapppay',
            'description': 'تست ناموفق',
        })
        self.assertEqual(post_res.status_code, 200)
        dp = DirectPayment.objects.get()

        # Gateway returns state=FAILED
        cb_res = self.client.post(reverse('pay_callback'), {
            'transactionId': dp.snapppay_transaction_id,
            'state': 'FAILED',
            'amount': '5000000',
        })
        result_url = reverse('pay_result', kwargs={'tracking_number': dp.tracking_number})
        self.assertRedirects(cb_res, result_url)

        dp.refresh_from_db()
        self.assertEqual(dp.status, DirectPayment.Status.FAILED)

        # Result page for FAILED SnappPay must NOT render retry button
        result_page = self.client.get(result_url)
        self.assertEqual(result_page.status_code, 200)
        self.assertNotContains(result_page, 'استعلام مجدد از اسنپ‌پی')
        self.assertNotContains(result_page, 'بررسی مجدد وضعیت از اسنپ‌پی')

        # The retry endpoint no longer exists.
        from django.urls import NoReverseMatch

        with self.assertRaises(NoReverseMatch):
            reverse('pay_retry_snapppay', kwargs={'tracking_number': dp.tracking_number})

        # Replaying state=OK callback on a FAILED payment must NOT resurrect it
        replay_res = self.client.post(reverse('pay_callback'), {
            'transactionId': dp.snapppay_transaction_id,
            'state': 'OK',
            'amount': '5000000',
        })
        self.assertRedirects(replay_res, result_url)
        dp.refresh_from_db()
        self.assertEqual(dp.status, DirectPayment.Status.FAILED)

        # Mock gateway page must also block reuse after failure
        gw_res = self.client.get(reverse('orders:snapppay_mock_gateway'), {
            'paymentToken': dp.snapppay_payment_token,
            'returnURL': 'http://testserver/pay/callback/',
        })
        self.assertEqual(gw_res.status_code, 200)
        self.assertNotContains(gw_res, 'mock-snapppay-ok-btn')

    @patch('apps.orders.views.SnappPayService.check_eligibility')
    def test_pdp_dynamic_snapppay_widget_and_guest_eligible_endpoint(self, mock_eligible):
        mock_eligible.return_value = {
            'eligible': True,
            'title_message': '۴ قسط بدون کارمزد اسنپ‌پی',
            'description': 'پرداخت قسط اول اکنون و ۳ قسط بعدی ماهانه',
        }
        self.client.logout()

        eligible_url = reverse('orders:snapppay_eligible')
        pdp_res = self.client.get(reverse('products:detail', kwargs={'slug': self.perfume.slug}))
        self.assertEqual(pdp_res.status_code, 200)
        self.assertContains(pdp_res, 'id="snapppay-installment-card"')
        self.assertContains(pdp_res, f'data-eligible-url="{eligible_url}"')
        self.assertContains(pdp_res, 'images/SnappPayLogo.svg')
        self.assertNotContains(pdp_res, 'snapppay-pdp-title">پرداخت')

        elig_res = self.client.get(eligible_url, {'amount': str(self.variant1.final_price)})
        self.assertEqual(elig_res.status_code, 200)
        self.assertEqual(elig_res.json(), {
            'eligible': True,
            'title_message': '۴ قسط بدون کارمزد اسنپ‌پی',
            'description': 'پرداخت قسط اول اکنون و ۳ قسط بعدی ماهانه',
        })
        mock_eligible.assert_called_once_with(self.variant1.final_price)

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
        SNAPPPAY_PAYMENT_METHOD_TYPES='',
        SHIPPING_COST=148000,
    )
    @patch('apps.orders.views.TorobPayService.is_eligible', return_value=False)
    @patch('apps.orders.snapppay.requests.request')
    @patch('apps.orders.snapppay.requests.post')
    def test_coupon_apply_remove_and_checkout_refreshes_reuse_eligibility_cache(
        self, mock_post, mock_request, _mock_torob
    ):
        from datetime import timedelta
        from unittest.mock import MagicMock
        from django.core.cache import cache
        from django.utils import timezone
        from apps.orders.models import CouponCode

        cache.clear()
        now = timezone.now()
        CouponCode.objects.create(
            code='OFF20',
            discount_percent=20,
            usage_limit=5,
            is_active=True,
            valid_from=now - timedelta(days=1),
            valid_to=now + timedelta(days=1),
        )

        mock_post.return_value.status_code = 200
        mock_post.return_value.raise_for_status.return_value = None
        mock_post.return_value.json.return_value = {'access_token': 'jwt-checkout'}

        resp_348k = MagicMock(status_code=200, ok=True, headers={})
        resp_348k.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': 'پرداخت اقساطی ۳۴۸ هزار',
                'description': 'قسط اول ۸۷ هزار تومان',
            },
        }
        resp_308k = MagicMock(status_code=200, ok=True, headers={})
        resp_308k.json.return_value = {
            'successful': True,
            'response': {
                'eligible': True,
                'title_message': 'پرداخت اقساطی ۳۰۸ هزار',
                'description': 'قسط اول ۷۷ هزار تومان',
            },
        }
        mock_request.side_effect = [resp_348k, resp_308k]

        # 3 checkout refreshes only call SnappPay /eligible once (for 348,000 toman)
        for _ in range(3):
            res = self.client.get(reverse('orders:checkout'))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'پرداخت اقساطی ۳۴۸ هزار')
        self.assertEqual(mock_request.call_count, 1)

        # Applying coupon queries /eligible once for discounted total (308,000 toman)
        apply_res = self.client.post(reverse('orders:apply_coupon'), {'code': 'off20'})
        self.assertEqual(apply_res.status_code, 200)
        apply_data = apply_res.json()
        self.assertTrue(apply_data['success'])
        self.assertEqual(apply_data['code'], 'OFF20')
        self.assertEqual(apply_data['discount'], 40000)
        self.assertEqual(apply_data['discount_percent'], 20)
        self.assertEqual(apply_data['final_price'], 308000)
        self.assertTrue(apply_data['snapppay']['eligible'])
        self.assertEqual(apply_data['snapppay']['title_message'], 'پرداخت اقساطی ۳۰۸ هزار')
        self.assertFalse(apply_data['torobpay_eligible'])
        self.assertEqual(mock_request.call_count, 2)

        # Refreshing checkout after applying coupon reuses cached 308,000 eligibility
        after_coupon_res = self.client.get(reverse('orders:checkout'))
        self.assertEqual(after_coupon_res.status_code, 200)
        self.assertContains(after_coupon_res, 'پرداخت اقساطی ۳۰۸ هزار')
        self.assertEqual(mock_request.call_count, 2)

        # Removing coupon restores 348,000 and reuses cached eligibility without hitting SnappPay
        remove_res = self.client.post(reverse('orders:remove_coupon'))
        self.assertEqual(remove_res.status_code, 200)
        remove_data = remove_res.json()
        self.assertTrue(remove_data['success'])
        self.assertEqual(remove_data['final_price'], 348000)
        self.assertEqual(remove_data['snapppay']['title_message'], 'پرداخت اقساطی ۳۴۸ هزار')
        self.assertEqual(mock_request.call_count, 2)


@override_settings(
    SECURE_SSL_REDIRECT=False,
    TOROBPAY_CLIENT_ID='',
    TOROBPAY_CLIENT_SECRET='',
    TOROBPAY_USERNAME='',
    TOROBPAY_PASSWORD='',
    SNAPPPAY_BASE_URL='',
    SNAPPPAY_CLIENT_ID='',
    SNAPPPAY_CLIENT_SECRET='',
    SNAPPPAY_USERNAME='',
    SNAPPPAY_PASSWORD='',
    SNAPPPAY_MOCK_MODE=False,
)

class PaymentReconciliationAndAdminSafetyTests(TestCase):
    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.user = CustomUser.objects.create_user(
            phone_number='09123456789',
            full_name='کاربر تست',
            email='recon@example.com',
        )
        self.admin_user = CustomUser.objects.create_superuser(
            phone_number='09000000000',
            full_name='مدیر',
            password='admin_password_123',
        )
        self.perfume = Perfume.objects.create(
            name='عطر بازیابی',
            slug='test-recovery-perfume',
            brand='Test Brand',
            description='Test',
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=50,
            price=100000,
            stock=10,
            sku='recon-sku-50',
        )
        self.client.force_login(self.user)

    def _create_pending_session(
        self,
        *,
        session_key='RP-PEND001',
        payment_method=Order.PaymentMethod.SNAPPPAY,
        snapp_tx_id='SPPEND0001',
        snapp_token='sp-tok-1',
        torob_token='',
        age_minutes=5,
    ):
        from datetime import timedelta
        from django.utils import timezone

        ps = PaymentSession.objects.create(
            user=self.user,
            session_key=session_key,
            payment_method=payment_method,
            address_data={
                'full_name': 'کاربر تست',
                'phone_number': '09123456789',
                'province': 'تهران',
                'city': 'تهران',
                'address': 'آدرس تست',
                'postal_code': '1234567890',
            },
            items_data=[{
                'variant_id': self.variant.id,
                'perfume_name': self.perfume.name,
                'size': 50,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=100000,
            final_price=100000,
            snapppay_payment_token=snapp_token,
            snapppay_transaction_id=snapp_tx_id,
            torob_payment_token=torob_token,
            status=PaymentSession.Status.PENDING,
        )
        from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot
        create_active_snapshot(ps, content=build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon=None,
        ))
        if age_minutes:
            PaymentSession.objects.filter(pk=ps.pk).update(
                created_at=timezone.now() - timedelta(minutes=age_minutes)
            )
            ps.refresh_from_db()
        return ps

    @override_settings(
        SNAPPPAY_BASE_URL='https://stage.snapppay.example',
        SNAPPPAY_CLIENT_ID='cid',
        SNAPPPAY_CLIENT_SECRET='csec',
        SNAPPPAY_USERNAME='usr',
        SNAPPPAY_PASSWORD='pwd',
    )
    def test_snapppay_cancel_transaction_handles_pending_revert_and_timeout_on_settle(self):
        from apps.orders.snapppay import SnappPayError, SnappPayService, SnappPayTimeoutError

        service = SnappPayService()

        # PENDING state -> falls back to revert()
        with patch.object(
            service, 'cancel', side_effect=SnappPayError('invalid status', status_code=400, error_code=1011)
        ), patch.object(
            service, 'get_status', return_value={'status': 'PENDING', 'amount': 100000, 'transactionId': 'SP1'}
        ), patch.object(
            service, 'revert', return_value={'transactionId': 'SP1'}
        ) as mock_revert:
            service.cancel_transaction('tok-pending')
            mock_revert.assert_called_once_with('tok-pending')

        # Timeout while SETTLE -> retries cancel()
        with patch.object(
            service, 'cancel', side_effect=[SnappPayTimeoutError('timeout'), {'transactionId': 'SP2'}]
        ) as mock_cancel, patch.object(
            service, 'get_status', return_value={'status': 'SETTLE', 'amount': 100000, 'transactionId': 'SP2'}
        ):
            service.cancel_transaction('tok-timeout')
            self.assertEqual(mock_cancel.call_count, 2)

    @override_settings(PAYMENT_CALLBACK_RETRY_DELAYS=(0.01,))
    def test_torobpay_callback_retries_transient_timeout_and_hides_recheck_ui(self):
        from apps.orders.torobpay import TorobPayTimeoutError

        ps = self._create_pending_session(
            session_key='RP-TOROBTO1',
            payment_method=Order.PaymentMethod.TOROBPAY,
            snapp_tx_id=None,
            snapp_token='',
            torob_token='torob-tok-to1',
            age_minutes=1,
        )

        with patch(
            'apps.orders.views.TorobPayService.get_status',
            side_effect=[
                TorobPayTimeoutError('timeout'),
                {
                    'status': 'SETTLE',
                    'amount': 1000000,
                    'transactionId': ps.session_key,
                },
            ],
        ) as mock_status:
            cb_res = self.client.get(reverse('orders:payment_callback'), {
                'transactionId': ps.session_key,
                'state': 'OK',
                'amount': '1000000',
            })
        order = Order.objects.get(order_number=ps.session_key)
        self.assertRedirects(
            cb_res,
            reverse('orders:payment_result', kwargs={'order_number': order.order_number}),
        )
        self.assertEqual(mock_status.call_count, 2)
        self.assertEqual(order.status, Order.Status.PROCESSING)

        failure_page = self.client.get(reverse('orders:payment_failure'))
        self.assertNotContains(failure_page, 'در حال بررسی وضعیت پرداخت')
        self.assertNotContains(failure_page, 'بررسی مجدد')

    def test_order_history_does_not_show_or_query_pending_sessions(self):
        ps = self._create_pending_session(
            session_key='RP-HIST1',
            snapp_tx_id='SPHIST0001',
            snapp_token='sp-hist-tok',
            age_minutes=3,
        )

        with patch(
            'apps.orders.views.SnappPayService.verify_and_settle_transaction'
        ) as mock_verify:
            res = self.client.get(reverse('accounts:order_history'))
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, ps.session_key)
        self.assertNotContains(res, 'پرداخت‌های در انتظار تأیید')
        self.assertNotContains(res, 'استعلام وضعیت و ثبت نهایی سفارش')
        mock_verify.assert_not_called()
        self.assertFalse(Order.objects.filter(order_number=ps.session_key).exists())

    def test_payment_failure_page_never_auto_reconciles_pending_session(self):
        ps = self._create_pending_session(
            session_key='RP-FAILNOCHECK',
            snapp_tx_id='SPFAILNOCHECK',
            snapp_token='sp-fail-no-check',
            age_minutes=1,
        )

        with patch('apps.orders.views.reconcile_pending_payment_session') as mock_reconcile:
            res = self.client.get(
                reverse('orders:payment_failure'),
                {'session': ps.session_key},
            )

        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'پرداخت ناموفق')
        self.assertNotContains(res, 'در حال بررسی وضعیت پرداخت')
        mock_reconcile.assert_not_called()
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)

    def test_admin_save_model_cancels_gateway_and_restores_stock_or_blocks_on_error(self):
        from apps.orders.snapppay import SnappPayError

        order = Order.objects.create(
            user=self.user,
            order_number='RP-ADMSAVE1',
            full_name='کاربر تست',
            phone_number='09123456789',
            province='تهران',
            city='تهران',
            address='آدرس',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            snapppay_payment_token='sp-adm-save-tok',
            snapppay_transaction_id='SPADMSV001',
        )
        OrderItem.objects.create(
            order=order,
            variant=self.variant,
            perfume_name=self.perfume.name,
            size=50,
            quantity=2,
            price=100000,
        )
        self.variant.stock = 8
        self.variant.save()

        self.client.force_login(self.admin_user)
        change_url = reverse('admin:orders_order_change', args=[order.pk])
        post_data = {
            'status': Order.Status.CANCELLED,
            'payment_method': Order.PaymentMethod.SNAPPPAY,
            'note': '',
            'admin_note': 'لغو توسط ادمین',
            'return_reason': '',
            'full_name': order.full_name,
            'phone_number': order.phone_number,
            'province': order.province,
            'city': order.city,
            'address': order.address,
            'postal_code': order.postal_code,
            'shipping_cost': '0',
            'coupon': '',
            'tracking_code': '',
            'items-TOTAL_FORMS': '1',
            'items-INITIAL_FORMS': '1',
            'items-MIN_NUM_FORMS': '0',
            'items-MAX_NUM_FORMS': '1000',
            'items-0-id': str(order.items.first().pk),
            'items-0-order': str(order.pk),
            'items-0-variant': str(self.variant.pk),
        }

        # Gateway failure must block transition to CANCELLED and leave stock intact
        with patch('apps.orders.admin.SnappPayService.cancel_transaction', side_effect=SnappPayError('denied')):
            res_fail = self.client.post(change_url, post_data)
        self.assertEqual(res_fail.status_code, 302)
        order.refresh_from_db()
        self.variant.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PROCESSING)
        self.assertEqual(self.variant.stock, 8)

        # Gateway success cancels transaction, saves CANCELLED, and restores stock
        with patch('apps.orders.admin.SnappPayService.cancel_transaction') as mock_cancel:
            res_ok = self.client.post(change_url, post_data)
        self.assertEqual(res_ok.status_code, 302)
        mock_cancel.assert_called_once_with('sp-adm-save-tok')
        order.refresh_from_db()
        self.variant.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.variant.stock, 10)

        # OrderAdmin live Get Status endpoint works
        with patch('apps.orders.admin.SnappPayService.get_status', return_value={
            'status': 'CANCEL',
            'amount': 1000000,
            'transactionId': 'SPADMSV001',
        }):
            status_res = self.client.get(reverse('admin:orders_order_snapppay_status', args=[order.pk]), follow=True)
        self.assertEqual(status_res.status_code, 200)
        self.assertContains(status_res, 'CANCEL')

    def test_paymentsession_admin_recheck_action_and_detail_view(self):
        from apps.orders.snapppay import SnappPayTerminalError

        ps_ok = self._create_pending_session(
            session_key='RP-ADMPS1',
            snapp_tx_id='SPADMPS001',
            snapp_token='tok-adm-ps1',
            age_minutes=5,
        )
        ps_fail = self._create_pending_session(
            session_key='RP-ADMPS2',
            snapp_tx_id='SPADMPS002',
            snapp_token='tok-adm-ps2',
            age_minutes=5,
        )

        self.client.force_login(self.admin_user)

        # Detail button recovers ps_ok
        with patch('apps.orders.views.SnappPayService.verify_and_settle_transaction', return_value='SPADMPS001'),              patch('apps.orders.views.SnappPayService.get_status', return_value={'status':'SETTLE','amount':1000000,'transactionId':'SPADMPS001'}):
            res_detail = self.client.get(reverse('admin:orders_paymentsession_recheck', args=[ps_ok.pk]))
        self.assertRedirects(res_detail, reverse('admin:orders_paymentsession_change', args=[ps_ok.pk]))
        ps_ok.refresh_from_db()
        self.assertEqual(ps_ok.status, PaymentSession.Status.COMPLETED)
        self.assertIsNotNone(ps_ok.order)

        # Changelist action marks terminal REVERT ps_fail as FAILED
        with patch('apps.orders.views.SnappPayService.verify_and_settle_transaction', side_effect=SnappPayTerminalError('reverted')):
            res_action = self.client.post(reverse('admin:orders_paymentsession_changelist'), {
                'action': 'recheck_gateway_status',
                '_selected_action': [str(ps_fail.pk)],
            })
        self.assertEqual(res_action.status_code, 302)
        ps_fail.refresh_from_db()
        self.assertEqual(ps_fail.status, PaymentSession.Status.FAILED)

    def test_check_pending_payments_command_reconciles_sessions_and_direct_payments(self):
        from io import StringIO
        from django.core.management import call_command
        from django.utils import timezone
        from datetime import timedelta
        from apps.orders.snapppay import SnappPayError, SnappPayTerminalError, SnappPayTimeoutError

        ps_too_new = self._create_pending_session(
            session_key='RP-CMD0',
            snapp_tx_id='SPCMD00000',
            snapp_token='tok-cmd-0',
            age_minutes=0,
        )
        ps_complete = self._create_pending_session(
            session_key='RP-CMD1',
            snapp_tx_id='SPCMD00001',
            snapp_token='tok-cmd-1',
            age_minutes=5,
        )
        ps_reverted = self._create_pending_session(
            session_key='RP-CMD2',
            snapp_tx_id='SPCMD00002',
            snapp_token='tok-cmd-2',
            age_minutes=5,
        )
        ps_timeout = self._create_pending_session(
            session_key='RP-CMD3',
            snapp_tx_id='SPCMD00003',
            snapp_token='tok-cmd-3',
            age_minutes=90,
        )
        ps_expired = self._create_pending_session(
            session_key='RP-CMD4',
            snapp_tx_id='SPCMD00004',
            snapp_token='tok-cmd-4',
            age_minutes=90,
        )

        dp_complete = DirectPayment.objects.create(
            user=self.user,
            amount=50000,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            snapppay_payment_token='dp-cmd-tok1',
            snapppay_transaction_id='SDCMD00001',
            status=DirectPayment.Status.PENDING,
        )
        DirectPayment.objects.filter(pk=dp_complete.pk).update(
            created_at=timezone.now() - timedelta(minutes=5)
        )

        def fake_verify_and_settle(*, payment_token, expected_transaction_id, expected_amount_toman):
            if payment_token == 'tok-cmd-1':
                return 'SPCMD00001'
            if payment_token == 'tok-cmd-2':
                raise SnappPayTerminalError('REVERT')
            if payment_token == 'tok-cmd-3':
                raise SnappPayTimeoutError('timeout')
            if payment_token == 'tok-cmd-4':
                raise SnappPayError('unpaid', error_code=1011)
            if payment_token == 'dp-cmd-tok1':
                return 'SDCMD00001'
            raise AssertionError(f'Unexpected token {payment_token}')

        out = StringIO()
        with patch('apps.orders.views.SnappPayService.verify_and_settle_transaction', side_effect=fake_verify_and_settle), patch(
            'apps.orders.views.SnappPayService.get_status',
            return_value={'status': 'SETTLE', 'amount': 1000000, 'transactionId': 'SPCMD00001'},
        ):
            call_command('check_pending_payments', min_age=2, expire_after=60, stdout=out)

        ps_too_new.refresh_from_db()
        ps_complete.refresh_from_db()
        ps_reverted.refresh_from_db()
        ps_timeout.refresh_from_db()
        ps_expired.refresh_from_db()
        dp_complete.refresh_from_db()

        self.assertEqual(ps_too_new.status, PaymentSession.Status.PENDING)
        self.assertEqual(ps_complete.status, PaymentSession.Status.COMPLETED)
        self.assertIsNotNone(ps_complete.order)
        self.assertEqual(ps_reverted.status, PaymentSession.Status.FAILED)
        self.assertEqual(ps_timeout.status, PaymentSession.Status.PENDING)
        # Unknown provider status never expires a session by age alone.
        self.assertEqual(ps_expired.status, PaymentSession.Status.PENDING)
        from apps.orders.models import PaymentReconciliationCase
        self.assertTrue(
            PaymentReconciliationCase.objects.filter(
                session=ps_expired,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_UNAVAILABLE,
                status=PaymentReconciliationCase.Status.OPEN,
            ).exists()
        )
        self.assertEqual(dp_complete.status, DirectPayment.Status.COMPLETED)
        self.assertIn('sessions(checked=4, completed=1, failed=1, pending=2', out.getvalue())

    @override_settings(DEBUG=True, SNAPPPAY_MOCK_MODE=True, SNAPPPAY_BASE_URL='')
    def test_check_pending_payments_does_not_auto_approve_unpaid_mock_session(self):
        from io import StringIO
        from django.core.management import call_command
        from apps.orders.snapppay import SnappPayService

        service = SnappPayService()
        service._save_mock_tx('MOCK-SP-SPMOCK0001', {
            'transactionId': 'SPMOCK0001',
            'amount': 1000000,
            'status': 'PENDING',
            'cart_list': [],
        })
        ps = self._create_pending_session(
            session_key='RP-MOCKCMD1',
            snapp_tx_id='SPMOCK0001',
            snapp_token='MOCK-SP-SPMOCK0001',
            age_minutes=5,
        )

        call_command('check_pending_payments', min_age=2, expire_after=60, stdout=StringIO())
        ps.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)
        self.assertIsNone(ps.order)

    @override_settings(PAYMENT_CALLBACK_RETRY_DELAYS=(0.01,))
    def test_snapppay_callback_retries_rate_limit_and_creates_order(self):
        from apps.orders.snapppay import SnappPayRateLimitError

        ps = self._create_pending_session(
            session_key='RP-429TEST1',
            snapp_tx_id='SP42900001',
            snapp_token='tok-429-1',
            age_minutes=1,
        )

        with patch(
            'apps.orders.views.SnappPayService.verify_and_settle_transaction',
            side_effect=[
                SnappPayRateLimitError('429 rate limited', status_code=429),
                ps.snapppay_transaction_id,
            ],
        ) as mock_verify, patch(
            'apps.orders.views.SnappPayService.get_status',
            return_value={
                'status': 'SETTLE',
                'amount': ps.final_price * 10,
                'transactionId': ps.snapppay_transaction_id,
            },
        ):
            cb_res = self.client.post(reverse('orders:payment_callback'), {
                'transactionId': ps.snapppay_transaction_id,
                'state': 'OK',
                'amount': str(ps.final_price * 10),
            })
        self.assertRedirects(
            cb_res,
            reverse('orders:payment_result', kwargs={'order_number': ps.session_key}),
        )
        self.assertEqual(mock_verify.call_count, 2)
        self.assertEqual(Order.objects.filter(order_number=ps.session_key).count(), 1)

