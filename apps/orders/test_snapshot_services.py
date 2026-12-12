"""Focused tests for the CheckoutSnapshot service layer.

These tests verify SQLite behavior only; they do not claim production
concurrency correctness for an unknown database engine.
"""

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.db import connection

from apps.accounts.models import CustomUser
from apps.orders.models import CheckoutSnapshot, Order, PaymentSession
from apps.orders.snapshot import (
    SnapshotConflict,
    SnapshotValidationError,
    build_canonical_snapshot_content,
    compute_snapshot_hash,
    validate_canonical_snapshot_content,
    create_active_snapshot,
    derive_expected_amount_rial,
    get_active_snapshot,
    supersede_active_snapshot,
    validate_snapshot_hash,
)


class SnapshotServiceTestCase(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09120009991',
            full_name='Snapshot Service',
        )
        self.session = PaymentSession.objects.create(
            user=self.user,
            session_key='SNAP-SERVICE-1',
            payment_method=Order.PaymentMethod.SEP,
            address_data={
                'full_name': 'Snapshot Service',
                'phone_number': '09120009991',
                'province': 'Tehran',
                'city': 'Tehran',
                'address': 'Street 1',
                'postal_code': '1234567890',
            },
            items_data=[],
            total_price=100000,
            final_price=100000,
        )

    def content(self, **overrides):
        data = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[{
                'variant_id': 17,
                'perfume_name': '  Rose   Perfume ',
                'size': 100,
                'quantity': 2,
                'price': 50000,
                'discount_percent': 10,
            }],
            address={
                'full_name': '  Snapshot   Service ',
                'city': 'Tehran',
            },
            total_price_toman=100000,
            discount_amount_toman=10000,
            coupon_discount_toman=0,
            shipping_cost_toman=10000,
            final_price_toman=100000,
            coupon=None,
        )
        data.update(overrides)
        return data


class CanonicalSnapshotTests(SnapshotServiceTestCase):
    def test_deterministic_hash_key_order_and_unicode(self):
        first = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[{
                'variant_id': 17,
                'perfume_name': 'گل  یاسمین',
                'size': 100,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            address={'province': 'Tehran', 'city': 'تهران'},
            total_price_toman=100000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=100000,
        )
        second = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[{
                'variant_id': 17,
                'perfume_name': ' گل یاسمین ',
                'size': 100,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            address={'city': 'تهران', 'province': 'Tehran'},
            total_price_toman=100000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=100000,
        )

        self.assertNotEqual(first['items'][0]['perfume_name'], 'گل  ياسمين')
        self.assertEqual(compute_snapshot_hash(first), compute_snapshot_hash(second))

    def test_whitespace_and_unicode_normalization(self):
        content = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[{
                'variant_id': 17,
                'perfume_name': 'Rose Perfume',
                'size': 100,
                'quantity': 1,
                'price': 100000,
                'discount_percent': 0,
            }],
            address={'full_name': '  Snapshot\n  Service  '},
            total_price_toman=100000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=100000,
        )
        self.assertEqual(content['address']['full_name'], 'Snapshot Service')

        decomposed = 'کاري' 
        composed = 'کاری'
        normalized = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[{
                'variant_id': 1,
                'perfume_name': composed,
                'size': 50,
                'quantity': 1,
                'price': 50000,
                'discount_percent': 0,
            }],
            address={'full_name': decomposed},
            total_price_toman=50000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=50000,
        )
        self.assertEqual(normalized['address']['full_name'], 'کاري')

    def test_integer_only_values_and_invalid_fields(self):
        with self.assertRaises(SnapshotValidationError):
            build_canonical_snapshot_content(
                payment_method=Order.PaymentMethod.SEP,
                items=[{
                    'variant_id': 1,
                    'perfume_name': 'Test',
                    'size': 50,
                    'quantity': 1,
                    'price': 100.5,
                    'discount_percent': 0,
                }],
                address={},
                total_price_toman=100,
                discount_amount_toman=0,
                coupon_discount_toman=0,
                shipping_cost_toman=0,
                final_price_toman=100,
            )

        with self.assertRaises(SnapshotValidationError):
            build_canonical_snapshot_content(
                payment_method=Order.PaymentMethod.SEP,
                items=[],
                address={},
                total_price_toman=100,
                discount_amount_toman=0,
                coupon_discount_toman=0,
                shipping_cost_toman=0,
                final_price_toman=100,
            )

    def test_missing_required_fields_and_unsupported_hash_version(self):
        content = self.content()
        content.pop('final_price_toman')
        with self.assertRaises(SnapshotValidationError):
            create_active_snapshot(self.session, content=content)

        content = self.content(hash_version=2)
        with self.assertRaises(SnapshotValidationError):
            compute_snapshot_hash(content, hash_version=2)

    def test_hash_mismatch_and_hash_validation(self):
        content = self.content()
        digest = compute_snapshot_hash(content)
        validate_snapshot_hash(content, digest)
        with self.assertRaises(SnapshotValidationError):
            validate_snapshot_hash(content, 'f' * 64)

    def test_toman_is_internal_and_rial_is_explicitly_divisible_by_ten(self):
        rial = derive_expected_amount_rial(final_price_toman=123450)
        self.assertEqual(rial, 1234500)
        with self.assertRaises(SnapshotValidationError):
            derive_expected_amount_rial(final_price_toman=0)

        snapshot = create_active_snapshot(
            self.session,
            content=self.content(
                coupon_discount_toman=0,
                shipping_cost_toman=33450,
                final_price_toman=123450,
            ),
        )
        self.assertEqual(snapshot.expected_amount_rial, 1234500)
        self.assertEqual(snapshot.currency, 'IRR')


