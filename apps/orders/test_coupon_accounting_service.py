"""Focused tests for Stage 2 Build A coupon accounting services.

SQLite behavior is limited; these tests do not claim production lock correctness.
"""

import uuid
from datetime import timedelta
from unittest import mock

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.orders.coupon_accounting import (
    CouponAccountingConflict,
    CouponAccountingMismatch,
    append_accounting_audit,
    establish_coupon_accounting_baseline,
    create_checkout_reservation,
    expire_due_reservations,
    expire_reservation,
    consume_reservation,
    locked_reservation_queryset,
    release_reservation,
    validate_accounting_admission,
    validate_accounting_invariant,
)
from apps.orders.models import (
    CouponAccountingAuditLog,
    CouponAccountingCase,
    CouponCode,
    CouponReservation,
    Order,
    PaymentSession,
    PaymentReconciliationCase,
    FinancialEvidence,
)


class LockedReservationQueryTests(TestCase):
    def test_only_reservation_row_is_locked(self):
        for include_order in (False, True):
            with self.subTest(include_order=include_order):
                queryset = locked_reservation_queryset(include_order=include_order)

                self.assertTrue(queryset.query.select_for_update)
                self.assertEqual(queryset.query.select_for_update_of, ('self',))
                self.assertIn('coupon', queryset.query.select_related)
                self.assertIn('session', queryset.query.select_related)
                self.assertEqual(
                    'order' in queryset.query.select_related,
                    include_order,
                )


class CouponAccountingServiceTestCase(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09120008881',
            full_name='Coupon Accounting',
        )
        self.coupon = CouponCode.objects.create(
            code='BUILD-A',
            discount_percent=10,
            usage_limit=5,
            used_count=0,
            reserved_count=0,
            valid_from=timezone.now() - timedelta(days=1),
            valid_to=timezone.now() + timedelta(days=1),
        )
        self.session = PaymentSession.objects.create(
            user=self.user,
            session_key=f'BUILD-A-{uuid.uuid4().hex[:8]}',
            payment_method=Order.PaymentMethod.SEP,
            address_data={'full_name': 'Coupon Accounting'},
            items_data=[],
            total_price=100000,
            final_price=100000,
            coupon=self.coupon,
        )
        self.order = Order.objects.create(
            user=self.user,
            order_number=f'BUILD-A-RP-{uuid.uuid4().hex[:8].upper()}',
            full_name='Coupon Accounting',
            phone_number='09120008881',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            final_price=100000,
            total_price=100000,
            coupon=self.coupon,
        )

    def make_reserved(self, *, coupon=None, session=None, authority=True, **kwargs):
        reservation = CouponReservation(
            coupon=coupon or self.coupon,
            session=session or self.session,
            status=CouponReservation.Status.RESERVED,
            origin=CouponReservation.Origin.CHECKOUT,
            is_accounting_authority=authority,
            expires_at=kwargs.pop('expires_at', timezone.now() + timedelta(hours=1)),
            grace_until=kwargs.pop('grace_until', None),
            **kwargs,
        )
        reservation._apply_authority_keys()
        reservation.full_clean()
        reservation.save()
        return reservation


