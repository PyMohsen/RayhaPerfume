"""Stage 1 model/schema tests for the coupon and payment accounting tables.

These tests cover schema shape, model validation, uniqueness, ownership, and
append-only guarantees. They intentionally do not claim concurrency safety:
SQLite's test database cannot prove production locking behaviour.
"""

import uuid
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models.deletion import ProtectedError
from django.forms import modelform_factory
from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import CustomUser
from apps.orders.models import (
    CheckoutSnapshot,
    CouponAccountingAuditLog,
    CouponAccountingCase,
    CouponCode,
    CouponReservation,
    FinancialEvidence,
    InventoryRestorationRecord,
    Order,
    OrderItem,
    PaymentReconciliationCase,
    PaymentRefund,
    PaymentSession,
    PaymentVoid,
    ReturnInspection,
    ReturnInspectionEvidence,
)
from apps.products.models import Perfume, PerfumeVariant


HASH_A = 'a' * 64
HASH_B = 'b' * 64
HASH_C = 'c' * 64


class Stage1SchemaTestCase(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09120001001',
            full_name='Stage One',
        )
        self.coupon = CouponCode.objects.create(
            code='STAGE1',
            discount_percent=10,
            usage_limit=5,
            valid_from=timezone.now() - timedelta(days=1),
            valid_to=timezone.now() + timedelta(days=1),
        )
        self.perfume = Perfume.objects.create(
            name='Schema Perfume',
            slug='schema-perfume',
            brand='Schema',
            description='Schema',
        )
        self.variant = PerfumeVariant.objects.create(
            perfume=self.perfume,
            size=100,
            price=100000,
            stock=10,
            sku='schema-sku',
        )
        self.session = self.make_session('RP-S1-SESSION')
        self.order = self.make_order()

    def make_session(self, key, *, user=None, order=None):
        return PaymentSession.objects.create(
            user=user or self.user,
            session_key=key,
            payment_method=Order.PaymentMethod.SEP,
            address_data={
                'full_name': 'Stage One',
                'phone_number': '09120001001',
                'province': 'Tehran',
                'city': 'Tehran',
                'address': 'Street 1',
                'postal_code': '1234567890',
            },
            items_data=[],
            total_price=100000,
            final_price=100000,
            order=order,
        )

    def make_order(self, *, user=None, number=None):
        return Order.objects.create(
            user=user or self.user,
            order_number=number or f'RP-{uuid.uuid4().hex[:8].upper()}',
            full_name='Stage One',
            phone_number='09120001001',
            province='Tehran',
            city='Tehran',
            address='Street 1',
            postal_code='1234567890',
            total_price=100000,
            final_price=100000,
        )

    def make_snapshot(self, *, session=None, version=1, status=CheckoutSnapshot.Status.ACTIVE,
                      supersedes=None, expected_amount_rial=1000000, **kwargs):
        content = {
            'hash_version': 1,
            'currency': 'IRR',
            'payment_method': 'sep',
            'address': {},
            'items': [{
                'variant_id': 1,
                'perfume_name': 'Schema Perfume',
                'size': 100,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            'total_price_toman': 100000,
            'discount_amount_toman': 0,
            'coupon_discount_toman': 0,
            'shipping_cost_toman': 0,
            'final_price_toman': 100000,
            'coupon': None,
        }
        from apps.orders.snapshot import compute_snapshot_hash
        content_hash = kwargs.pop('content_hash', compute_snapshot_hash(content))
        return CheckoutSnapshot.objects.create(
            session=session or self.session,
            version=version,
            status=status,
            source=CheckoutSnapshot.Source.CHECKOUT,
            supersedes=supersedes,
            expected_amount_rial=expected_amount_rial,
            content=content,
            content_hash=content_hash,
            **kwargs,
        )

    def make_reservation(self, *, session=None, order=None, coupon=None, status=CouponReservation.Status.RESERVED,
                         origin=CouponReservation.Origin.CHECKOUT, authority=True, **kwargs):
        return CouponReservation.objects.create(
            session=session,
            order=order,
            coupon=coupon or self.coupon,
            status=status,
            origin=origin,
            is_accounting_authority=authority,
            **kwargs,
        )

    def make_case(self, *, case_type=CouponAccountingCase.CaseType.LIMIT_CONFLICT,
                  session=None, order=None, coupon=None, subject_reservation=None, **kwargs):
        return CouponAccountingCase.objects.create(
            case_type=case_type,
            session=session if session is not None else self.session,
            order=order,
            coupon=coupon or self.coupon,
            subject_reservation=subject_reservation,
            summary='Schema case',
            **kwargs,
        )

    def make_reconciliation_case(self, *, case_type=PaymentReconciliationCase.CaseType.AMOUNT_MISMATCH,
                                  session=None, order=None, **kwargs):
        return PaymentReconciliationCase.objects.create(
            case_type=case_type,
            session=session if session is not None else self.session,
            order=order,
            summary='Reconciliation case',
            **kwargs,
        )

    def make_refund(self, *, session=None, order=None, resolution_case=None, status=PaymentRefund.Status.REQUESTED,
                    requested_amount_rial=10000, identity_hash=HASH_B, caller_key=None,
                    provider_request_reference=None, **kwargs):
        return PaymentRefund.objects.create(
            session=session or self.session,
            order=order,
            resolution_case=resolution_case,
            status=status,
            requested_amount_rial=requested_amount_rial,
            provider=Order.PaymentMethod.SEP,
            provider_request_reference=(
                provider_request_reference or f'REQ-{uuid.uuid4().hex[:12]}'
            ),
            semantic_request_identity_hash=identity_hash,
            semantic_request_identity_payload={'schema': 1},
            caller_idempotency_key=caller_key,
            **kwargs,
        )

    def make_evidence(self, *, session=None, kind=FinancialEvidence.Kind.PROVIDER_STATUS, **kwargs):
        return FinancialEvidence.append(
            session=session if session is not None else self.session,
            kind=kind,
            payload_hash=HASH_C,
            observed_at=timezone.now(),
            **kwargs,
        )

    def assert_integrity_error(self, callback):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                callback()


class CheckoutSnapshotSchemaTests(Stage1SchemaTestCase):
    def test_active_snapshot_sets_key_and_passes_validation(self):
        snapshot = self.make_snapshot()
        snapshot.full_clean()
        self.assertEqual(snapshot.active_session_key, f'session:{self.session.pk}')
        self.assertEqual(snapshot.status, CheckoutSnapshot.Status.ACTIVE)

    def test_snapshot_rejects_invalid_amount_currency_hash_and_self_supersedes(self):
        snapshot = CheckoutSnapshot(
            session=self.session,
            version=2,
            source=CheckoutSnapshot.Source.CHECKOUT,
            expected_amount_rial=100005,
            content={},
            content_hash=HASH_A,
        )
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

        snapshot.expected_amount_rial = 100000
        snapshot.currency = 'USD'
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

        snapshot.currency = 'IRR'
        snapshot.hash_version = 2
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

        snapshot.hash_version = 1
        snapshot.content_hash = 'short'
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

        saved = self.make_snapshot()
        saved.supersedes_id = saved.pk
        with self.assertRaises(ValidationError):
            saved.full_clean()

    def test_one_active_snapshot_per_session_and_one_successor_per_original(self):
        first = self.make_snapshot(version=1)
        self.assert_integrity_error(lambda: self.make_snapshot(version=2))

        first.status = CheckoutSnapshot.Status.SUPERSEDED
        first.save(update_fields=['status'])
        self.assertIsNone(first.active_session_key)

        second = self.make_snapshot(version=2, supersedes=first)
        self.assertEqual(second.status, CheckoutSnapshot.Status.ACTIVE)

        self.assert_integrity_error(
            lambda: self.make_snapshot(
                version=3,
                status=CheckoutSnapshot.Status.INVALID,
                supersedes=first,
            )
        )

    def test_non_active_snapshots_allow_multiple_null_active_keys(self):
        first = self.make_snapshot(version=1)
        first.status = CheckoutSnapshot.Status.SUPERSEDED
        first.save(update_fields=['status'])
        second = self.make_snapshot(
            version=2,
            status=CheckoutSnapshot.Status.INVALID,
            supersedes=first,
        )
        third = self.make_snapshot(
            version=3,
            status=CheckoutSnapshot.Status.INVALID,
            supersedes=second,
        )
        self.assertIsNone(second.active_session_key)
        self.assertIsNone(third.active_session_key)

    def test_snapshot_content_is_immutable(self):
        snapshot = self.make_snapshot()
        snapshot.content = {'changed': True}
        with self.assertRaises(ValidationError):
            snapshot.save()
        with self.assertRaises(ValidationError):
            snapshot.save(update_fields=['content'])

        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.filter(pk=snapshot.pk).update(content={})
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.filter(pk=snapshot.pk).delete()
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.bulk_update([snapshot], ['content'])
        with self.assertRaises(ValidationError):
            snapshot.delete()

        snapshot.status = CheckoutSnapshot.Status.SUPERSEDED
        snapshot.save(update_fields=['status'])
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.status, CheckoutSnapshot.Status.SUPERSEDED)
        self.assertIsNone(snapshot.active_session_key)

    def test_snapshot_indexes_exist(self):
        names = self.constraint_names('orders_checkoutsnapshot')
        self.assertIn('idx_snapshot_session_status', names)
        self.assertIn('idx_snapshot_content_hash', names)
        self.assertIn('idx_snapshot_status_captured', names)
        self.assertIn('uq_snapshot_session_version', names)
        self.assertIn('uq_snapshot_active_session', names)
        self.assertIn('uq_snapshot_supersedes', names)

    def constraint_names(self, table):
        with connection.cursor() as cursor:
            return set(connection.introspection.get_constraints(cursor, table).keys())


class CouponReservationSchemaTests(Stage1SchemaTestCase):
    def test_authority_keys_are_derived_and_unique(self):
        reservation = self.make_reservation(session=self.session)
        self.assertEqual(reservation.accounting_session_key, f'session:{self.session.pk}')
        self.assertIsNone(reservation.accounting_order_key)

        self.assert_integrity_error(
            lambda: self.make_reservation(session=self.session)
        )

        other_session = self.make_session('RP-S1-SESSION-2')
        other_order = self.make_order()
        consumed = self.make_reservation(
            session=other_session,
            order=other_order,
            status=CouponReservation.Status.CONSUMED,
            consumed_at=timezone.now(),
        )
        self.assertEqual(consumed.accounting_session_key, f'session:{other_session.pk}')
        self.assertEqual(consumed.accounting_order_key, f'order:{other_order.pk}')

        self.assert_integrity_error(
            lambda: self.make_reservation(
                session=other_session,
                order=other_order,
                status=CouponReservation.Status.CONSUMED,
                consumed_at=timezone.now(),
            )
        )

    def test_non_authority_rows_clear_keys_and_allow_multiple_nulls(self):
        first = self.make_reservation(session=self.session, authority=False)
        second = self.make_reservation(session=self.session, authority=False)
        self.assertIsNone(first.accounting_session_key)
        self.assertIsNone(second.accounting_session_key)

        third = self.make_reservation(order=self.order, authority=False)
        self.assertIsNone(third.accounting_order_key)

    def test_one_successor_and_one_recovery_case(self):
        old = self.make_reservation(
            session=self.session,
            status=CouponReservation.Status.RELEASED,
            released_at=timezone.now(),
        )
        case = self.make_case(subject_reservation=old)
        old.is_accounting_authority = False
        old.save(update_fields=['is_accounting_authority'])

        successor = self.make_reservation(
            session=self.session,
            status=CouponReservation.Status.RELEASED,
            released_at=timezone.now(),
            origin=CouponReservation.Origin.CORRECTION,
            supersedes=old,
            recovery_case=case,
        )
        self.assertEqual(successor.supersedes_id, old.pk)
        self.assertEqual(successor.recovery_case_id, case.pk)

        self.assert_integrity_error(
            lambda: self.make_reservation(
                session=self.session,
                status=CouponReservation.Status.RELEASED,
                released_at=timezone.now(),
                origin=CouponReservation.Origin.CORRECTION,
                supersedes=old,
            )
        )

        another_old = self.make_reservation(
            session=self.session,
            status=CouponReservation.Status.RELEASED,
            released_at=timezone.now(),
            authority=False,
        )
        self.assert_integrity_error(
            lambda: self.make_reservation(
                session=self.session,
                status=CouponReservation.Status.RELEASED,
                released_at=timezone.now(),
                origin=CouponReservation.Origin.CORRECTION,
                supersedes=another_old,
                recovery_case=case,
            )
        )

    def test_reservation_state_validation(self):
        consumed = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.CONSUMED,
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError):
            consumed.full_clean()

        released = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RELEASED,
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError):
            released.full_clean()

        expired = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.EXPIRED,
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError):
            expired.full_clean()

        legacy = CouponReservation(
            coupon=self.coupon,
            origin=CouponReservation.Origin.LEGACY_ORDER,
            status=CouponReservation.Status.CONSUMED,
            consumed_at=timezone.now(),
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError):
            legacy.full_clean()

        saved = self.make_reservation(session=self.session, authority=False)
        saved.supersedes_id = saved.pk
        with self.assertRaises(ValidationError):
            saved.full_clean()

    def test_reservation_parents_are_protected(self):
        reservation = self.make_reservation(session=self.session, order=self.order)
        with self.assertRaises(ProtectedError):
            self.coupon.delete()
        with self.assertRaises(ProtectedError):
            self.session.delete()
        with self.assertRaises(ProtectedError):
            self.order.delete()
        self.assertTrue(CouponReservation.objects.filter(pk=reservation.pk).exists())

    def test_reservation_indexes_and_constraints_exist(self):
        names = self.constraint_names('orders_couponreservation')
        for name in (
            'idx_coupon_res_coupon_status',
            'idx_coupon_res_session_status',
            'idx_coupon_res_order_status',
            'idx_coupon_res_status_expires',
            'idx_coupon_res_status_grace',
            'idx_coupon_res_authority',
            'uq_coupon_res_session_key',
            'uq_coupon_res_order_key',
            'uq_coupon_res_supersedes',
            'uq_coupon_res_recovery_case',
        ):
            self.assertIn(name, names)

    def constraint_names(self, table):
        with connection.cursor() as cursor:
            return set(connection.introspection.get_constraints(cursor, table).keys())


