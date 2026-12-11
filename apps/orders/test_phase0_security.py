"""Phase 0 security regression tests: callbacks, result grants, and access control."""

import io
from datetime import timedelta
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.orders.models import (
    DirectPayment,
    Order,
    PaymentResultGrant,
    PaymentSession,
)


@override_settings(SECURE_SSL_REDIRECT=False)
class PaymentCallbackNoAutoLoginTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09120000001',
            full_name='Callback User',
        )
        self.callback_url = reverse('orders:payment_callback')

    def _session(self, key='RP-CALLBACK01', status=PaymentSession.Status.PENDING):
        return PaymentSession.objects.create(
            user=self.user,
            session_key=key,
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
            status=status,
        )

    def _order(self, session):
        return Order.objects.create(
            user=self.user,
            order_number=session.session_key,
            full_name='Callback User',
            phone_number='09120000001',
            province='Tehran',
            city='Tehran',
            address='Test address',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SEP,
        )

    def test_failed_anonymous_callback_does_not_authenticate(self):
        payment_session = self._session()

        response = self.client.get(
            self.callback_url,
            {'ResNum': payment_session.session_key, 'State': 'CANCELED'},
        )

        self.assertRedirects(response, reverse('orders:payment_failure'))
        self.assertIsNone(self.client.session.get('_auth_user_id'))

    def test_replayed_completed_callback_does_not_authenticate(self):
        payment_session = self._session(status=PaymentSession.Status.COMPLETED)
        order = self._order(payment_session)
        payment_session.order = order
        payment_session.save(update_fields=['order', 'updated_at'])

        response = self.client.get(
            self.callback_url,
            {'ResNum': payment_session.session_key},
        )

        self.assertRedirects(
            response,
            reverse('orders:payment_result', kwargs={'order_number': order.order_number}),
            fetch_redirect_response=False,
        )
        self.assertIsNone(self.client.session.get('_auth_user_id'))