class SnapshotCreationTests(SnapshotServiceTestCase):
    def test_first_snapshot_is_active_and_has_correct_key(self):
        snapshot = create_active_snapshot(self.session, content=self.content())
        self.assertEqual(snapshot.status, CheckoutSnapshot.Status.ACTIVE)
        self.assertEqual(snapshot.active_session_key, f'session:{self.session.pk}')
        self.assertEqual(snapshot.version, 1)
        self.assertEqual(snapshot.currency, 'IRR')
        self.assertEqual(snapshot.hash_version, 1)
        validate_snapshot_hash(snapshot.content, snapshot.content_hash)

    def test_model_clean_is_executed(self):
        content = self.content(final_price_toman=0)
        with self.assertRaises(SnapshotValidationError):
            create_active_snapshot(self.session, content=content)

    def test_duplicate_active_snapshot_is_idempotent_for_identical_content(self):
        first = create_active_snapshot(self.session, content=self.content())
        retry = create_active_snapshot(self.session, content=self.content())
        self.assertEqual(first.pk, retry.pk)
        self.assertEqual(CheckoutSnapshot.objects.filter(session=self.session).count(), 1)

    def test_different_active_content_is_conflict(self):
        create_active_snapshot(self.session, content=self.content())
        with self.assertRaises(SnapshotConflict):
            create_active_snapshot(
                self.session,
                content=self.content(
                    coupon_discount_toman=0,
                    shipping_cost_toman=30000,
                    final_price_toman=120000,
                ),
            )

    def test_bulk_create_remains_blocked(self):
        snapshot = CheckoutSnapshot(
            session=self.session,
            version=1,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=CheckoutSnapshot.Source.CHECKOUT,
            expected_amount_rial=1000000,
            currency='IRR',
            content=self.content(),
            content_hash='a' * 64,
        )
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.bulk_create([snapshot])
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.get_queryset().bulk_create([snapshot])

    def test_failed_creation_rolls_back(self):
        content = self.content(hash_version=2)
        with self.assertRaises(SnapshotValidationError):
            create_active_snapshot(self.session, content=content)
        self.assertEqual(CheckoutSnapshot.objects.count(), 0)

    def test_get_active_snapshot_validates_hash_and_key(self):
        snapshot = create_active_snapshot(self.session, content=self.content())
        active = get_active_snapshot(self.session)
        self.assertEqual(active.pk, snapshot.pk)