class CouponAccountingCaseSchemaTests(Stage1SchemaTestCase):
    def test_open_case_key_is_derived_and_cleared_on_resolution(self):
        case = self.make_case()
        self.assertEqual(
            case.open_case_key,
            f'coupon:{self.coupon.pk}:session:{self.session.pk}:limit_conflict',
        )
        case.full_clean()

        case.status = CouponAccountingCase.Status.RESOLVED
        case.save()
        self.assertIsNone(case.open_case_key)
        case.full_clean()

    def test_open_case_keys_are_unique_and_resolved_nulls_are_not(self):
        first = self.make_case()
        self.assert_integrity_error(lambda: self.make_case())

        first.status = CouponAccountingCase.Status.RESOLVED
        first.save()
        second = self.make_case()
        second.status = CouponAccountingCase.Status.RESOLVED
        second.save()
        self.assertIsNone(first.open_case_key)
        self.assertIsNone(second.open_case_key)

    def test_scope_validation(self):
        other = CouponAccountingCase(
            case_type=CouponAccountingCase.CaseType.OTHER,
            coupon=self.coupon,
            summary='No scope',
        )
        with self.assertRaises(ValidationError):
            other.full_clean()

        missing_session = CouponAccountingCase(
            case_type=CouponAccountingCase.CaseType.LIMIT_CONFLICT,
            coupon=self.coupon,
            summary='No session',
        )
        with self.assertRaises(ValidationError):
            missing_session.full_clean()

        resolved_with_key = CouponAccountingCase(
            case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
            coupon=self.coupon,
            summary='Resolved',
            status=CouponAccountingCase.Status.RESOLVED,
            open_case_key='coupon:1:counter_mismatch',
        )
        with self.assertRaises(ValidationError):
            resolved_with_key.full_clean()

    def test_case_parents_are_protected(self):
        case = self.make_case()
        with self.assertRaises(ProtectedError):
            self.coupon.delete()
        with self.assertRaises(ProtectedError):
            self.session.delete()
        self.assertTrue(CouponAccountingCase.objects.filter(pk=case.pk).exists())

    def test_over_limit_fields_and_audit_event_exist(self):
        self.assertTrue(hasattr(self.coupon, 'over_limit_approved_at'))
        self.assertTrue(hasattr(self.coupon, 'over_limit_case'))
        self.assertIn(
            CouponAccountingCase.CaseType.USAGE_LIMIT_OVERRIDE,
            CouponAccountingCase.CaseType.values,
        )
        self.assertIn(
            CouponAccountingCase.ResolutionAction.APPROVE_OVER_LIMIT,
            CouponAccountingCase.ResolutionAction.values,
        )
        self.assertIn(
            CouponAccountingAuditLog.Event.OVER_LIMIT_APPROVED,
            CouponAccountingAuditLog.Event.values,
        )


