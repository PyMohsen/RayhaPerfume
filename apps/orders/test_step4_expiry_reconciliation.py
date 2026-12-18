"""Stage 2 Step 4: hardened coupon expiry and payment reconciliation."""

import threading
from datetime import timedelta
from io import StringIO
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.db import connections, transaction
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.orders.coupon_accounting import (
    consume_reservation,
    expire_due,
    expire_due_reservations,
    expire_reservation,
    release_reservation,
)
from apps.orders.models import (
    CouponAccountingAuditLog,
    CouponAccountingCase,
    CouponCode,
    CouponReservation,
    DirectPayment,
    FinancialEvidence,
    Order,
    PaymentReconciliationCase,
    PaymentResultGrant,
    PaymentSession,
)
from apps.orders.reconciliation import (
    ReconcileResult,
    expire_stale_unverified_session,
    reconcile_pending_sessions,
    reconcile_pending_direct_payment,
    reconcile_session,
)
from apps.orders.snapshot import build_canonical_snapshot_content, create_active_snapshot
from apps.orders.torobpay import TorobPayTimeoutError
from apps.products.models import Gender, Perfume, PerfumeVariant

User = get_user_model()


class Step4Base(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            phone_number='09120000041', password='pass1234'
        )
        self.gender = Gender.objects.create(name='Step4', slug='step4')
        self.perfume = Perfume.objects.create(
            name='Step4', name_en='Step4', slug='step4', gender=self.gender
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume, size=50, price=100000, stock=10
        )
        self.coupon = CouponCode.objects.create(
            code='STEP4',
            discount_percent=10,
            usage_limit=10,
            used_count=0,
            reserved_count=0,
            valid_from=timezone.now() - timedelta(days=1),
            valid_to=timezone.now() + timedelta(days=1),
        )
        self._seq = 0

    def _addr(self):
        return {
            'full_name': 'Step Four',
            'phone_number': '09123456789',
            'province': 'Tehran',
            'city': 'Tehran',
            'address': 'Street',
            'postal_code': '1234567890',
        }

    def _items(self):
        return [
            {
                'variant_id': self.variant.id,
                'perfume_name': 'Step4',
                'size': 50,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }
        ]

    def make_session(self, **kwargs):
        self._seq += 1
        defaults = dict(
            user=self.user,
            session_key=kwargs.pop('session_key', f'RP-S4-{self._seq}'),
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

    def make_reservation(self, *, session, coupon=None, authority=True, **kwargs):
        reservation = CouponReservation(
            coupon=coupon or self.coupon,
            session=session,
            status=kwargs.pop('status', CouponReservation.Status.RESERVED),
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

    def attach_snapshot(self, session):
        content = build_canonical_snapshot_content(
            payment_method=session.payment_method,
            address=session.address_data,
            items=session.items_data,
            total_price_toman=session.total_price,
            discount_amount_toman=session.discount_amount,
            coupon_discount_toman=session.coupon_discount,
            shipping_cost_toman=session.shipping_cost,
            final_price_toman=session.final_price,
            coupon=None,
        )
        return create_active_snapshot(session, content=content)

    def make_order(self, **kwargs):
        self._seq += 1
        defaults = dict(
            user=self.user,
            order_number=f'RP-S4-ORD-{self._seq}',
            full_name='Step Four',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='Street',
            final_price=100000,
            total_price=100000,
        )
        defaults.update(kwargs)
        return Order.objects.create(**defaults)

    def age_session(self, session, minutes):
        PaymentSession.objects.filter(pk=session.pk).update(
            created_at=timezone.now() - timedelta(minutes=minutes)
        )
        session.refresh_from_db()
        return session


class ExpireDueTests(Step4Base):
    def test_expire_due_expires_only_due_authority_reservations(self):
        now = timezone.now()
        due = self.make_reservation(
            session=self.make_session(), grace_until=now - timedelta(seconds=1)
        )
        future = self.make_reservation(
            session=self.make_session(), grace_until=now + timedelta(minutes=5)
        )
        non_authority = self.make_reservation(
            session=self.make_session(),
            authority=False,
            grace_until=now - timedelta(seconds=1),
        )
        consumed = self.make_reservation(
            session=self.make_session(),
            status=CouponReservation.Status.CONSUMED,
            consumed_at=now,
            counted_in_used_count=True,
            grace_until=now - timedelta(seconds=1),
        )
        self.coupon.reserved_count = 3
        self.coupon.save(update_fields=['reserved_count'])

        report = expire_due(now=now, batch_size=100)

        self.assertEqual(report.expired, 1)
        due.refresh_from_db()
        future.refresh_from_db()
        non_authority.refresh_from_db()
        consumed.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(due.status, CouponReservation.Status.EXPIRED)
        self.assertEqual(due.release_reason, 'session_expired')
        self.assertIsNotNone(due.expired_at)
        self.assertEqual(future.status, CouponReservation.Status.RESERVED)
        self.assertEqual(non_authority.status, CouponReservation.Status.RESERVED)
        self.assertEqual(consumed.status, CouponReservation.Status.CONSUMED)
        self.assertEqual(self.coupon.reserved_count, 2)
        self.assertTrue(
            CouponAccountingAuditLog.objects.filter(
                reservation=due,
                event=CouponAccountingAuditLog.Event.RESERVATION_EXPIRED,
            ).exists()
        )

        replay = expire_reservation(due.pk)
        self.assertEqual(replay.action, 'already_expired')
        self.coupon.refresh_from_db()
        self.assertEqual(self.coupon.reserved_count, 2)

    def test_expire_due_linked_order_opens_one_case_without_mutation(self):
        now = timezone.now()
        session = self.make_session()
        order = self.make_order()
        session.order = order
        session.save(update_fields=['order'])
        reservation = self.make_reservation(
            session=session, order=order, grace_until=now - timedelta(seconds=1)
        )
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        first = expire_due(now=now, batch_size=100)
        second = expire_due(now=now, batch_size=100)

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(first.expired, 0)
        self.assertEqual(second.expired, 0)
        cases = CouponAccountingCase.objects.filter(
            subject_reservation=reservation,
            case_type=CouponAccountingCase.CaseType.RESERVATION_STATE_CONFLICT,
        )
        self.assertEqual(cases.count(), 1)
        self.assertIn(reservation.pk, first.case_ids)
        self.assertTrue(
            CouponAccountingAuditLog.objects.filter(
                reservation=reservation,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
            ).exists()
        )

    def test_expire_due_completed_session_opens_conflict_case(self):
        now = timezone.now()
        session = self.make_session(status=PaymentSession.Status.COMPLETED)
        reservation = self.make_reservation(
            session=session, grace_until=now - timedelta(seconds=1)
        )
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        report = expire_due(now=now, batch_size=100)

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(report.expired, 0)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertTrue(
            CouponAccountingCase.objects.filter(
                subject_reservation=reservation,
                case_type=CouponAccountingCase.CaseType.RESERVATION_STATE_CONFLICT,
            ).exists()
        )

    def test_expire_due_isolates_one_candidate_failure(self):
        now = timezone.now()
        first = self.make_reservation(
            session=self.make_session(), grace_until=now - timedelta(seconds=2)
        )
        second = self.make_reservation(
            session=self.make_session(), grace_until=now - timedelta(seconds=1)
        )
        self.coupon.reserved_count = 2
        self.coupon.save(update_fields=['reserved_count'])

        with patch(
            'apps.orders.coupon_accounting.validate_authority_keys',
            side_effect=[RuntimeError('forced candidate failure'), None],
        ):
            report = expire_due(now=now, batch_size=100)

        first.refresh_from_db()
        second.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(len(report.errors), 1)
        self.assertEqual(report.expired, 1)
        self.assertEqual(first.status, CouponReservation.Status.RESERVED)
        self.assertEqual(second.status, CouponReservation.Status.EXPIRED)
        self.assertEqual(self.coupon.reserved_count, 1)

    def test_expire_reservation_honours_grace_window(self):
        reservation = self.make_reservation(
            session=self.make_session(),
            grace_until=timezone.now() + timedelta(minutes=5),
        )
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = expire_reservation(reservation.pk)

        reservation.refresh_from_db()
        self.assertEqual(result.action, 'not_expired')
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)

    def test_expire_due_reservations_wrapper_returns_counts(self):
        self.make_reservation(
            session=self.make_session(), grace_until=timezone.now() - timedelta(seconds=1)
        )
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = expire_due_reservations(limit=100)

        self.assertEqual(result['expired'], 1)
        self.assertIn('skipped', result)
        self.assertIn('cases', result)


class _SettledTorobService:
    mock_enabled = False

    def get_status(self, token):
        return {'status': 'SETTLE', 'amount': 1000000, 'transactionId': 'TOROB-OK'}


class _TerminalTorobService:
    mock_enabled = False

    def get_status(self, token):
        return {'status': 'FAILED', 'amount': 1000000, 'transactionId': ''}


class _TimeoutTorobService:
    mock_enabled = False

    def get_status(self, token):
        raise TorobPayTimeoutError('provider timeout')


class ReconcileSessionTests(Step4Base):
    def _torob_session(self, **kwargs):
        defaults = dict(
            payment_method=Order.PaymentMethod.TOROBPAY,
            torob_payment_token='torob-token',
        )
        defaults.update(kwargs)
        return self.make_session(**defaults)

    def test_success_finalizes_once_and_replay_is_idempotent(self):
        session = self._torob_session()
        self.attach_snapshot(session)

        first = reconcile_session(session.pk, torobpay_service_cls=_SettledTorobService)
        second = reconcile_session(session.pk, torobpay_service_cls=_SettledTorobService)

        self.assertEqual(first.outcome, 'completed')
        self.assertEqual(second.outcome, 'completed')
        self.assertEqual(first.order.pk, second.order.pk)
        self.assertEqual(Order.objects.count(), 1)
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.stock, 9)

    def test_definitive_failure_releases_reserved_authority_and_revokes_grants(self):
        session = self._torob_session()
        reservation = self.make_reservation(session=session)
        grant = PaymentResultGrant.objects.create(session=session)
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        result = reconcile_session(
            session.pk, torobpay_service_cls=_TerminalTorobService
        )

        session.refresh_from_db()
        reservation.refresh_from_db()
        grant.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(result.outcome, 'failed')
        self.assertEqual(session.status, PaymentSession.Status.FAILED)
        self.assertEqual(reservation.status, CouponReservation.Status.RELEASED)
        self.assertEqual(
            reservation.release_reason, CouponReservation.ReleaseReason.SESSION_FAILED
        )
        self.assertEqual(self.coupon.reserved_count, 0)
        self.assertIsNotNone(grant.revoked_at)
        self.assertTrue(
            FinancialEvidence.objects.filter(session=session).exists()
        )

    def test_unknown_outcome_keeps_pending_and_deduplicates_evidence(self):
        session = self._torob_session()
        reservation = self.make_reservation(session=session)
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        for _ in range(2):
            result = reconcile_session(
                session.pk, torobpay_service_cls=_TimeoutTorobService
            )
            self.assertEqual(result.outcome, 'pending')

        session.refresh_from_db()
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(FinancialEvidence.objects.filter(session=session).count(), 1)

    def test_stale_unknown_opens_provider_status_unavailable_case(self):
        session = self.age_session(self._torob_session(), minutes=120)

        result = reconcile_session(
            session.pk,
            torobpay_service_cls=_TimeoutTorobService,
            expire_after_minutes=60,
        )

        session.refresh_from_db()
        self.assertEqual(result.outcome, 'pending')
        self.assertEqual(result.detail_code, 'provider_timeout')
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertTrue(
            PaymentReconciliationCase.objects.filter(
                session=session,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_UNAVAILABLE,
                status=PaymentReconciliationCase.Status.OPEN,
            ).exists()
        )

    def test_batch_isolates_session_errors(self):
        self.age_session(self._torob_session(), minutes=5)
        self.age_session(self._torob_session(), minutes=5)
        completed = ReconcileResult(outcome='completed')

        with patch(
            'apps.orders.reconciliation.reconcile_session',
            side_effect=[RuntimeError('boom'), completed],
        ):
            stats = reconcile_pending_sessions(batch_size=10)

        self.assertEqual(stats['checked'], 2)
        self.assertEqual(stats['errors'], 1)
        self.assertEqual(stats['completed'], 1)

    def test_dry_run_batch_makes_no_provider_calls_or_writes(self):
        session = self.age_session(self._torob_session(), minutes=5)

        with patch(
            'apps.orders.reconciliation.reconcile_session'
        ) as mocked:
            stats = reconcile_pending_sessions(batch_size=10, dry_run=True)

        mocked.assert_not_called()
        session.refresh_from_db()
        self.assertEqual(stats['checked'], 1)
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertFalse(FinancialEvidence.objects.filter(session=session).exists())