class CheckoutReservationBuildBTests(CouponAccountingServiceTestCase):
    @override_settings(
        COUPON_RESERVATIONS_ENABLED=True,
        COUPON_RESERVATION_TTL_MINUTES=60,
        PAYMENT_SESSION_EXPIRY_MINUTES=60,
    )
    def test_exact_60_minute_expiry_and_zero_grace(self):
        result = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(result.action, 'reservation_created')
        reservation = result.reservation

        expected = self.session.created_at + timedelta(minutes=60)
        self.assertEqual(reservation.expires_at, expected)
        self.assertEqual(reservation.grace_until, expected)

        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(self.coupon.used_count, 0)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_matching_replay_is_noop_even_at_capacity_limit(self):
        first = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.coupon.used_count = 4
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['used_count', 'reserved_count'])

        replay = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(replay.action, 'reservation_already_exists')
        self.assertEqual(replay.reservation.pk, first.reservation.pk)

        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.used_count, 4)
        self.assertEqual(self.coupon.reserved_count, 1)

    @override_settings(COUPON_RESERVATIONS_ENABLED=False)
    def test_disabled_flag_rejects_new_reservation(self):
        result = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(result.action, 'reservations_disabled')
        self.assertFalse(CouponReservation.objects.filter(session=self.session).exists())
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 0)

    @override_settings(COUPON_RESERVATIONS_ENABLED=False)
    def test_disabled_flag_preserves_matching_reservation_replay(self):
        with override_settings(COUPON_RESERVATIONS_ENABLED=True):
            first = create_checkout_reservation(self.session.pk, self.coupon.pk)
        replay = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(replay.action, 'reservation_already_exists')
        self.assertEqual(replay.reservation.pk, first.reservation.pk)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_terminal_reservation_is_not_reactivated(self):
        first = create_checkout_reservation(self.session.pk, self.coupon.pk)
        first.reservation.status = CouponReservation.Status.RELEASED
        first.reservation.released_at = timezone.now()
        first.reservation.save(update_fields=['status', 'released_at'])

        replay = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(replay.action, 'terminal_reservation')
        self.assertEqual(replay.reservation.status, CouponReservation.Status.RELEASED)
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 1)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_frozen_coupon_rejected(self):
        self.coupon.is_accounting_frozen = True
        self.coupon.save(update_fields=['is_accounting_frozen'])
        with self.assertRaises(CouponAccountingConflict):
            create_checkout_reservation(self.session.pk, self.coupon.pk)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_coupon_valid_to_must_cover_reservation_window(self):
        self.coupon.valid_to = timezone.now() + timedelta(minutes=30)
        self.coupon.save(update_fields=['valid_to'])
        with self.assertRaises(CouponAccountingConflict):
            create_checkout_reservation(self.session.pk, self.coupon.pk)

    @override_settings(COUPON_RESERVATIONS_ENABLED=True)
    def test_capacity_last_slot_and_over_limit(self):
        self.coupon.used_count = 4
        self.coupon.reserved_count = 0
        self.coupon.save(update_fields=['used_count', 'reserved_count'])

        result = create_checkout_reservation(self.session.pk, self.coupon.pk)
        self.assertEqual(result.action, 'reservation_created')
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.used_count + self.coupon.reserved_count, 5)

        second_session = PaymentSession.objects.create(
            user=self.user,
            session_key='BUILD-B-SECOND',
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
            coupon=self.coupon,
        )
        with self.assertRaises(CouponAccountingConflict):
            create_checkout_reservation(second_session.pk, self.coupon.pk)

        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.used_count + self.coupon.reserved_count, 5)


class AccountingValidatorTests(CouponAccountingServiceTestCase):
    def test_accounting_invariant_and_admission_are_separate(self):
        self.coupon.used_count = 4
        self.coupon.reserved_count = 1
        self.assertEqual(self.coupon.used_count + self.coupon.reserved_count, 5)
        validate_accounting_invariant(self.coupon)
        with self.assertRaises(CouponAccountingConflict):
            validate_accounting_admission(self.coupon)

        self.coupon.reserved_count = 0
        validate_accounting_admission(self.coupon)

    def test_above_limit_is_mismatch_not_repaired(self):
        self.coupon.used_count = 5
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['used_count', 'reserved_count'])
        with self.assertRaises(CouponAccountingMismatch):
            validate_accounting_invariant(self.coupon)
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.used_count, 5)
        self.assertEqual(self.coupon.reserved_count, 1)