class CouponAccountingAuditSchemaTests(Stage1SchemaTestCase):
    def test_audit_is_append_only(self):
        log = CouponAccountingAuditLog.append(
            coupon=self.coupon,
            event=CouponAccountingAuditLog.Event.CASE_OPENED,
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
            actor_label='tests',
        )
        self.assertEqual(CouponAccountingAuditLog.objects.count(), 1)

        with self.assertRaises(ValidationError):
            log.save()
        with self.assertRaises(ValidationError):
            log.delete()
        with self.assertRaises(ValidationError):
            CouponAccountingAuditLog.objects.filter(pk=log.pk).update(reason='changed')
        with self.assertRaises(ValidationError):
            CouponAccountingAuditLog.objects.filter(pk=log.pk).delete()
        with self.assertRaises(ValidationError):
            CouponAccountingAuditLog.objects.bulk_update([log], ['reason'])
        with self.assertRaises(ValidationError):
            CouponAccountingAuditLog.objects.bulk_create([log])

    def test_audit_parent_is_protected(self):
        CouponAccountingAuditLog.append(
            coupon=self.coupon,
            event=CouponAccountingAuditLog.Event.CASE_OPENED,
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
        )
        with self.assertRaises(ProtectedError):
            self.coupon.delete()


class PaymentReconciliationCaseSchemaTests(Stage1SchemaTestCase):
    def test_open_key_is_derived_and_unique(self):
        case = self.make_reconciliation_case()
        self.assertEqual(
            case.open_case_key,
            f'session:{self.session.pk}:amount_mismatch',
        )
        self.assert_integrity_error(lambda: self.make_reconciliation_case())

        case.status = PaymentReconciliationCase.Status.RESOLVED
        case.save()
        self.assertIsNone(case.open_case_key)
        replacement = self.make_reconciliation_case()
        self.assertNotEqual(replacement.pk, case.pk)

    def test_order_and_refund_scoped_keys_and_other_scope(self):
        order_case = PaymentReconciliationCase.objects.create(
            case_type=PaymentReconciliationCase.CaseType.OTHER,
            order=self.order,
            summary='Order scoped case',
            details={'scope_token': 'scope-1'},
        )
        self.assertEqual(order_case.open_case_key, f'order:{self.order.pk}:scope:scope-1:other')

        refund_case = self.make_reconciliation_case(
            case_type=PaymentReconciliationCase.CaseType.REFUND_AMOUNT_CONFLICT,
            details={'refund_id': 99},
        )
        self.assertEqual(refund_case.open_case_key, 'refund:99:refund_amount_conflict')

        invalid = PaymentReconciliationCase(
            case_type=PaymentReconciliationCase.CaseType.OTHER,
            session=self.session,
            summary='No scope',
        )
        with self.assertRaises(ValidationError):
            invalid.full_clean()

    def test_case_parents_are_protected(self):
        case = self.make_reconciliation_case()
        with self.assertRaises(ProtectedError):
            self.session.delete()
        self.assertTrue(PaymentReconciliationCase.objects.filter(pk=case.pk).exists())