class StaleSessionPolicyTests(Step4Base):
    def _stale_sep_session(self, *, with_reservation=True):
        session = self.make_session(payment_method=Order.PaymentMethod.SEP)
        session = self.age_session(session, minutes=120)
        reservation = None
        if with_reservation:
            reservation = self.make_reservation(session=session)
            self.coupon.reserved_count = 1
            self.coupon.save(update_fields=['reserved_count'])
        return session, reservation

    def test_retain_policy_keeps_pending_and_one_case(self):
        session, reservation = self._stale_sep_session()

        first = expire_stale_unverified_session(
            session.pk, policy='retain', actor_label='test'
        )
        second = expire_stale_unverified_session(
            session.pk, policy='retain', actor_label='test'
        )

        session.refresh_from_db()
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(first, 'retained')
        self.assertEqual(second, 'retained')
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)
        self.assertEqual(
            PaymentReconciliationCase.objects.filter(
                session=session,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_UNAVAILABLE,
            ).count(),
            1,
        )

    def test_expire_local_requires_authoritative_evidence(self):
        session, reservation = self._stale_sep_session()

        outcome = expire_stale_unverified_session(
            session.pk, policy='expire_local', actor_label='test'
        )

        session.refresh_from_db()
        self.assertEqual(outcome, 'evidence_required')
        self.assertEqual(session.status, PaymentSession.Status.PENDING)

        staff = User.objects.create_user(
            phone_number='09120000042',
            password='pass1234',
            is_staff=True,
            is_superuser=True,
        )
        evidence = FinancialEvidence.append(
            session=session,
            kind=FinancialEvidence.Kind.PROVIDER_STATEMENT,
            provider='sep',
            provider_reference='BANK-NO-CAPTURE',
            amount_rial=None,
            currency='IRR',
            payload={
                'session_id': session.pk,
                'statement_reference': 'BANK-NO-CAPTURE',
            },
            observed_at=timezone.now(),
            created_by=staff,
            actor_label='authorized staff',
        )

        outcome = expire_stale_unverified_session(
            session.pk,
            policy='expire_local',
            actor_label='staff-user',
            actor=staff,
            evidence=evidence,
        )

        session.refresh_from_db()
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(outcome, 'expired_local')
        self.assertEqual(session.status, PaymentSession.Status.FAILED)
        self.assertEqual(reservation.status, CouponReservation.Status.RELEASED)
        self.assertEqual(self.coupon.reserved_count, 0)
        self.assertTrue(FinancialEvidence.objects.filter(session=session).exists())

    def test_expire_local_never_expires_linked_order(self):
        session, reservation = self._stale_sep_session()
        order = self.make_order()
        session.order = order
        session.save(update_fields=['order'])

        outcome = expire_stale_unverified_session(
            session.pk,
            policy='expire_local',
            actor_label='test',
        )

        session.refresh_from_db()
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(outcome, 'linked_order')
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)

    def test_expire_local_never_expires_completed_session(self):
        session, reservation = self._stale_sep_session()
        PaymentSession.objects.filter(pk=session.pk).update(
            status=PaymentSession.Status.COMPLETED
        )

        outcome = expire_stale_unverified_session(
            session.pk,
            policy='expire_local',
            actor_label='test',
        )

        session.refresh_from_db()
        self.assertEqual(outcome, 'not_pending')
        self.assertEqual(session.status, PaymentSession.Status.COMPLETED)

    def test_invalid_policy_is_rejected(self):
        session, _ = self._stale_sep_session(with_reservation=False)
        with self.assertRaises(ImproperlyConfigured):
            expire_stale_unverified_session(
                session.pk, policy='anything', actor_label='test'
            )

    def test_free_form_attestation_is_not_authorization(self):
        session, reservation = self._stale_sep_session()

        outcome = expire_stale_unverified_session(
            session.pk,
            policy='expire_local',
            actor_label='staff-user',
            evidence={'staff_attestation': 'bank statement'},
        )

        session.refresh_from_db()
        reservation.refresh_from_db()
        self.coupon.refresh_from_db()
        self.assertEqual(outcome, 'evidence_required')
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertEqual(reservation.status, CouponReservation.Status.RESERVED)
        self.assertEqual(self.coupon.reserved_count, 1)

    def test_direct_payment_expiry_zero_disables_age_expiry(self):
        payment = DirectPayment.objects.create(
            user=self.user,
            payment_method=Order.PaymentMethod.SEP,
            amount=100000,
            status=DirectPayment.Status.PENDING,
        )
        payment.created_at = timezone.now() - timedelta(days=30)
        payment.save(update_fields=['created_at'])

        outcome, _, _ = reconcile_pending_direct_payment(
            payment,
            expire_after_minutes=0,
        )

        payment.refresh_from_db()
        self.assertEqual(outcome, 'pending')
        self.assertEqual(payment.status, DirectPayment.Status.PENDING)