@override_settings(SECURE_SSL_REDIRECT=False)
class PaymentResultGrantTests(TestCase):
    def setUp(self):
        self.owner = CustomUser.objects.create_user(
            phone_number='09120000002',
            full_name='Owner Secret Name',
        )
        self.other = CustomUser.objects.create_user(
            phone_number='09120000003',
            full_name='Other User',
        )

    def _make_completed_order(self, key, user=None, ref_id='BANKREF-SECRET'):
        user = user or self.owner
        order = Order.objects.create(
            user=user,
            order_number=key,
            full_name='Owner Secret Name',
            phone_number='09121111111',
            province='Secret Province',
            city='Secret City',
            address='Secret Street 123',
            postal_code='9876543210',
            total_price=250000,
            final_price=250000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SEP,
            ref_id=ref_id,
            note='Private customer note',
        )
        session = PaymentSession.objects.create(
            user=user,
            session_key=key,
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=250000,
            final_price=250000,
            status=PaymentSession.Status.COMPLETED,
            order=order,
        )
        return order, session

    def _put_tokens_in_session(self, *grants):
        session = self.client.session
        session['payment_result_grants'] = [grant.token for grant in grants]
        session.save()

    def test_other_user_cannot_open_full_order_details(self):
        order, _ = self._make_completed_order('RP-OWNER0001')

        self.client.force_login(self.other)
        response = self.client.get(
            reverse('orders:detail', kwargs={'order_number': order.order_number})
        )

        self.assertEqual(response.status_code, 404)

    def test_valid_grant_reveals_only_permitted_fields(self):
        order, payment_session = self._make_completed_order('RP-GRANT0001')
        grant = PaymentResultGrant.issue_for_session(payment_session)
        self._put_tokens_in_session(grant)

        response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': order.order_number})
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/payment_result_limited.html')
        self.assertContains(response, order.order_number)
        self.assertContains(response, '۲۵۰,۰۰۰')
        self.assertContains(response, 'درگاه بانکی سپ')

        for forbidden in (
            'Owner Secret Name',
            '09121111111',
            'Secret Province',
            'Secret City',
            'Secret Street 123',
            '9876543210',
            'BANKREF-SECRET',
            'Private customer note',
        ):
            self.assertNotContains(response, forbidden)

    def test_expired_grant_is_rejected(self):
        order, payment_session = self._make_completed_order('RP-EXPIRED01')
        grant = PaymentResultGrant.objects.create(
            session=payment_session,
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        self._put_tokens_in_session(grant)

        response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': order.order_number})
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response.url)

    def test_revoked_grant_is_rejected(self):
        order, payment_session = self._make_completed_order('RP-REVOKED01')
        grant = PaymentResultGrant.issue_for_session(payment_session)
        grant.revoke()
        self._put_tokens_in_session(grant)

        response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': order.order_number})
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response.url)

    def test_query_grant_token_is_not_accepted(self):
        """Grants are session-only; a valid token in ``?grant=`` must be ignored."""
        order, payment_session = self._make_completed_order('RP-QUERY0001')
        grant = PaymentResultGrant.issue_for_session(payment_session)

        response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': order.order_number}),
            {'grant': grant.token},
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('/accounts/login/', response.url)
        self.assertIsNone(self.client.session.get('_auth_user_id'))

    def test_expired_and_revoked_query_grants_are_not_accepted(self):
        order, payment_session = self._make_completed_order('RP-QUERY0002')
        expired = PaymentResultGrant.objects.create(
            session=payment_session,
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        revoked = PaymentResultGrant.issue_for_session(payment_session)
        revoked.revoke()

        for token in (expired.token, revoked.token):
            with self.subTest(token=token):
                response = self.client.get(
                    reverse(
                        'orders:payment_result',
                        kwargs={'order_number': order.order_number},
                    ),
                    {'grant': token},
                )
                self.assertEqual(response.status_code, 302)
                self.assertIn('/accounts/login/', response.url)

    def test_grant_for_one_session_cannot_open_another(self):
        first_order, first_session = self._make_completed_order('RP-TAB000001')
        second_order, _ = self._make_completed_order('RP-TAB000002')
        first_grant = PaymentResultGrant.issue_for_session(first_session)
        self._put_tokens_in_session(first_grant)

        first_response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': first_order.order_number})
        )
        self.assertEqual(first_response.status_code, 200)
        self.assertContains(first_response, first_order.order_number)

        second_response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': second_order.order_number})
        )
        self.assertEqual(second_response.status_code, 302)
        self.assertIn('/accounts/login/', second_response.url)

    def test_multiple_tabs_keep_independent_grants(self):
        first_order, first_session = self._make_completed_order('RP-MULTI0001')
        second_order, second_session = self._make_completed_order('RP-MULTI0002')
        first_grant = PaymentResultGrant.issue_for_session(first_session)
        second_grant = PaymentResultGrant.issue_for_session(second_session)
        self._put_tokens_in_session(first_grant, second_grant)

        first_response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': first_order.order_number})
        )
        second_response = self.client.get(
            reverse('orders:payment_result', kwargs={'order_number': second_order.order_number})
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertContains(first_response, first_order.order_number)
        self.assertNotContains(first_response, second_order.order_number)
        self.assertContains(second_response, second_order.order_number)
        self.assertNotContains(second_response, first_order.order_number)

    def test_pending_checkouts_keep_independent_grants(self):
        first = PaymentSession.objects.create(
            user=self.owner,
            session_key='RP-PENDING01',
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
            status=PaymentSession.Status.PENDING,
        )
        second = PaymentSession.objects.create(
            user=self.owner,
            session_key='RP-PENDING02',
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=120000,
            final_price=120000,
            status=PaymentSession.Status.PENDING,
        )
        first_grant = PaymentResultGrant.issue_for_session(first)
        second_grant = PaymentResultGrant.issue_for_session(second)
        self._put_tokens_in_session(first_grant, second_grant)

        first_response = self.client.get(
            reverse('orders:payment_failure'), {'session': first.session_key}
        )
        second_response = self.client.get(
            reverse('orders:payment_failure'), {'session': second.session_key}
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertTemplateUsed(first_response, 'orders/payment_result_limited.html')
        self.assertContains(first_response, first.session_key)
        self.assertNotContains(first_response, second.session_key)

        self.assertEqual(second_response.status_code, 200)
        self.assertContains(second_response, second.session_key)
        self.assertNotContains(second_response, first.session_key)


@override_settings(SECURE_SSL_REDIRECT=False)
class DirectPaymentGrantTests(TestCase):
    def setUp(self):
        self.owner = CustomUser.objects.create_user(
            phone_number='09120000004',
            full_name='Direct Owner',
        )
        self.other = CustomUser.objects.create_user(
            phone_number='09120000005',
            full_name='Direct Other',
        )
        self.payment = DirectPayment.objects.create(
            user=self.owner,
            amount=75000,
            payment_method=Order.PaymentMethod.SEP,
            status=DirectPayment.Status.COMPLETED,
            ref_id='DIRECT-BANK-REF',
            card_number='6037991234567890',
            description='Private direct description',
        )

    def test_anonymous_grant_hides_sensitive_direct_payment_fields(self):
        grant = PaymentResultGrant.issue_for_direct_payment(self.payment)
        session = self.client.session
        session['payment_result_grants'] = [grant.token]
        session.save()

        response = self.client.get(
            reverse('pay_result', kwargs={'tracking_number': self.payment.tracking_number})
        )

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'orders/pay_result_limited.html')
        self.assertContains(response, self.payment.tracking_number)
        self.assertContains(response, '۷۵,۰۰۰')
        for forbidden in (
            'DIRECT-BANK-REF',
            '6037991234567890',
            'Private direct description',
        ):
            self.assertNotContains(response, forbidden)

    def test_completed_direct_payment_callback_does_not_authenticate(self):
        response = self.client.get(
            reverse('pay_callback'),
            {'ResNum': self.payment.tracking_number},
        )

        self.assertRedirects(
            response,
            reverse('pay_result', kwargs={'tracking_number': self.payment.tracking_number}),
            fetch_redirect_response=False,
        )
        self.assertIsNone(self.client.session.get('_auth_user_id'))

    def test_retry_endpoints_require_authenticated_owner_or_staff(self):
        self.client.force_login(self.other)
        response = self.client.post(
            reverse('pay_retry_torobpay', kwargs={'tracking_number': self.payment.tracking_number})
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, '/')

    def test_grant_does_not_authenticate(self):
        grant = PaymentResultGrant.issue_for_direct_payment(self.payment)
        session = self.client.session
        session['payment_result_grants'] = [grant.token]
        session.save()

        self.client.get(
            reverse('pay_result', kwargs={'tracking_number': self.payment.tracking_number})
        )

        self.assertIsNone(self.client.session.get('_auth_user_id'))


@override_settings(SECURE_SSL_REDIRECT=False)
class DirectCallbackReplayTests(TestCase):
    """Replaying a gateway callback must not complete a second payment or log in."""

    def setUp(self):
        self.owner = CustomUser.objects.create_user(
            phone_number='09120000020',
            full_name='Replay Owner',
        )

    def _assert_anonymous(self):
        self.assertIsNone(self.client.session.get('_auth_user_id'))

    @patch('apps.orders.views.SepPaymentService.verify_payment')
    def test_sep_callback_replay_does_not_complete_payment(self, mock_verify):
        mock_verify.return_value = {
            'success': True,
            'ref_id': 'RRN-DUP',
            'payment_ref_num': 'DUP-SEP-REF',
        }
        DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.SEP,
            status=DirectPayment.Status.COMPLETED,
            payment_ref_num='DUP-SEP-REF',
        )
        payment = DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.SEP,
            status=DirectPayment.Status.PENDING,
        )

        response = self.client.post(
            reverse('pay_callback'),
            {'ResNum': payment.tracking_number, 'State': 'OK', 'RefNum': 'DUP-SEP-REF'},
        )

        self.assertRedirects(
            response,
            reverse('pay_result', kwargs={'tracking_number': payment.tracking_number}),
            fetch_redirect_response=False,
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, DirectPayment.Status.FAILED)
        self._assert_anonymous()

    @patch('apps.orders.views.TorobPayService.get_status')
    def test_torobpay_callback_replay_does_not_complete_payment(self, mock_status):
        mock_status.return_value = {
            'status': 'SETTLE',
            'amount': 500000,
            'transactionId': 'TX-DUP-REPLAY',
        }
        DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.TOROBPAY,
            status=DirectPayment.Status.COMPLETED,
            torob_transaction_id='TX-DUP-REPLAY',
        )
        payment = DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.TOROBPAY,
            status=DirectPayment.Status.PENDING,
            torob_payment_token='torob-replay-token',
        )

        response = self.client.get(
            reverse('pay_callback'),
            {
                'transactionId': payment.tracking_number,
                'state': 'OK',
                'amount': '500000',
            },
        )

        self.assertRedirects(
            response,
            reverse('pay_result', kwargs={'tracking_number': payment.tracking_number}),
            fetch_redirect_response=False,
        )
        payment.refresh_from_db()
        self.assertNotEqual(payment.status, DirectPayment.Status.COMPLETED)
        self._assert_anonymous()

    @patch(
        'apps.orders.views.SnappPayService.verify_and_settle_transaction',
        return_value='SP-DUP-REPLAY',
    )
    def test_snapppay_callback_replay_does_not_complete_payment(self, _mock_verify):
        DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            status=DirectPayment.Status.COMPLETED,
            snapppay_transaction_id='SP-DUP-REPLAY',
        )
        payment = DirectPayment.objects.create(
            user=self.owner,
            amount=50000,
            payment_method=Order.PaymentMethod.SNAPPPAY,
            status=DirectPayment.Status.PENDING,
            snapppay_payment_token='snapp-replay-token',
            snapppay_transaction_id='SPNEWREPLAY',
        )

        response = self.client.post(
            reverse('pay_callback'),
            {
                'transactionId': 'SPNEWREPLAY',
                'state': 'OK',
                'amount': '500000',
            },
        )

        self.assertRedirects(
            response,
            reverse('pay_result', kwargs={'tracking_number': payment.tracking_number}),
            fetch_redirect_response=False,
        )
        payment.refresh_from_db()
        self.assertNotEqual(payment.status, DirectPayment.Status.COMPLETED)
        self._assert_anonymous()