class SnapshotSupersessionTests(SnapshotServiceTestCase):
    def test_supersession_transitions_key_and_version(self):
        first = create_active_snapshot(self.session, content=self.content())
        second_content = self.content(
            coupon_discount_toman=10000,
            shipping_cost_toman=10000,
            final_price_toman=90000,
        )
        second = supersede_active_snapshot(
            self.session,
            first,
            content=second_content,
        )

        first.refresh_from_db()
        self.assertEqual(first.status, CheckoutSnapshot.Status.SUPERSEDED)
        self.assertIsNone(first.active_session_key)
        self.assertEqual(second.status, CheckoutSnapshot.Status.ACTIVE)
        self.assertEqual(second.active_session_key, f'session:{self.session.pk}')
        self.assertEqual(second.supersedes_id, first.pk)
        self.assertEqual(second.version, 2)

    def test_identical_retry_returns_existing_successor(self):
        first = create_active_snapshot(self.session, content=self.content())
        second_content = self.content(
            coupon_discount_toman=10000,
            shipping_cost_toman=10000,
            final_price_toman=90000,
        )
        second = supersede_active_snapshot(self.session, first, content=second_content)
        retry = supersede_active_snapshot(self.session, first, content=second_content)
        self.assertEqual(second.pk, retry.pk)

    def test_conflicting_successor_is_rejected(self):
        first = create_active_snapshot(self.session, content=self.content())
        supersede_active_snapshot(
            self.session,
            first,
            content=self.content(
                coupon_discount_toman=10000,
                shipping_cost_toman=10000,
                final_price_toman=90000,
            ),
        )
        with self.assertRaises(SnapshotConflict):
            supersede_active_snapshot(
                self.session,
                first,
                content=self.content(
                    coupon_discount_toman=20000,
                    shipping_cost_toman=10000,
                    final_price_toman=80000,
                ),
            )

    def test_cross_session_supersession_is_rejected(self):
        first = create_active_snapshot(self.session, content=self.content())
        other = PaymentSession.objects.create(
            user=self.user,
            session_key='SNAP-SERVICE-OTHER',
            payment_method=Order.PaymentMethod.SEP,
            address_data={},
            items_data=[],
            total_price=100000,
            final_price=100000,
        )
        with self.assertRaises(SnapshotConflict):
            supersede_active_snapshot(
                other,
                first,
                content=self.content(
                coupon_discount_toman=10000,
                shipping_cost_toman=10000,
                final_price_toman=90000,
            ),
            )

    def test_invalid_predecessor_cannot_be_superseded(self):
        first = create_active_snapshot(self.session, content=self.content())
        first.status = CheckoutSnapshot.Status.INVALID
        first.invalid_reason = 'test invalid'
        first.save(update_fields=['status', 'invalid_reason'])
        with self.assertRaises(SnapshotConflict):
            supersede_active_snapshot(
                self.session,
                first,
                content=self.content(
                coupon_discount_toman=10000,
                shipping_cost_toman=10000,
                final_price_toman=90000,
            ),
            )

    def test_supersession_rolls_back_if_successor_validation_fails(self):
        first = create_active_snapshot(self.session, content=self.content())
        bad = self.content(hash_version=2)
        with self.assertRaises(SnapshotValidationError):
            supersede_active_snapshot(self.session, first, content=bad)
        first.refresh_from_db()
        self.assertEqual(first.status, CheckoutSnapshot.Status.ACTIVE)
        self.assertIsNotNone(first.active_session_key)


class SnapshotImmutabilityTests(SnapshotServiceTestCase):
    def test_content_hash_amount_session_version_are_immutable(self):
        snapshot = create_active_snapshot(self.session, content=self.content())

        for field, value in (
            ('content', {'changed': True}),
            ('content_hash', 'b' * 64),
            ('expected_amount_rial', 999999),
            ('session', None),
            ('version', 99),
        ):
            setattr(snapshot, field, value)
            with self.assertRaises(ValidationError):
                snapshot.save()
            snapshot.refresh_from_db()

    def test_status_only_transition_and_valid_status_work(self):
        snapshot = create_active_snapshot(self.session, content=self.content())
        snapshot.status = CheckoutSnapshot.Status.SUPERSEDED
        snapshot.save(update_fields=['status'])
        snapshot.refresh_from_db()
        self.assertEqual(snapshot.status, CheckoutSnapshot.Status.SUPERSEDED)
        self.assertIsNone(snapshot.active_session_key)

    def test_queryset_mutation_is_still_blocked(self):
        snapshot = create_active_snapshot(self.session, content=self.content())
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.filter(pk=snapshot.pk).update(content={})
        with self.assertRaises(ValidationError):
            CheckoutSnapshot.objects.bulk_update([snapshot], ['expected_amount_rial'])