@override_settings(
    STALE_UNVERIFIED_SESSION_POLICY='retain',
    PAYMENT_RECONCILIATION_MIN_AGE_MINUTES=2,
    PAYMENT_RECONCILIATION_MAX_AGE_MINUTES=1440,
)
class Step4CommandTests(Step4Base):
    def test_expire_coupon_reservations_command_dry_run_and_limit(self):
        first = self.make_reservation(
            session=self.make_session(), grace_until=timezone.now() - timedelta(minutes=2)
        )
        second = self.make_reservation(
            session=self.make_session(), grace_until=timezone.now() - timedelta(minutes=1)
        )
        self.coupon.reserved_count = 2
        self.coupon.save(update_fields=['reserved_count'])

        out = StringIO()
        call_command('expire_coupon_reservations', '--dry-run', stdout=out)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertIn('would be processed', out.getvalue())
        self.assertEqual(first.status, CouponReservation.Status.RESERVED)
        self.assertEqual(second.status, CouponReservation.Status.RESERVED)

        out = StringIO()
        call_command('expire_coupon_reservations', '--limit', '1', stdout=out)
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(
            [first.status, second.status].count(CouponReservation.Status.EXPIRED), 1
        )
        self.assertIn('expired=1', out.getvalue())

    def test_check_pending_payments_dry_run_makes_no_writes(self):
        session = self.age_session(
            self.make_session(
                payment_method=Order.PaymentMethod.TOROBPAY,
                torob_payment_token='torob-dry',
            ),
            minutes=10,
        )
        due = self.make_reservation(
            session=self.make_session(), grace_until=timezone.now() - timedelta(minutes=2)
        )
        self.coupon.reserved_count = 1
        self.coupon.save(update_fields=['reserved_count'])

        with patch(
            'apps.orders.reconciliation.reconcile_session'
        ) as mocked_session, patch(
            'apps.orders.reconciliation.reconcile_pending_direct_payment'
        ) as mocked_direct:
            out = StringIO()
            call_command('check_pending_payments', '--dry-run', stdout=out)

        mocked_session.assert_not_called()
        mocked_direct.assert_not_called()
        session.refresh_from_db()
        due.refresh_from_db()
        self.assertEqual(session.status, PaymentSession.Status.PENDING)
        self.assertEqual(due.status, CouponReservation.Status.RESERVED)
        self.assertIn('[DRY-RUN]', out.getvalue())

    def test_expire_coupon_reservations_command_rejects_bad_limit(self):
        out = StringIO()
        err = StringIO()
        call_command(
            'expire_coupon_reservations', '--limit', '0', stdout=out, stderr=err
        )
        self.assertIn('--limit must be a positive integer', err.getvalue())