class FinancialEvidenceSchemaTests(Stage1SchemaTestCase):
    def test_evidence_is_append_only_and_validated(self):
        evidence = self.make_evidence(amount_rial=10000)
        with self.assertRaises(ValidationError):
            evidence.save()
        with self.assertRaises(ValidationError):
            evidence.delete()
        with self.assertRaises(ValidationError):
            FinancialEvidence.objects.filter(pk=evidence.pk).update(amount_rial=1)
        with self.assertRaises(ValidationError):
            FinancialEvidence.objects.filter(pk=evidence.pk).delete()

        invalid = FinancialEvidence(
            session=self.session,
            kind=FinancialEvidence.Kind.PROVIDER_STATUS,
            currency='USD',
            amount_rial=0,
            payload_hash='short',
            observed_at=timezone.now(),
        )
        with self.assertRaises(ValidationError):
            invalid.full_clean()

    def test_evidence_parent_is_protected(self):
        self.make_evidence()
        with self.assertRaises(ProtectedError):
            self.session.delete()


class PaymentRefundSchemaTests(Stage1SchemaTestCase):
    def test_owner_xor_is_validated_and_enforced_by_database(self):
        case = self.make_reconciliation_case()
        invalid_both = PaymentRefund(
            session=self.session,
            order=self.order,
            resolution_case=case,
            requested_amount_rial=10000,
            provider=Order.PaymentMethod.SEP,
            provider_request_reference='REQ-BOTH',
            semantic_request_identity_hash=HASH_B,
        )
        with self.assertRaises(ValidationError):
            invalid_both.full_clean()

        invalid_neither = PaymentRefund(
            session=self.session,
            requested_amount_rial=10000,
            provider=Order.PaymentMethod.SEP,
            provider_request_reference='REQ-NEITHER',
            semantic_request_identity_hash=HASH_B,
        )
        with self.assertRaises(ValidationError):
            invalid_neither.full_clean()

        self.assert_integrity_error(
            lambda: self.make_refund(order=self.order, resolution_case=case)
        )

    def test_active_keys_are_set_retained_on_conflict_and_cleared_on_terminal(self):
        refund = self.make_refund(order=self.order, caller_key='caller-1')
        self.assertEqual(refund.active_refund_key, HASH_B)
        self.assertEqual(refund.active_caller_key, 'caller-1')

        refund.status = PaymentRefund.Status.CONFLICT
        refund.save()
        self.assertEqual(refund.active_refund_key, HASH_B)
        self.assertEqual(refund.active_caller_key, 'caller-1')

        refund.status = PaymentRefund.Status.CONFIRMED
        refund.confirmed_amount_rial = 10000
        refund.provider_confirmation_reference = 'CONF-1'
        refund.save()
        self.assertIsNone(refund.active_refund_key)
        self.assertIsNone(refund.active_caller_key)

        replacement = self.make_refund(
            order=self.order,
            caller_key='caller-1',
            identity_hash=HASH_B,
        )
        self.assertEqual(replacement.active_refund_key, HASH_B)

    def test_active_identity_and_caller_keys_are_unique_and_nullable(self):
        first = self.make_refund(order=self.order, caller_key='caller-1')
        self.assert_integrity_error(
            lambda: self.make_refund(order=self.order, caller_key='caller-1', identity_hash=HASH_C)
        )

        first.status = PaymentRefund.Status.CONFIRMED
        first.confirmed_amount_rial = 10000
        first.save()

        second = self.make_refund(order=self.order, caller_key='caller-1')
        second.status = PaymentRefund.Status.CANCELLED
        second.save()

        third = self.make_refund(order=self.order, caller_key=None, identity_hash=HASH_C)
        third.status = PaymentRefund.Status.REJECTED
        third.save()
        fourth = self.make_refund(order=self.order, caller_key=None, identity_hash=HASH_A)
        fourth.status = PaymentRefund.Status.REJECTED
        fourth.save()
        self.assertIsNone(third.active_caller_key)
        self.assertIsNone(fourth.active_caller_key)

    def test_provider_references_are_unique_per_provider(self):
        first = self.make_refund(
            order=self.order,
            provider_request_reference='PROVIDER-REQ-1',
        )
        self.assert_integrity_error(
            lambda: self.make_refund(
                order=self.order,
                provider_request_reference='PROVIDER-REQ-1',
                identity_hash=HASH_C,
            )
        )

        first.status = PaymentRefund.Status.CONFIRMED
        first.confirmed_amount_rial = 10000
        first.provider_confirmation_reference = 'PROVIDER-CONF-1'
        first.save()

        self.assert_integrity_error(
            lambda: self.make_refund(
                order=self.order,
                provider_confirmation_reference='PROVIDER-CONF-1',
                identity_hash=HASH_C,
            )
        )

    def test_refund_validation_rejects_bad_amount_currency_provider_and_owner_scope(self):
        other_session = self.make_session('RP-S1-OTHER')
        self.session.order = self.order
        self.session.save(update_fields=['order'])

        refund = PaymentRefund(
            session=other_session,
            order=self.order,
            requested_amount_rial=0,
            currency='USD',
            provider=Order.PaymentMethod.TOROBPAY,
            provider_request_reference='REQ-BAD',
            semantic_request_identity_hash=HASH_B,
        )
        with self.assertRaises(ValidationError) as ctx:
            refund.full_clean()
        errors = ctx.exception.message_dict
        self.assertIn('requested_amount_rial', errors)
        self.assertIn('currency', errors)
        self.assertIn('order', errors)
        self.assertIn('provider', errors)

    def test_refund_parent_is_protected(self):
        self.make_refund(order=self.order)
        with self.assertRaises(ProtectedError):
            self.session.delete()