class PurgeExpiredPaymentResultGrantsTests(TestCase):
    def setUp(self):
        user = CustomUser.objects.create_user(
            phone_number='09120000030',
            full_name='Grant Purge User',
        )
        payment_session = PaymentSession.objects.create(
            user=user,
            session_key='RP-PURGE0001',
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
            status=PaymentSession.Status.PENDING,
        )
        self.expired = PaymentResultGrant.objects.create(
            session=payment_session,
            expires_at=timezone.now() - timedelta(minutes=5),
        )
        self.active = PaymentResultGrant.issue_for_session(payment_session)

    def test_dry_run_reports_without_deleting(self):
        output = io.StringIO()

        call_command(
            'purge_expired_payment_result_grants',
            '--dry-run',
            stdout=output,
        )

        self.assertIn('1', output.getvalue())
        self.assertTrue(PaymentResultGrant.objects.filter(pk=self.expired.pk).exists())
        self.assertTrue(PaymentResultGrant.objects.filter(pk=self.active.pk).exists())

    def test_deletes_only_expired_grants(self):
        output = io.StringIO()

        call_command('purge_expired_payment_result_grants', stdout=output)

        self.assertFalse(PaymentResultGrant.objects.filter(pk=self.expired.pk).exists())
        self.assertTrue(PaymentResultGrant.objects.filter(pk=self.active.pk).exists())
        self.assertIn('1', output.getvalue())