class BaselineEstablishmentTests(CouponAccountingServiceTestCase):
    def test_zero_use_baseline_is_write_once_and_idempotent(self):
        first = establish_coupon_accounting_baseline(
            self.coupon.pk,
            source='backfill',
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
            actor_label='baseline test',
        )
        self.assertEqual(first.action, 'baseline_established')
        self.coupon.refresh_from_db()
        self.assertIsNotNone(self.coupon.legacy_baseline_established_at)

        second = establish_coupon_accounting_baseline(self.coupon.pk, source='backfill')
        self.assertEqual(second.action, 'baseline_already_established')
        self.coupon.refresh_from_db()
        self.assertEqual(CouponAccountingAuditLog.objects.count(), 1)

    def test_invalid_baseline_source_is_rejected(self):
        with self.assertRaises(CouponAccountingMismatch):
            establish_coupon_accounting_baseline(self.coupon.pk, source='invented')
        self.coupon.refresh_from_db()
        self.assertIsNone(self.coupon.legacy_baseline_established_at)

    def test_counted_authority_blocks_baseline_without_counter_repair(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])
        reservation.counted_in_used_count = False
        reservation.save(update_fields=['counted_in_used_count'])

        before_used = self.coupon.used_count
        before_reserved = self.coupon.reserved_count
        result = establish_coupon_accounting_baseline(self.coupon.pk, source='backfill')
        self.assertEqual(result.action, 'baseline_blocked')
        self.assertIsNotNone(result.case)

        self.coupon.refresh_from_db()
        self.assertIsNone(self.coupon.legacy_baseline_established_at)
        self.assertEqual(self.coupon.used_count, before_used)
        self.assertEqual(self.coupon.reserved_count, before_reserved)


class ConsumptionTests(CouponAccountingServiceTestCase):
    def test_exact_expiry_is_not_consumable(self):
        reservation = self.make_reserved(expires_at=timezone.now())
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        with mock.patch('apps.orders.coupon_accounting.timezone.now', return_value=timezone.now()):
            with self.assertRaises(CouponAccountingConflict):
                consume_reservation(reservation.pk, order_id=self.order.pk)

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)

    def test_consume_transfers_reserved_to_used_once(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = consume_reservation(reservation.pk, order_id=self.order.pk)
        self.assertEqual(result.action, 'consumed')

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.CONSUMED)
        self.assertEqual(reservation.order_id, self.order.pk)
        self.assertTrue(reservation.counted_in_used_count)
        self.assertEqual(self.coupon.reserved_count, 0)
        self.assertEqual(self.coupon.used_count, 1)

        replay = consume_reservation(reservation.pk, order_id=self.order.pk)
        self.assertEqual(replay.action, 'already_consumed')
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 0)
        self.assertEqual(self.coupon.used_count, 1)

    def test_consumed_with_different_order_is_mismatch(self):
        reservation = self.make_reserved()
        reservation.status = CouponReservation.Status.CONSUMED
        reservation.order = self.order
        reservation.consumed_at = timezone.now()
        reservation.counted_in_used_count = True
        reservation.counted_at = reservation.consumed_at
        reservation.save(update_fields=['status', 'order', 'consumed_at', 'counted_in_used_count', 'counted_at'])

        other = Order.objects.create(
            user=self.user,
            order_number=f'BUILD-A-RP-{uuid.uuid4().hex[:8].upper()}',
            full_name='Coupon Accounting',
            phone_number='09120008881',
            province='Tehran',
            city='Tehran',
            address='Street 2',
            final_price=100000,
            total_price=100000,
        )
        with self.assertRaises(CouponAccountingMismatch):
            consume_reservation(reservation.pk, order_id=other.pk)

    def test_usage_limit_block_opens_case_without_counter_change(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.used_count = 5
        self.coupon.save(update_fields=['reserved_count', 'used_count'])

        with self.assertRaises(CouponAccountingMismatch):
            consume_reservation(reservation.pk, order_id=self.order.pk)
        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(self.coupon.used_count, 5)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)


class ReleaseTests(CouponAccountingServiceTestCase):
    def test_release_releases_reserved_and_preserves_authority_keys(self):
        reservation = self.make_reserved()
        session_key = reservation.accounting_session_key
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = release_reservation(reservation.pk, reason='session_failed')
        self.assertEqual(result.action, 'released')

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.RELEASED)
        self.assertEqual(reservation.accounting_session_key, session_key)
        self.assertEqual(self.coupon.reserved_count, 0)
        self.assertEqual(self.coupon.used_count, 0)

        replay = release_reservation(reservation.pk, reason='session_failed')
        self.assertEqual(replay.action, 'already_released')

    def test_consumed_cannot_be_released(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])
        consume_reservation(reservation.pk, order_id=self.order.pk)
        with self.assertRaises(CouponAccountingConflict):
            release_reservation(reservation.pk, reason='session_failed')