class PaymentVoidSchemaTests(Stage1SchemaTestCase):
    def test_void_order_must_be_null_and_session_is_one_to_one(self):
        void = PaymentVoid.objects.create(
            session=self.session,
            provider=Order.PaymentMethod.SEP,
            provider_void_reference='VOID-1',
        )
        self.assertIsNone(void.order_id)

        with self.assertRaises(ValidationError):
            PaymentVoid(
                session=self.session,
                order=self.order,
                provider=Order.PaymentMethod.SEP,
                provider_void_reference='VOID-2',
            ).full_clean()

        self.assert_integrity_error(
            lambda: PaymentVoid.objects.create(
                session=self.session,
                order=self.order,
                provider=Order.PaymentMethod.SEP,
                provider_void_reference='VOID-3',
            )
        )
        self.assert_integrity_error(
            lambda: PaymentVoid.objects.create(
                session=self.session,
                provider=Order.PaymentMethod.SEP,
                provider_void_reference='VOID-4',
            )
        )
        self.assert_integrity_error(
            lambda: PaymentVoid.objects.create(
                session=self.make_session('RP-S1-VOID-2'),
                provider=Order.PaymentMethod.SEP,
                provider_void_reference='VOID-1',
            )
        )

    def test_void_session_is_protected(self):
        PaymentVoid.objects.create(
            session=self.session,
            provider=Order.PaymentMethod.SEP,
            provider_void_reference='VOID-PROTECT',
        )
        with self.assertRaises(ProtectedError):
            self.session.delete()


class ReturnAndInventorySchemaTests(Stage1SchemaTestCase):
    def test_return_inspection_is_one_to_one_and_protected(self):
        inspection = ReturnInspection.objects.create(order=self.order)
        self.assert_integrity_error(
            lambda: ReturnInspection.objects.create(order=self.order)
        )
        with self.assertRaises(ProtectedError):
            self.order.delete()
        self.assertTrue(ReturnInspection.objects.filter(pk=inspection.pk).exists())

    def test_return_evidence_is_append_only(self):
        inspection = ReturnInspection.objects.create(order=self.order)
        evidence = ReturnInspectionEvidence.objects.create(
            inspection=inspection,
            kind='photo',
            payload_hash=HASH_A,
        )
        with self.assertRaises(ValidationError):
            evidence.save()
        with self.assertRaises(ValidationError):
            evidence.delete()
        with self.assertRaises(ValidationError):
            ReturnInspectionEvidence.objects.filter(pk=evidence.pk).update(kind='note')
        with self.assertRaises(ValidationError):
            ReturnInspectionEvidence.objects.filter(pk=evidence.pk).delete()

    def test_inventory_restoration_idempotency_ownership_and_append_only(self):
        order_item = OrderItem.objects.create(
            order=self.order,
            variant=self.variant,
            perfume_name='Schema Perfume',
            size=100,
            quantity=2,
            price=100000,
        )
        inspection = ReturnInspection.objects.create(order=self.order)
        record = InventoryRestorationRecord.objects.create(
            order=self.order,
            order_item=order_item,
            variant=self.variant,
            inspection=inspection,
            action=InventoryRestorationRecord.Action.RESTORE,
            quantity=1,
            idempotency_key='restore:1',
        )
        self.assert_integrity_error(
            lambda: InventoryRestorationRecord.objects.create(
                order=self.order,
                order_item=order_item,
                variant=self.variant,
                inspection=inspection,
                action=InventoryRestorationRecord.Action.RESTORE,
                quantity=1,
                idempotency_key='restore:1',
            )
        )

        with self.assertRaises(ValidationError):
            record.save()
        with self.assertRaises(ValidationError):
            record.delete()
        with self.assertRaises(ValidationError):
            InventoryRestorationRecord.objects.filter(pk=record.pk).update(quantity=2)

    def test_inventory_restoration_validation(self):
        order_item = OrderItem.objects.create(
            order=self.order,
            variant=self.variant,
            perfume_name='Schema Perfume',
            size=100,
            quantity=2,
            price=100000,
        )
        other_order = self.make_order()
        other_item = OrderItem.objects.create(
            order=other_order,
            variant=self.variant,
            perfume_name='Schema Perfume',
            size=100,
            quantity=1,
            price=100000,
        )
        other_inspection = ReturnInspection.objects.create(order=other_order)

        record = InventoryRestorationRecord(
            order=self.order,
            order_item=other_item,
            variant=self.variant,
            inspection=other_inspection,
            action=InventoryRestorationRecord.Action.RESTORE,
            quantity=0,
            idempotency_key='restore:bad',
        )
        with self.assertRaises(ValidationError) as ctx:
            record.full_clean()
        errors = ctx.exception.message_dict
        self.assertIn('quantity', errors)
        self.assertIn('order_item', errors)
        self.assertIn('inspection', errors)

        wrong_variant = InventoryRestorationRecord(
            order=self.order,
            order_item=order_item,
            variant=PerfumeVariant.objects.create(
                perfume=self.perfume,
                size=50,
                price=100000,
                stock=1,
                sku='schema-sku-50',
            ),
            action=InventoryRestorationRecord.Action.RESTORE,
            quantity=1,
            idempotency_key='restore:bad-variant',
        )
        with self.assertRaises(ValidationError):
            wrong_variant.full_clean()