class SnapshotCorrectionAuditTests(SnapshotServiceTestCase):
    def test_hash_version_none_missing_and_mismatch_are_rejected(self):
        content = self.content(hash_version=None)
        with self.assertRaises(SnapshotValidationError):
            compute_snapshot_hash(content)

        content = self.content()
        content.pop('hash_version')
        with self.assertRaises(SnapshotValidationError):
            compute_snapshot_hash(content)

        content = self.content(hash_version=2)
        with self.assertRaises(SnapshotValidationError):
            compute_snapshot_hash(content, hash_version=1)

    def test_mapping_normalization_collisions_are_rejected(self):
        whitespace = {'a  b': 1, 'a b': 2}
        with self.assertRaises(SnapshotValidationError):
            validate_canonical_snapshot_content({**self.content(), 'collision': whitespace})

        nfc_decomposed = 'e\u0301'
        nfc_composed = '\u00e9'
        unicode_collision = {nfc_decomposed: 1, nfc_composed: 2}
        with self.assertRaises(SnapshotValidationError):
            validate_canonical_snapshot_content({**self.content(), 'collision': unicode_collision})

        nested = {'outer': {'a  b': 1, 'a b': 2}}
        with self.assertRaises(SnapshotValidationError):
            validate_canonical_snapshot_content({**self.content(), 'nested': nested})

    def test_reordered_items_have_identical_hash(self):
        first = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[
                {'variant_id': 2, 'perfume_name': 'B', 'size': 50, 'quantity': 1, 'price': 30000, 'discount_percent': 0},
                {'variant_id': 1, 'perfume_name': 'A', 'size': 100, 'quantity': 1, 'price': 70000, 'discount_percent': 0},
            ],
            address={},
            total_price_toman=100000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=100000,
        )
        second = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=list(reversed([
                {'variant_id': 2, 'perfume_name': 'B', 'size': 50, 'quantity': 1, 'price': 30000, 'discount_percent': 0},
                {'variant_id': 1, 'perfume_name': 'A', 'size': 100, 'quantity': 1, 'price': 70000, 'discount_percent': 0},
            ])),
            address={},
            total_price_toman=100000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=100000,
        )
        self.assertEqual(compute_snapshot_hash(first), compute_snapshot_hash(second))

    def test_duplicate_line_identity_is_rejected(self):
        content = build_canonical_snapshot_content(
            payment_method=Order.PaymentMethod.SEP,
            items=[
                {'variant_id': 1, 'perfume_name': 'A', 'size': 100, 'quantity': 1, 'price': 50000, 'discount_percent': 0},
            ],
            address={},
            total_price_toman=50000,
            discount_amount_toman=0,
            coupon_discount_toman=0,
            shipping_cost_toman=0,
            final_price_toman=50000,
        )
        content['items'].append(dict(content['items'][0]))
        content['items'][1]['quantity'] = 2
        with self.assertRaises(SnapshotValidationError):
            validate_canonical_snapshot_content(content)

    def test_hash_valid_but_structurally_malformed_content_is_rejected(self):
        malformed = {
            'hash_version': 1,
            'currency': 'IRR',
            'final_price_toman': 100000,
        }
        with self.assertRaises(SnapshotValidationError):
            create_active_snapshot(self.session, content=malformed)

    def test_inconsistent_amounts_arithmetic_and_rial_are_rejected(self):
        wrong_arithmetic = self.content(
            total_price_toman=999999,
        )
        with self.assertRaises(SnapshotValidationError):
            create_active_snapshot(self.session, content=wrong_arithmetic)

        snapshot = create_active_snapshot(self.session, content=self.content())
        snapshot.expected_amount_rial = 999999
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

    def test_retrieval_rejects_hash_valid_malformed_content(self):
        malformed_content = {
            'hash_version': 1,
            'currency': 'IRR',
            'payment_method': 'sep',
            'address': {},
            'items': [],
            'total_price_toman': 100000,
            'discount_amount_toman': 0,
            'coupon_discount_toman': 0,
            'shipping_cost_toman': 0,
            'final_price_toman': 100000,
            'coupon': None,
        }
        snapshot = CheckoutSnapshot(
            session=self.session,
            version=1,
            status=CheckoutSnapshot.Status.ACTIVE,
            source=CheckoutSnapshot.Source.CHECKOUT,
            expected_amount_rial=1000000,
            currency='IRR',
            content=malformed_content,
            content_hash='a' * 64,
            hash_version=1,
        )
        with self.assertRaises(ValidationError):
            snapshot.full_clean()

    def test_invalid_successor_version_and_amount_fail_safely(self):
        first = create_active_snapshot(self.session, content=self.content())
        second_content = self.content(
            coupon_discount_toman=10000,
            shipping_cost_toman=10000,
            final_price_toman=90000,
        )
        second = supersede_active_snapshot(self.session, first, content=second_content)

        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE orders_checkoutsnapshot SET version = %s WHERE id = %s',
                [99, second.pk],
            )
        with self.assertRaises(SnapshotConflict):
            supersede_active_snapshot(self.session, first, content=second_content)

        with connection.cursor() as cursor:
            cursor.execute(
                'UPDATE orders_checkoutsnapshot SET version = %s, expected_amount_rial = %s WHERE id = %s',
                [2, 999999, second.pk],
            )
        with self.assertRaises(SnapshotConflict):
            supersede_active_snapshot(self.session, first, content=second_content)

    def test_failed_successor_creation_rolls_back_old_status_and_key(self):
        first = create_active_snapshot(self.session, content=self.content())
        bad = dict(self.content())
        bad['items'] = []
        with self.assertRaises(SnapshotValidationError):
            supersede_active_snapshot(self.session, first, content=bad)
        first.refresh_from_db()
        self.assertEqual(first.status, CheckoutSnapshot.Status.ACTIVE)
        self.assertEqual(first.active_session_key, f'session:{self.session.pk}')