class ExpiryTests(CouponAccountingServiceTestCase):
    def test_expiry_uses_persisted_grace_timestamp_and_is_idempotent(self):
        now = timezone.now()
        reservation = self.make_reserved(grace_until=now - timedelta(seconds=1))
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = expire_reservation(reservation.pk)
        self.assertEqual(result.action, 'expired')
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.EXPIRED)
        self.assertEqual(reservation.accounting_session_key, f'session:{self.session.pk}')
        self.assertEqual(self.coupon.reserved_count, 0)

        replay = expire_reservation(reservation.pk)
        self.assertEqual(replay.action, 'already_expired')

    def test_expiry_before_timestamp_is_noop(self):
        now = timezone.now()
        reservation = self.make_reserved(grace_until=now + timedelta(seconds=30))
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = expire_reservation(reservation.pk)
        self.assertEqual(result.action, 'not_expired')
        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)

    def test_due_expiry_batch_uses_reservation_grace_timestamp_only(self):
        now = timezone.now()
        reservation = self.make_reserved(grace_until=now - timedelta(minutes=1))
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = expire_due_reservations(limit=100)
        self.assertEqual(result['expired'], 1)
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.EXPIRED)
        self.assertEqual(self.coupon.reserved_count, 0)


class LatePaymentReconciliationBuildBTests(CouponAccountingServiceTestCase):
    def test_late_payment_creates_case_and_append_only_evidence(self):
        from apps.orders.reconciliation import record_late_coupon_payment

        reservation = self.make_reserved(expires_at=timezone.now() - timedelta(minutes=1))
        case = record_late_coupon_payment(
            self.session,
            reservation,
            provider='sep',
            provider_reference='REF-LATE-1',
        )

        self.assertEqual(case.case_type, PaymentReconciliationCase.CaseType.LATE_PAYMENT_AFTER_TERMINAL_RESERVATION)
        self.assertEqual(case.status, PaymentReconciliationCase.Status.OPEN)
        self.assertEqual(case.coupon_reservation_id, reservation.pk)
        self.assertEqual(FinancialEvidence.objects.filter(reconciliation_case=case).count(), 1)

        replay = record_late_coupon_payment(
            self.session,
            reservation,
            provider='sep',
            provider_reference='REF-LATE-1',
        )
        self.assertEqual(replay.pk, case.pk)
        self.assertEqual(FinancialEvidence.objects.filter(reconciliation_case=case).count(), 1)

    def test_duplicate_authority_opens_mismatch_and_creates_no_reservation(self):
        first = self.make_reserved()
        second = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            status=CouponReservation.Status.RESERVED,
            origin=CouponReservation.Origin.CHECKOUT,
            is_accounting_authority=True,
            expires_at=timezone.now() + timedelta(minutes=60),
            grace_until=timezone.now() + timedelta(minutes=60),
        )
        second._apply_authority_keys()
        with self.assertRaises(ValidationError):
            second.full_clean()

        self.coupon.refresh_from_db()
        self.assertEqual(CouponReservation.objects.filter(session=self.session).count(), 1)
        self.assertEqual(self.coupon.reserved_count, 0)


