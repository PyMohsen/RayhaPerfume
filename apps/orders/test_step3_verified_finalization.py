from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import UserAddress
from apps.orders.coupon_accounting import create_checkout_reservation
from apps.orders.finalization import (
    FinalizationConflict,
    FinalizationEvidenceError,
    VerifiedPaymentEvidence,
    finalize_verified_session_payment,
)
from apps.orders.models import (
    CheckoutSnapshot,
    CouponCode as Coupon,
    CouponReservation,
    FinancialEvidence,
    Order,
    OrderItem,
    PaymentReconciliationCase,
    PaymentSession,
)
from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot
from apps.products.models import Gender, Perfume, PerfumeVariant

User = get_user_model()


@override_settings(ALLOWED_HOSTS=['testserver', 'localhost', '127.0.0.1'])
class Step3VerifiedFinalizationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(phone_number='09120000001', password='pass1234')
        self.gender = Gender.objects.create(name='G', slug='g')
        self.perfume = Perfume.objects.create(name='P', name_en='P', slug='p', gender=self.gender)
        self.variant = PerfumeVariant.objects.create(perfume=self.perfume, size=50, price=100000, stock=5)

    def _addr(self):
        return {'full_name': 'Test User', 'phone_number': '09123456789', 'province': 'Tehran', 'city': 'Tehran', 'address': 'Addr', 'postal_code': '1234567890'}

    def _items(self, qty=1):
        return [{'variant_id': self.variant.id, 'perfume_name': 'P', 'size': 50, 'quantity': qty, 'price': 100000, 'discount_percent': 0}]

    def _make_session(self, **kwargs):
        defaults = dict(
            user=self.user,
            session_key=kwargs.pop('session_key', 'RP-S3-1'),
            payment_method=Order.PaymentMethod.SEP,
            address_data=self._addr(),
            items_data=self._items(),
            total_price=100000,
            discount_amount=0,
            coupon_discount=0,
            shipping_cost=0,
            final_price=100000,
            status=PaymentSession.Status.PENDING,
        )
        defaults.update(kwargs)
        return PaymentSession.objects.create(**defaults)

    def _attach_snapshot(self, session, *, final_price=None):
        content = build_canonical_snapshot_content(
            payment_method=session.payment_method,
            address=session.address_data,
            items=session.items_data,
            total_price_toman=session.total_price,
            discount_amount_toman=session.discount_amount,
            coupon_discount_toman=session.coupon_discount,
            shipping_cost_toman=session.shipping_cost,
            final_price_toman=final_price if final_price is not None else session.final_price,
            coupon=None,
        )
        return create_active_snapshot(session, content=content)

    def test_valid_finalization_creates_order_from_snapshot_and_is_idempotent(self):
        ps = self._make_session()
        self._attach_snapshot(ps)
        evidence = VerifiedPaymentEvidence(provider='sep', provider_reference='REF-1', amount_rial=1000000)
        order = finalize_verified_session_payment(ps, evidence=evidence, order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-1', 'ref_id': 'RRN1'})
        order2 = finalize_verified_session_payment(ps, evidence=evidence, order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-1', 'ref_id': 'RRN1'})
        self.assertEqual(order.pk, order2.pk)
        ps.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(ps.status, PaymentSession.Status.COMPLETED)
        self.assertEqual(ps.order_id, order.id)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(OrderItem.objects.get(order=order).quantity, 1)
        self.assertEqual(self.variant.stock, 4)

    def test_amount_mismatch_blocks_order_and_keeps_stock(self):
        ps = self._make_session(session_key='RP-S3-2')
        self._attach_snapshot(ps)
        with self.assertRaises(FinalizationEvidenceError):
            finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-2', amount_rial=999999), order_fields={'payment_method': Order.PaymentMethod.SEP})
        ps.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(self.variant.stock, 5)
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)
        self.assertTrue(PaymentReconciliationCase.objects.filter(session=ps, case_type=PaymentReconciliationCase.CaseType.AMOUNT_MISMATCH).exists())

    def test_missing_provider_amount_is_preserved_but_cannot_finalize(self):
        ps = self._make_session(session_key='RP-S3-NOAMOUNT')
        self._attach_snapshot(ps)
        with self.assertRaises(FinalizationEvidenceError):
            finalize_verified_session_payment(
                ps,
                evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-NOAMOUNT', amount_rial=None),
                order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-NOAMOUNT'},
            )
        self.assertEqual(Order.objects.count(), 0)
        financial_evidence = FinancialEvidence.objects.get(session=ps)
        self.assertEqual(financial_evidence.provider_reference, 'REF-NOAMOUNT')
        self.assertIsNone(financial_evidence.amount_rial)

    def test_reference_mismatch_blocks_when_session_has_expected_reference(self):
        ps = self._make_session(session_key='RP-S3-3', payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token='tok', snapppay_transaction_id='SP-EXPECTED')
        self._attach_snapshot(ps)
        with self.assertRaises(FinalizationConflict):
            finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='snapppay', provider_reference='SP-OTHER', amount_rial=1000000), order_fields={'payment_method': Order.PaymentMethod.SNAPPPAY, 'snapppay_transaction_id': 'SP-OTHER'})
        ps.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(self.variant.stock, 5)
        self.assertTrue(PaymentReconciliationCase.objects.filter(session=ps, case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT).exists())

    def test_missing_snapshot_legacy_session_blocks_and_records_manual_review_without_mutation(self):
        ps = self._make_session(session_key='RP-S3-LEGACY')
        with self.assertRaises(FinalizationEvidenceError):
            finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-LEG', amount_rial=1000000), order_fields={'payment_method': Order.PaymentMethod.SEP})
        ps.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(self.variant.stock, 5)
        self.assertEqual(ps.status, PaymentSession.Status.PENDING)
        self.assertTrue(PaymentReconciliationCase.objects.filter(session=ps, case_type=PaymentReconciliationCase.CaseType.LEGACY_UNVERIFIED, status=PaymentReconciliationCase.Status.OPEN).exists())
        self.assertTrue(FinancialEvidence.objects.filter(session=ps).exists())

    def test_invalid_snapshot_blocks_finalization(self):
        ps = self._make_session(session_key='RP-S3-BADSNAP')
        snap = self._attach_snapshot(ps)
        # Bypass model guard to simulate corrupted legacy row.
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute("UPDATE orders_checkoutsnapshot SET content=%s WHERE id=%s", ['{}', snap.pk])
        with self.assertRaises(FinalizationEvidenceError):
            finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-BAD', amount_rial=1000000), order_fields={'payment_method': Order.PaymentMethod.SEP})
        ps.refresh_from_db(); self.variant.refresh_from_db()
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(self.variant.stock, 5)
        self.assertTrue(PaymentReconciliationCase.objects.filter(session=ps, case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INVALID).exists())

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_exact_coupon_reservation_is_consumed_on_successful_finalization(self):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='USE10', discount_percent=10, usage_limit=5, used_count=0,
            is_active=True, valid_from=now - timedelta(days=1), valid_to=now + timedelta(days=1),
        )
        ps = self._make_session(
            session_key='RP-S3-COUPON', coupon=coupon, coupon_discount=10000, final_price=90000,
        )
        content = build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon={'coupon_id': coupon.pk, 'code': coupon.code, 'discount_percent': coupon.discount_percent},
        )
        create_active_snapshot(ps, content=content)
        reservation = create_checkout_reservation(ps.pk, coupon.pk).reservation

        finalize_verified_session_payment(
            ps,
            evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-COUPON', amount_rial=900000),
            order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-COUPON', 'ref_id': 'REF-COUPON'},
        )

        reservation.refresh_from_db()
        coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.CONSUMED)
        self.assertEqual(coupon.used_count, 1)
        self.assertEqual(coupon.reserved_count, 0)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_stock_conflict_rolls_back_order_and_coupon_consumption(self):
        now = timezone.now()
        coupon = Coupon.objects.create(
            code='OFF10', discount_percent=10, usage_limit=5, used_count=0,
            is_active=True, valid_from=now - timedelta(days=1), valid_to=now + timedelta(days=1),
        )
        ps = self._make_session(session_key='RP-S3-STOCK', coupon=coupon, coupon_discount=10000, final_price=90000)
        content = build_canonical_snapshot_content(
            payment_method=ps.payment_method,
            address=ps.address_data,
            items=ps.items_data,
            total_price_toman=ps.total_price,
            discount_amount_toman=ps.discount_amount,
            coupon_discount_toman=ps.coupon_discount,
            shipping_cost_toman=ps.shipping_cost,
            final_price_toman=ps.final_price,
            coupon={'coupon_id': coupon.pk, 'code': coupon.code, 'discount_percent': coupon.discount_percent},
        )
        create_active_snapshot(ps, content=content)
        create_checkout_reservation(ps.pk, coupon.pk)
        self.variant.stock = 0
        self.variant.save(update_fields=['stock'])

        with self.assertRaises(Exception):
            finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-STOCK', amount_rial=900000), order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-STOCK'})

        ps.refresh_from_db(); coupon.refresh_from_db()
        reservation = CouponReservation.objects.get(session=ps)
        self.assertEqual(Order.objects.count(), 0)
        self.assertEqual(coupon.used_count, 0)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertNotEqual(ps.status, PaymentSession.Status.COMPLETED)

    def test_couponless_checkout_creates_snapshot_and_finalizes(self):
        self.client.force_login(self.user)
        addr = UserAddress.objects.create(user=self.user, full_name='Test', phone_number='09123456789', province='Tehran', city='Tehran', address='Addr', postal_code='1234567890')
        session = self.client.session
        session['cart'] = {str(self.variant.id): {'quantity': 1}}
        session.save()

        with patch('apps.orders.views.SepPaymentService.request_payment', return_value={'success': True, 'token': 'tok123', 'url': 'https://sep.test/pay'}):
            resp = self.client.post(reverse('orders:create'), {'address_id': addr.id, 'payment_method': 'sep'})

        self.assertEqual(resp.status_code, 200)
        ps = PaymentSession.objects.get(user=self.user)
        snap = CheckoutSnapshot.objects.get(session=ps)
        self.assertEqual(snap.status, CheckoutSnapshot.Status.ACTIVE)
        self.assertIsNone(snap.content['coupon'])
        self.assertEqual(ps.final_price, 248000)

        order = finalize_verified_session_payment(ps, evidence=VerifiedPaymentEvidence(provider='sep', provider_reference='REF-NC', amount_rial=2480000), order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-NC', 'ref_id': 'RRNNC'})
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(order.final_price, 248000)

    def test_duplicate_callback_finalize_is_idempotent(self):
        ps = self._make_session(session_key='RP-S3-DUP')
        self._attach_snapshot(ps)
        evidence = VerifiedPaymentEvidence(provider='sep', provider_reference='REF-DUP', amount_rial=1000000)
        o1 = finalize_verified_session_payment(ps, evidence=evidence, order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-DUP', 'ref_id': 'REF-DUP'})
        o2 = finalize_verified_session_payment(ps, evidence=evidence, order_fields={'payment_method': Order.PaymentMethod.SEP, 'payment_ref_num': 'REF-DUP', 'ref_id': 'REF-DUP'})
        self.assertEqual(o1.pk, o2.pk)
        self.assertEqual(Order.objects.count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 4)

    def test_reconciliation_replay_is_idempotent(self):
        from apps.orders.views import reconcile_pending_payment_session

        ps = self._make_session(
            session_key='RP-S3-RECON',
            payment_method=Order.PaymentMethod.TOROBPAY,
            torob_payment_token='torob-token',
        )
        self._attach_snapshot(ps)
        status = {
            'status': 'SETTLE',
            'amount': 1000000,
            'transactionId': 'TOROB-REF-1',
        }
        with patch('apps.orders.views.TorobPayService.get_status', return_value=status):
            outcome1, order1, _ = reconcile_pending_payment_session(ps, expire_after_minutes=None)
            ps.refresh_from_db()
            outcome2, order2, _ = reconcile_pending_payment_session(ps, expire_after_minutes=None)

        self.assertEqual(outcome1, 'completed')
        self.assertEqual(outcome2, 'completed')
        self.assertEqual(order1.pk, order2.pk)
        self.assertEqual(Order.objects.filter(order_number=ps.session_key).count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 4)