@skipUnless(
    connections['default'].vendor == 'postgresql',
    'PostgreSQL row-lock concurrency test; skipped on SQLite.',
)
class PostgreSQLCouponConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(
            phone_number='09120000991', password='pass1234'
        )
        self.gender = Gender.objects.create(name='PGRace', slug='pg-race')
        self.perfume = Perfume.objects.create(
            name='PGRace', name_en='PGRace', slug='pg-race', gender=self.gender
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume, size=50, price=100000, stock=10
        )
        self.coupon = CouponCode.objects.create(
            code='PGRACE',
            discount_percent=10,
            usage_limit=10,
            used_count=0,
            reserved_count=1,
            valid_from=timezone.now() - timedelta(days=1),
            valid_to=timezone.now() + timedelta(days=1),
        )

    def _make_session_and_reservation(self):
        session = PaymentSession.objects.create(
            user=self.user,
            session_key=f'PG-RACE-{CouponReservation.objects.count() + 1}',
            payment_method=Order.PaymentMethod.SEP,
            address_data={'full_name': 'PG Race', 'phone_number': '09123456789'},
            items_data=[{
                'variant_id': self.variant.pk,
                'perfume_name': 'PGRace',
                'size': 50,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            total_price=100000,
            discount_amount=0,
            coupon_discount=10000,
            shipping_cost=0,
            final_price=90000,
            status=PaymentSession.Status.PENDING,
            coupon=self.coupon,
        )
        reservation = CouponReservation(
            coupon=self.coupon,
            session=session,
            status=CouponReservation.Status.RESERVED,
            origin=CouponReservation.Origin.CHECKOUT,
            is_accounting_authority=True,
            expires_at=timezone.now() - timedelta(minutes=1),
            grace_until=timezone.now() - timedelta(minutes=1),
        )
        reservation._apply_authority_keys()
        reservation.full_clean()
        reservation.save()
        return session, reservation

    def _make_order(self, session):
        return Order.objects.create(
            user=self.user,
            order_number=f'PG-ORDER-{session.pk}',
            full_name='PG Race',
            phone_number='09123456789',
            province='Tehran',
            city='Tehran',
            address='PG Race Street',
            postal_code='1234567890',
            total_price=100000,
            discount_amount=0,
            coupon_discount=10000,
            shipping_cost=0,
            final_price=90000,
            status=Order.Status.PROCESSING,
            payment_method=Order.PaymentMethod.SEP,
            coupon=self.coupon,
        )

    def _assert_coupon_invariants(self):
        self.coupon.refresh_from_db()
        self.assertGreaterEqual(self.coupon.reserved_count, 0)
        self.assertGreaterEqual(self.coupon.used_count, 0)
        self.assertLessEqual(
            self.coupon.reserved_count + self.coupon.used_count,
            self.coupon.usage_limit,
        )

    def test_release_reservation_succeeds_with_nullable_order_join(self):
        _, reservation = self._make_session_and_reservation()

        result = release_reservation(
            reservation.pk,
            reason=CouponReservation.ReleaseReason.SESSION_FAILED,
        )

        self.assertEqual(result.action, 'released')
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, CouponReservation.Status.RELEASED)
        self._assert_coupon_invariants()

    def test_expiry_vs_reservation_consumption_exactly_one_terminal_transition(self):
        session, reservation = self._make_session_and_reservation()
        order = self._make_order(session)
        barrier = threading.Barrier(3)
        results = {}

        def expiry_worker():
            connections['default'].close()
            try:
                with transaction.atomic():
                    barrier.wait(timeout=10)
                    results['expiry'] = expire_reservation(reservation.pk)
            except Exception as exc:
                results['expiry_error'] = repr(exc)
            finally:
                connections['default'].close()

        def consumption_worker():
            connections['default'].close()
            try:
                with transaction.atomic():
                    barrier.wait(timeout=10)
                    results['consumption'] = consume_reservation(
                        reservation.pk,
                        order_id=order.pk,
                    )
            except Exception as exc:
                results['consumption_error'] = repr(exc)
            finally:
                connections['default'].close()

        expiry_thread = threading.Thread(target=expiry_worker)
        consumption_thread = threading.Thread(target=consumption_worker)
        expiry_thread.start()
        consumption_thread.start()
        barrier.wait(timeout=10)
        expiry_thread.join(timeout=30)
        consumption_thread.join(timeout=30)

        self.assertFalse(expiry_thread.is_alive())
        self.assertFalse(consumption_thread.is_alive())

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()

        self.assertIn(reservation.status, {
            CouponReservation.Status.EXPIRED,
            CouponReservation.Status.CONSUMED,
        })
        terminal_events = list(
            CouponAccountingAuditLog.objects.filter(
                reservation=reservation,
                event__in=[
                    CouponAccountingAuditLog.Event.RESERVATION_EXPIRED,
                    CouponAccountingAuditLog.Event.RESERVATION_CONSUMED,
                ],
            ).values_list('event', flat=True)
        )
        self.assertEqual(len(terminal_events), 1)
        self._assert_coupon_invariants()

        if reservation.status == CouponReservation.Status.EXPIRED:
            self.assertEqual(self.coupon.reserved_count, 0)
            self.assertEqual(self.coupon.used_count, 0)
        else:
            self.assertEqual(self.coupon.reserved_count, 0)
            self.assertEqual(self.coupon.used_count, 1)

    def test_two_concurrent_expiry_workers_exactly_one_transition(self):
        _, reservation = self._make_session_and_reservation()
        barrier = threading.Barrier(3)
        results = []

        def expiry_worker(index):
            connections['default'].close()
            try:
                with transaction.atomic():
                    barrier.wait(timeout=10)
                    result = expire_reservation(reservation.pk)
                    results.append((index, result.action))
            except Exception as exc:
                results.append((index, repr(exc)))
            finally:
                connections['default'].close()

        first = threading.Thread(target=expiry_worker, args=(1,))
        second = threading.Thread(target=expiry_worker, args=(2,))
        first.start()
        second.start()
        barrier.wait(timeout=10)
        first.join(timeout=30)
        second.join(timeout=30)

        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())

        reservation.refresh_from_db()
        self.coupon.refresh_from_db()

        actions = [action for _, action in results]
        self.assertEqual(actions.count('expired'), 1)
        self.assertEqual(reservation.status, CouponReservation.Status.EXPIRED)
        self.assertEqual(self.coupon.reserved_count, 0)

        expiry_events = CouponAccountingAuditLog.objects.filter(
            reservation=reservation,
            event=CouponAccountingAuditLog.Event.RESERVATION_EXPIRED,
        ).count()
        self.assertEqual(expiry_events, 1)
        self._assert_coupon_invariants()


class StalePolicySettingsTests(SimpleTestCase):
    def test_missing_environment_policy_is_not_implicit_retain(self):
        import os
        import subprocess
        import sys

        env = os.environ.copy()
        env.pop('STALE_UNVERIFIED_SESSION_POLICY', None)
        env['DJANGO_ENV'] = 'test'
        setup_without_dotenv = (
            'from unittest.mock import patch\n'
            "with patch('dotenv.load_dotenv', return_value=False):\n"
            '    import django\n'
            '    django.setup()\n'
        )
        result = subprocess.run(
            [sys.executable, '-c', setup_without_dotenv],
            cwd=os.getcwd(),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            'STALE_UNVERIFIED_SESSION_POLICY must be explicitly configured',
            result.stderr,
        )