class TransactionRollbackTests(CouponAccountingServiceTestCase):
    def assert_no_partial_audit(self):
        self.assertEqual(CouponAccountingAuditLog.objects.count(), 0)
        self.assertEqual(CouponAccountingCase.objects.count(), 0)

    def test_consumption_audit_failure_rolls_back_all_mutations(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        with mock.patch.object(CouponAccountingAuditLog, 'append', side_effect=RuntimeError('forced audit failure')):
            with self.assertRaises(RuntimeError):
                consume_reservation(reservation.pk, order_id=self.order.pk)

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.order_id)
        self.assertIsNone(reservation.consumed_at)
        self.assertFalse(reservation.counted_in_used_count)
        self.assert_no_partial_audit()

    def test_consumption_reservation_save_failure_rolls_back_counters(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        original_save = CouponReservation.save

        def failing_save(instance, *args, **kwargs):
            if instance.pk == reservation.pk:
                raise RuntimeError('forced reservation save failure')
            return original_save(instance, *args, **kwargs)

        with mock.patch.object(CouponReservation, 'save', failing_save):
            with self.assertRaises(RuntimeError):
                consume_reservation(reservation.pk, order_id=self.order.pk)

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.order_id)
        self.assertIsNone(reservation.consumed_at)
        self.assertFalse(reservation.counted_in_used_count)
        self.assert_no_partial_audit()

    def test_release_audit_failure_rolls_back_all_mutations(self):
        reservation = self.make_reserved()
        session_key = reservation.accounting_session_key
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        with mock.patch.object(CouponAccountingAuditLog, 'append', side_effect=RuntimeError('forced audit failure')):
            with self.assertRaises(RuntimeError):
                release_reservation(reservation.pk, reason='session_failed')

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.released_at)
        self.assertEqual(reservation.release_reason, '')
        self.assertEqual(reservation.accounting_session_key, session_key)
        self.assert_no_partial_audit()

    def test_release_reservation_save_failure_rolls_back_counters(self):
        reservation = self.make_reserved()
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        original_save = CouponReservation.save

        def failing_save(instance, *args, **kwargs):
            if instance.pk == reservation.pk:
                raise RuntimeError('forced reservation save failure')
            return original_save(instance, *args, **kwargs)

        with mock.patch.object(CouponReservation, 'save', failing_save):
            with self.assertRaises(RuntimeError):
                release_reservation(reservation.pk, reason='session_failed')

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.released_at)
        self.assertEqual(reservation.release_reason, '')
        self.assert_no_partial_audit()

    def test_expiry_audit_failure_rolls_back_all_mutations(self):
        now = timezone.now()
        reservation = self.make_reserved(grace_until=now - timedelta(seconds=1))
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])
        session_key = reservation.accounting_session_key

        with mock.patch.object(CouponAccountingAuditLog, 'append', side_effect=RuntimeError('forced audit failure')):
            with self.assertRaises(RuntimeError):
                expire_reservation(reservation.pk)

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.expired_at)
        self.assertEqual(reservation.accounting_session_key, session_key)
        self.assert_no_partial_audit()

    def test_expiry_reservation_save_failure_rolls_back_counters(self):
        now = timezone.now()
        reservation = self.make_reserved(grace_until=now - timedelta(seconds=1))
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        original_save = CouponReservation.save

        def failing_save(instance, *args, **kwargs):
            if instance.pk == reservation.pk:
                raise RuntimeError('forced reservation save failure')
            return original_save(instance, *args, **kwargs)

        with mock.patch.object(CouponReservation, 'save', failing_save):
            with self.assertRaises(RuntimeError):
                expire_reservation(reservation.pk)

        self.coupon.refresh_from_db()
        reservation.refresh_from_db()
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 1))
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertIsNone(reservation.expired_at)
        self.assert_no_partial_audit()

    def test_baseline_audit_failure_rolls_back_baseline_fields(self):
        original_established = self.coupon.legacy_baseline_established_at
        original_source = self.coupon.legacy_baseline_source

        with mock.patch.object(CouponAccountingAuditLog, 'append', side_effect=RuntimeError('forced audit failure')):
            with self.assertRaises(RuntimeError):
                establish_coupon_accounting_baseline(
                    self.coupon.pk,
                    source='backfill',
                    actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
                )

        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.legacy_baseline_established_at, original_established)
        self.assertEqual(self.coupon.legacy_baseline_source, original_source)
        self.assertEqual((self.coupon.used_count, self.coupon.reserved_count), (0, 0))
        self.assert_no_partial_audit()

    def test_append_accounting_audit_is_append_only(self):
        log = append_accounting_audit(
            coupon=self.coupon,
            event=CouponAccountingAuditLog.Event.CASE_OPENED,
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
            actor_label='test',
            reason='test audit',
        )
        self.assertEqual(CouponAccountingAuditLog.objects.count(), 1)
        with self.assertRaises(ValidationError):
            log.save()
        with self.assertRaises(ValidationError):
            log.delete()
        with self.assertRaises(ValidationError):
            CouponAccountingAuditLog.objects.filter(pk=log.pk).update(reason='changed')

    def test_authority_key_validation_accepts_session_and_rejects_wrong_key(self):
        reservation = self.make_reserved()

        from apps.orders.coupon_accounting import validate_authority_keys
        validate_authority_keys(reservation)

        reservation.accounting_session_key = 'session:wrong'
        with self.assertRaises(CouponAccountingMismatch):
            validate_authority_keys(reservation)