class ExistingModelAdditiveSchemaTests(Stage1SchemaTestCase):
    def test_order_item_snapshot_line_and_quantity_checks(self):
        OrderItem.objects.create(
            order=self.order,
            variant=self.variant,
            perfume_name='Schema Perfume',
            size=100,
            quantity=2,
            price=100000,
        )
        self.assert_integrity_error(
            lambda: OrderItem.objects.create(
                order=self.order,
                variant=self.variant,
                perfume_name='Schema Perfume',
                size=100,
                quantity=2,
                price=100000,
            )
        )
        self.assert_integrity_error(
            lambda: OrderItem.objects.create(
                order=self.make_order(),
                variant=self.variant,
                perfume_name='Schema Perfume',
                size=100,
                quantity=2,
                price=100000,
                inspected_quantity=3,
            )
        )
        self.assert_integrity_error(
            lambda: OrderItem.objects.create(
                order=self.make_order(),
                variant=self.variant,
                perfume_name='Schema Perfume',
                size=100,
                quantity=2,
                price=100000,
                inspected_quantity=1,
                restored_quantity=2,
            )
        )

    def test_order_finalized_snapshot_is_nullable_and_protected(self):
        snapshot = self.make_snapshot()
        self.order.finalized_snapshot = snapshot
        self.order.save(update_fields=['finalized_snapshot'])
        self.assertEqual(self.order.finalized_snapshot_id, snapshot.pk)
        with self.assertRaises(ValidationError):
            snapshot.delete()
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.filter(pk=snapshot.pk).delete()

    def test_payment_session_additions_and_nullable_cancel_key(self):
        session = self.make_session('RP-S1-CANCEL-1')
        session.cancel_idempotency_key = 'cancel:session:1'
        session.status = PaymentSession.Status.REVIEW
        session.save(update_fields=['cancel_idempotency_key', 'status'])
        self.assert_integrity_error(
            lambda: PaymentSession.objects.create(
                user=self.user,
                session_key='RP-S1-CANCEL-3',
                payment_method=Order.PaymentMethod.SEP,
                address_data={},
                items_data=[],
                total_price=100000,
                final_price=100000,
                cancel_idempotency_key='cancel:session:1',
            )
        )
        empty_one = self.make_session('RP-S1-CANCEL-4')
        empty_two = self.make_session('RP-S1-CANCEL-5')
        self.assertIsNone(empty_one.cancel_idempotency_key)
        self.assertIsNone(empty_two.cancel_idempotency_key)

        self.assertIn(PaymentSession.Status.REVIEW, PaymentSession.Status.values)
        self.assertIn(PaymentSession.Status.REVERSED, PaymentSession.Status.values)
        self.assertIn(PaymentSession.Status.VOIDED, PaymentSession.Status.values)

    def test_order_coupon_and_payment_indexes_exist(self):
        with connection.cursor() as cursor:
            order_names = set(
                connection.introspection.get_constraints(cursor, 'orders_order').keys()
            )
            coupon_names = set(
                connection.introspection.get_constraints(cursor, 'orders_couponcode').keys()
            )
            session_names = set(
                connection.introspection.get_constraints(cursor, 'orders_paymentsession').keys()
            )
            refund_names = set(
                connection.introspection.get_constraints(cursor, 'orders_paymentrefund').keys()
            )
            evidence_names = set(
                connection.introspection.get_constraints(cursor, 'orders_financialevidence').keys()
            )
            inventory_names = set(
                connection.introspection.get_constraints(
                    cursor, 'orders_inventoryrestorationrecord'
                ).keys()
            )

        self.assertIn('idx_order_status_created', order_names)
        self.assertIn('idx_coupon_frozen_limit', coupon_names)
        self.assertIn('idx_ps_status_created', session_names)
        self.assertIn('idx_ps_method_status', session_names)
        self.assertIn('uq_ps_cancel_idempotency', session_names)
        self.assertIn('idx_refund_session_status', refund_names)
        self.assertIn('idx_refund_order_status', refund_names)
        self.assertIn('idx_refund_case_status', refund_names)
        self.assertIn('uq_refund_active_identity', refund_names)
        self.assertIn('uq_refund_active_caller', refund_names)
        self.assertIn('uq_refund_provider_request', refund_names)
        self.assertIn('uq_refund_provider_confirm', refund_names)
        self.assertIn('idx_fe_session_kind', evidence_names)
        self.assertIn('idx_fe_case_kind', evidence_names)
        self.assertIn('idx_fe_payload_hash', evidence_names)
        self.assertIn('idx_ir_order_created', inventory_names)


class Stage1CorrectionTests(Stage1SchemaTestCase):
    def make_order_item(self, *, order=None, quantity=2):
        return OrderItem.objects.create(
            order=order or self.order,
            variant=self.variant,
            perfume_name='Schema Perfume',
            size=100,
            quantity=quantity,
            price=100000,
        )

    # Correction 1: CouponReservation expiry immutability.

    def test_coupon_reservation_expiry_fields_are_not_editable(self):
        for name in ('expires_at', 'grace_until'):
            self.assertFalse(CouponReservation._meta.get_field(name).editable)

        form_class = modelform_factory(CouponReservation, fields='__all__')
        self.assertNotIn('expires_at', form_class.base_fields)
        self.assertNotIn('grace_until', form_class.base_fields)

    def test_coupon_reservation_expiry_cannot_change_by_save_or_queryset(self):
        reservation = self.make_reservation(session=self.session)
        new_expiry = timezone.now() + timedelta(days=3)
        new_grace = new_expiry + timedelta(minutes=15)

        reservation.expires_at = new_expiry
        with self.assertRaises(ValidationError):
            reservation.save()
        reservation.refresh_from_db()
        self.assertIsNone(reservation.expires_at)

        reservation.expires_at = new_expiry
        with self.assertRaises(ValidationError):
            reservation.save(update_fields=['expires_at'])
        reservation.refresh_from_db()
        self.assertIsNone(reservation.expires_at)

        reservation.grace_until = new_grace
        with self.assertRaises(ValidationError):
            reservation.save(update_fields=['grace_until'])
        reservation.refresh_from_db()
        self.assertIsNone(reservation.grace_until)

        reservation.expires_at = new_expiry
        with self.assertRaises(ValidationError):
            reservation.save(update_fields=['accounting_session_key', 'expires_at'])
        reservation.refresh_from_db()

        with self.assertRaises(ValidationError):
            CouponReservation.objects.filter(pk=reservation.pk).update(expires_at=new_expiry)
        with self.assertRaises(ValidationError):
            CouponReservation.objects.filter(pk=reservation.pk).update(grace_until=new_grace)
        with self.assertRaises(ValidationError):
            CouponReservation.objects.bulk_update([reservation], ['expires_at'])
        with self.assertRaises(ValidationError):
            CouponReservation.objects.bulk_update([reservation], ['grace_until'])

        reservation.refresh_from_db()
        self.assertIsNone(reservation.expires_at)
        self.assertIsNone(reservation.grace_until)

    def test_coupon_reservation_expiry_correction_requires_open_scoped_case(self):
        reservation = self.make_reservation(session=self.session)
        case = self.make_case(
            case_type=CouponAccountingCase.CaseType.ADMIN_CORRECTION,
            subject_reservation=reservation,
        )
        new_expiry = timezone.now() + timedelta(days=3)
        new_grace = new_expiry + timedelta(minutes=15)

        reservation.expires_at = new_expiry
        reservation.grace_until = new_grace
        with self.assertRaises(ValidationError):
            reservation.save()
        reservation.refresh_from_db()

        reservation.expires_at = new_expiry
        reservation.grace_until = new_grace
        reservation._expiry_correction_case = case
        reservation.save(update_fields=['expires_at', 'grace_until'])
        reservation.refresh_from_db()
        self.assertEqual(reservation.expires_at, new_expiry)
        self.assertEqual(reservation.grace_until, new_grace)

        case.status = CouponAccountingCase.Status.RESOLVED
        case.save()
        reservation.expires_at = new_expiry + timedelta(days=1)
        reservation._expiry_correction_case = case
        with self.assertRaises(ValidationError):
            reservation.save(update_fields=['expires_at'])

    # Correction 2: Append-only querysets block bulk_create directly.

    def _assert_bulk_create_blocked(self, model, obj):
        paths = (
            model.objects,
            model.objects.get_queryset(),
            model.objects.all(),
            model.objects.filter(pk=obj.pk),
        )
        for path in paths:
            with self.assertRaises(ValidationError):
                path.bulk_create([obj])
        self.assertEqual(model.objects.count(), 0)

    def test_append_only_models_block_every_queryset_bulk_create_path(self):
        audit = CouponAccountingAuditLog(
            coupon=self.coupon,
            event=CouponAccountingAuditLog.Event.CASE_OPENED,
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
        )
        self._assert_bulk_create_blocked(CouponAccountingAuditLog, audit)

        evidence = FinancialEvidence(
            session=self.session,
            kind=FinancialEvidence.Kind.PROVIDER_STATUS,
            payload_hash=HASH_A,
            observed_at=timezone.now(),
        )
        self._assert_bulk_create_blocked(FinancialEvidence, evidence)

        inspection = ReturnInspection.objects.create(order=self.order)
        return_evidence = ReturnInspectionEvidence(
            inspection=inspection,
            kind='photo',
            payload_hash=HASH_A,
        )
        self._assert_bulk_create_blocked(ReturnInspectionEvidence, return_evidence)

        order_item = self.make_order_item()
        restoration = InventoryRestorationRecord(
            order=self.order,
            order_item=order_item,
            variant=self.variant,
            action=InventoryRestorationRecord.Action.RESTORE,
            quantity=1,
            idempotency_key='restore:bulk-blocked',
        )
        self._assert_bulk_create_blocked(InventoryRestorationRecord, restoration)

    def test_append_creation_paths_still_work(self):
        CouponAccountingAuditLog.append(
            coupon=self.coupon,
            event=CouponAccountingAuditLog.Event.CASE_OPENED,
            actor_type=CouponAccountingAuditLog.ActorType.SYSTEM,
        )
        FinancialEvidence.append(
            session=self.session,
            kind=FinancialEvidence.Kind.PROVIDER_STATUS,
            payload_hash=HASH_A,
            observed_at=timezone.now(),
        )
        inspection = ReturnInspection.objects.create(order=self.order)
        ReturnInspectionEvidence.append(
            inspection=inspection,
            kind='photo',
            payload_hash=HASH_A,
        )
        order_item = self.make_order_item()
        InventoryRestorationRecord.append(
            order=self.order,
            order_item=order_item,
            variant=self.variant,
            action=InventoryRestorationRecord.Action.RESTORE,
            quantity=1,
            idempotency_key='restore:append',
        )

        self.assertEqual(CouponAccountingAuditLog.objects.count(), 1)
        self.assertEqual(FinancialEvidence.objects.count(), 1)
        self.assertEqual(ReturnInspectionEvidence.objects.count(), 1)
        self.assertEqual(InventoryRestorationRecord.objects.count(), 1)

    # Correction 3: CheckoutSnapshot bulk_create cannot bypass invariants.

    def test_checkout_snapshot_bulk_create_is_blocked(self):
        snapshot = CheckoutSnapshot(
            session=self.session,
            version=1,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=CheckoutSnapshot.Source.CHECKOUT,
            expected_amount_rial=100000,
            content={
                'hash_version': 1,
                'currency': 'IRR',
                'payment_method': 'sep',
                'address': {},
                'items': [{
                    'variant_id': 1,
                    'perfume_name': 'Schema Perfume',
                    'size': 100,
                    'quantity': 1,
                    'price': 100000,
                    'discount_percent': 0,
                }],
                'total_price_toman': 100000,
                'discount_amount_toman': 0,
                'coupon_discount_toman': 0,
                'shipping_cost_toman': 0,
                'final_price_toman': 100000,
                'coupon': None,
            },
            content_hash=HASH_A,
        )
        malformed = CheckoutSnapshot(
            session=self.session,
            version=2,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=CheckoutSnapshot.Source.CHECKOUT,
            expected_amount_rial=100005,
            content={
                'hash_version': 1,
                'currency': 'IRR',
                'payment_method': 'sep',
                'address': {},
                'items': [{
                    'variant_id': 1,
                    'perfume_name': 'Schema Perfume',
                    'size': 100,
                    'quantity': 1,
                    'price': 100000,
                    'discount_percent': 0,
                }],
                'total_price_toman': 100000,
                'discount_amount_toman': 0,
                'coupon_discount_toman': 0,
                'shipping_cost_toman': 0,
                'final_price_toman': 100000,
                'coupon': None,
            },
            content_hash=HASH_A,
        )

        paths = (
            CheckoutSnapshot.objects,
            CheckoutSnapshot.objects.get_queryset(),
            CheckoutSnapshot.objects.all(),
            CheckoutSnapshot.objects.filter(session=self.session),
        )
        for path in paths:
            with self.assertRaises(ValidationError):
                path.bulk_create([snapshot])
            with self.assertRaises(ValidationError):
                path.bulk_create([malformed])

        self.assertEqual(CheckoutSnapshot.objects.count(), 0)

    # Correction 4: CouponReservation authority/origin/status invariants.

    def test_authority_scope_requires_session_or_order_and_clears_non_authority_keys(self):
        with self.assertRaises(ValidationError):
            CouponReservation.objects.create(
                coupon=self.coupon,
                origin=CouponReservation.Origin.CHECKOUT,
                status=CouponReservation.Status.RESERVED,
                is_accounting_authority=True,
            )

        non_authority = CouponReservation.objects.create(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=False,
            accounting_session_key='session:wrong',
            accounting_order_key='order:wrong',
        )
        self.assertIsNone(non_authority.accounting_session_key)
        self.assertIsNone(non_authority.accounting_order_key)

        legacy = CouponReservation.objects.create(
            coupon=self.coupon,
            order=self.order,
            origin=CouponReservation.Origin.LEGACY_ORDER,
            status=CouponReservation.Status.CONSUMED,
            consumed_at=timezone.now(),
            is_accounting_authority=True,
        )
        self.assertIsNone(legacy.accounting_session_key)
        self.assertEqual(legacy.accounting_order_key, f'order:{self.order.pk}')
        legacy.full_clean()

    def test_reservation_clean_rejects_inconsistent_origin_authority_and_successor(self):
        invalid_origin = CouponReservation(
            coupon=self.coupon,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError) as ctx:
            invalid_origin.clean()
        self.assertIn('session', ctx.exception.message_dict)

        invalid_keys = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=False,
            accounting_session_key='session:1',
        )
        with self.assertRaises(ValidationError) as ctx:
            invalid_keys.clean()
        self.assertIn('accounting_session_key', ctx.exception.message_dict)

        invalid_counted = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=True,
            counted_in_used_count=True,
        )
        invalid_counted._apply_authority_keys()
        with self.assertRaises(ValidationError) as ctx:
            invalid_counted.clean()
        self.assertIn('counted_in_used_count', ctx.exception.message_dict)

        old = self.make_reservation(session=self.session)
        case = self.make_case(subject_reservation=old)
        successor = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CORRECTION,
            status=CouponReservation.Status.RELEASED,
            released_at=timezone.now(),
            is_accounting_authority=True,
            supersedes=old,
            recovery_case=case,
        )
        successor._apply_authority_keys()
        with self.assertRaises(ValidationError) as ctx:
            successor.clean()
        self.assertIn('supersedes', ctx.exception.message_dict)

        missing_case = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CORRECTION,
            status=CouponReservation.Status.RELEASED,
            released_at=timezone.now(),
            is_accounting_authority=True,
            supersedes=old,
        )
        missing_case._apply_authority_keys()
        with self.assertRaises(ValidationError) as ctx:
            missing_case.clean()
        self.assertIn('recovery_case', ctx.exception.message_dict)

    def test_authority_and_scope_fields_require_instance_save(self):
        reservation = self.make_reservation(session=self.session)
        blocked_updates = (
            {'is_accounting_authority': False},
            {'accounting_session_key': 'session:wrong'},
            {'session': None},
            {'coupon': self.coupon},
        )
        for update in blocked_updates:
            with self.assertRaises(ValidationError):
                CouponReservation.objects.filter(pk=reservation.pk).update(**update)

        for field in ('is_accounting_authority', 'accounting_session_key', 'origin'):
            with self.assertRaises(ValidationError):
                CouponReservation.objects.bulk_update([reservation], [field])

    def test_reservation_bulk_create_normalizes_or_rejects_authority(self):
        valid = CouponReservation(
            coupon=self.coupon,
            session=self.session,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=True,
        )
        CouponReservation.objects.bulk_create([valid])
        valid.refresh_from_db()
        self.assertEqual(valid.accounting_session_key, f'session:{self.session.pk}')

        invalid = CouponReservation(
            coupon=self.coupon,
            origin=CouponReservation.Origin.CHECKOUT,
            status=CouponReservation.Status.RESERVED,
            is_accounting_authority=True,
        )
        with self.assertRaises(ValidationError):
            CouponReservation.objects.bulk_create([invalid])
        self.assertEqual(CouponReservation.objects.count(), 1)
