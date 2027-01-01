"""Shared verified-payment finalization.

Provider verification/settlement happens outside DB transactions. This module
only consumes already-verified evidence and authoritative CheckoutSnapshot data.
"""

from __future__ import annotations

import hashlib
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Mapping

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.products.models import PerfumeVariant

from .models import (
    CheckoutSnapshot,
    CouponCode,
    CouponReservation,
    FinancialEvidence,
    Order,
    OrderItem,
    PaymentReconciliationCase,
    PaymentSession,
)
from .snapshot import (
    SnapshotValidationError,
    derive_expected_amount_rial,
    get_active_snapshot,
    validate_canonical_snapshot_content,
)

from .eitaayar import notify_admin_low_stock, notify_admin_new_order

logger = logging.getLogger(__name__)
_PENDING_BLOCKED_CASE = ContextVar('verified_finalization_pending_case', default=None)


class FinalizationError(ValidationError):
    pass


class FinalizationConflict(FinalizationError):
    pass


class FinalizationEvidenceError(FinalizationError):
    pass


@dataclass(frozen=True)
class VerifiedPaymentEvidence:
    provider: str
    provider_reference: str
    amount_rial: int | None
    success: bool = True
    raw: Mapping[str, Any] | None = None


def _coerce_amount_rial(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise FinalizationEvidenceError('Verified provider amount is missing or invalid.')
    if value <= 0:
        raise FinalizationEvidenceError('Verified provider amount must be positive.')
    return value


def _normalize_reference(value: Any) -> str:
    if not isinstance(value, str):
        raise FinalizationEvidenceError('Verified provider reference is missing or invalid.')
    ref = value.strip()
    if not ref:
        raise FinalizationEvidenceError('Verified provider reference is missing or invalid.')
    return ref


def _open_case(session: PaymentSession, *, case_type: str, summary: str, details: dict, reservation=None):
    case = PaymentReconciliationCase.objects.filter(
        session=session,
        case_type=case_type,
        status=PaymentReconciliationCase.Status.OPEN,
    ).first()
    if case is None:
        case = PaymentReconciliationCase(
            session=session,
            coupon_reservation=reservation,
            case_type=case_type,
            status=PaymentReconciliationCase.Status.OPEN,
            summary=summary[:255],
            details=details,
        )
        case.full_clean()
        try:
            case.save()
        except IntegrityError:
            case = PaymentReconciliationCase.objects.get(
                session=session,
                case_type=case_type,
                status=PaymentReconciliationCase.Status.OPEN,
            )
    return case


def _append_evidence(session: PaymentSession, *, case, evidence: VerifiedPaymentEvidence, details: dict):
    payload = {
        'provider': evidence.provider,
        'provider_reference': evidence.provider_reference,
        'amount_rial': evidence.amount_rial,
        'session_id': session.pk,
        'details': details,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    payload_hash = hashlib.sha256(canonical).hexdigest()
    if FinancialEvidence.objects.filter(reconciliation_case=case, kind=FinancialEvidence.Kind.PROVIDER_VERIFY, payload_hash=payload_hash).exists():
        return
    FinancialEvidence.append(
        session=session,
        reconciliation_case=case,
        kind=FinancialEvidence.Kind.PROVIDER_VERIFY,
        provider=evidence.provider,
        provider_reference=evidence.provider_reference,
        amount_rial=evidence.amount_rial,
        currency='IRR',
        payload_hash=payload_hash,
        payload=payload,
        observed_at=timezone.now(),
        actor_label='verified_payment_finalization',
    )


def _record_blocked(session: PaymentSession, *, case_type: str, summary: str, details: dict, evidence: VerifiedPaymentEvidence | None = None, reservation=None):
    # Remember the durable reconciliation record request. If finalization later
    # raises inside its transaction, the transaction wrapper replays it after
    # rolling back order/stock/coupon work.
    _PENDING_BLOCKED_CASE.set((
        session.pk,
        case_type,
        summary,
        details,
        evidence,
        getattr(reservation, 'pk', reservation),
    ))
    with transaction.atomic():
        locked = PaymentSession.objects.select_for_update().get(pk=session.pk)
        case = _open_case(locked, case_type=case_type, summary=summary, details=details, reservation=reservation)
        if evidence is not None:
            _append_evidence(locked, case=case, evidence=evidence, details=details)
        return case


@contextmanager
def _finalization_atomic(session: PaymentSession, evidence: VerifiedPaymentEvidence):
    """Rollback all business mutations, then durably retain blocked evidence."""
    atomic = transaction.atomic()
    atomic.__enter__()
    try:
        yield
    except BaseException as exc:
        atomic.__exit__(type(exc), exc, exc.__traceback__)
        pending = _PENDING_BLOCKED_CASE.get()
        if pending:
            session_id, case_type, summary, details, evidence, reservation_id = pending
            session = PaymentSession.objects.get(pk=session_id)
            reservation = CouponReservation.objects.filter(pk=reservation_id).first() if reservation_id else None
            _record_blocked(
                session,
                case_type=case_type,
                summary=summary,
                details=details,
                evidence=evidence,
                reservation=reservation,
            )
        else:
            # Even unexpected stock/coupon/database conflicts must not erase a
            # provider's verified settlement evidence.
            if session.pk and evidence:
                _record_blocked(
                    session,
                    case_type=PaymentReconciliationCase.CaseType.STOCK_FINALIZE_CONFLICT,
                    summary='Verified payment could not be finalized; manual review required.',
                    details={'reason': str(exc)[:500]},
                    evidence=evidence,
                )
        _PENDING_BLOCKED_CASE.set(None)
        raise
    else:
        atomic.__exit__(None, None, None)
        _PENDING_BLOCKED_CASE.set(None)


def _expected_provider_reference(session: PaymentSession) -> str | None:
    # Only enforce when session already stores a provider-side reference/tx id.
    # SEP/TorobPay may not persist a pre-known reference before verification.
    if session.payment_method == Order.PaymentMethod.SNAPPPAY:
        return session.snapppay_transaction_id or None
    # PaymentSession has no Torob transaction id field; token is not the verified tx id.
    return None


def _order_provider_reference(order: Order) -> str:
    if order.payment_method == Order.PaymentMethod.SEP:
        return (order.payment_ref_num or '').strip()
    if order.payment_method == Order.PaymentMethod.SNAPPPAY:
        return (order.snapppay_transaction_id or '').strip()
    if order.payment_method == Order.PaymentMethod.TOROBPAY:
        return (order.torob_transaction_id or '').strip()
    return (order.ref_id or '').strip()


def _snapshot_content_or_error(snapshot: CheckoutSnapshot) -> dict[str, Any]:
    try:
        # get_active_snapshot() already validates active row; this keeps defensive guard local.
        return validate_canonical_snapshot_content(snapshot.content)
    except (ValidationError, SnapshotValidationError) as exc:
        raise FinalizationEvidenceError(str(exc)) from exc


def finalize_verified_session_payment(
    payment_session: PaymentSession,
    *,
    evidence: VerifiedPaymentEvidence | Mapping[str, Any],
    order_fields: Mapping[str, Any],
    stock_error_cls: type[Exception] = ValueError,
) -> Order:
    """Finalize a verified session using authoritative CheckoutSnapshot only."""

    raw = evidence if isinstance(evidence, Mapping) else None
    if not isinstance(evidence, VerifiedPaymentEvidence):
        evidence = VerifiedPaymentEvidence(
            provider=str((evidence or {}).get('provider') or ''),
            provider_reference=str((evidence or {}).get('provider_reference') or ''),
            amount_rial=(evidence or {}).get('amount_rial'),
            success=bool((evidence or {}).get('success', True)),
            raw=raw,
        )

    if not evidence.success:
        raise FinalizationEvidenceError('Payment evidence is not a verified success.')

    provider = (evidence.provider or '').strip() or 'unknown'
    provider_reference = str(evidence.provider_reference or '').strip()
    amount_raw = evidence.amount_rial
    try:
        amount_rial = _coerce_amount_rial(amount_raw)
    except FinalizationEvidenceError:
        _record_blocked(
            payment_session,
            case_type=PaymentReconciliationCase.CaseType.PROVIDER_AMOUNT_UNAVAILABLE,
            summary='Verified provider amount is missing or invalid; manual review required.',
            details={'provider': provider, 'provider_reference': provider_reference, 'amount_rial': amount_raw},
            evidence=VerifiedPaymentEvidence(provider=provider, provider_reference=provider_reference, amount_rial=None, success=True, raw=evidence.raw),
        )
        raise
    if not provider_reference:
        _record_blocked(
            payment_session,
            case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT,
            summary='Verified provider reference is missing; manual review required.',
            details={'provider': provider, 'amount_rial': amount_rial},
            evidence=VerifiedPaymentEvidence(provider=provider, provider_reference='', amount_rial=amount_rial, success=True, raw=evidence.raw),
        )
        raise FinalizationEvidenceError('Verified provider reference is missing or invalid.')

    evidence = VerifiedPaymentEvidence(
        provider=provider,
        provider_reference=provider_reference,
        amount_rial=amount_rial,
        success=True,
        raw=evidence.raw,
    )
    _PENDING_BLOCKED_CASE.set(None)

    with _finalization_atomic(payment_session, evidence):
        locked = PaymentSession.objects.select_for_update().get(pk=payment_session.pk)

        if locked.status == PaymentSession.Status.COMPLETED and locked.order_id:
            order = Order.objects.select_related('user').get(pk=locked.order_id)
            # Idempotent replay: only the stored provider reference may replay.
            existing_ref = _order_provider_reference(order)
            if existing_ref != evidence.provider_reference:
                _record_blocked(
                    locked,
                    case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT,
                    summary='Verified payment reference conflicts with completed session order.',
                    details={'existing_reference': existing_ref, 'provider_reference': evidence.provider_reference},
                    evidence=evidence,
                )
                raise FinalizationConflict('Verified reference conflicts with completed session.')
            return order

        if locked.status != PaymentSession.Status.PENDING:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_CONFLICT,
                summary='Verified payment arrived for a non-finalizable session.',
                details={'status': locked.status},
                evidence=evidence,
            )
            raise FinalizationConflict('Payment session is not finalizable.')

        try:
            snapshot = get_active_snapshot(locked)
        except (ValidationError, SnapshotValidationError) as exc:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INVALID,
                summary='Checkout snapshot is invalid; manual review required.',
                details={'reason': str(exc)},
                evidence=evidence,
            )
            raise FinalizationEvidenceError(str(exc)) from exc

        if snapshot is None:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.LEGACY_UNVERIFIED,
                summary='Verified payment has no active checkout snapshot; manual review required.',
                details={'reason': 'missing_active_snapshot', 'provider_reference': evidence.provider_reference},
                evidence=evidence,
                reservation=CouponReservation.objects.filter(session=locked, is_accounting_authority=True).order_by('pk').first(),
            )
            raise FinalizationEvidenceError('Active checkout snapshot is required before finalization.')

        try:
            content = _snapshot_content_or_error(snapshot)
        except FinalizationEvidenceError as exc:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INVALID,
                summary='Checkout snapshot is invalid; manual review required.',
                details={'reason': str(exc)},
                evidence=evidence,
            )
            raise

        expected_rial = derive_expected_amount_rial(final_price_toman=content['final_price_toman'])
        if snapshot.expected_amount_rial != expected_rial:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INTEGRITY,
                summary='Checkout snapshot amount integrity check failed.',
                details={'snapshot_expected_amount_rial': snapshot.expected_amount_rial, 'derived_expected_amount_rial': expected_rial},
                evidence=evidence,
            )
            raise FinalizationEvidenceError('Snapshot amount integrity check failed.')
        if expected_rial != evidence.amount_rial:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.AMOUNT_MISMATCH,
                summary='Verified provider amount does not match checkout snapshot.',
                details={'expected_amount_rial': expected_rial, 'actual_amount_rial': evidence.amount_rial},
                evidence=evidence,
            )
            raise FinalizationEvidenceError('Verified amount does not match checkout snapshot.')

        expected_reference = _expected_provider_reference(locked)
        if expected_reference and expected_reference != evidence.provider_reference:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT,
                summary='Verified provider reference does not match payment session.',
                details={'expected_reference': expected_reference, 'provider_reference': evidence.provider_reference},
                evidence=evidence,
            )
            raise FinalizationConflict('Verified provider reference does not match session.')

        order_reference_field = {
            Order.PaymentMethod.SEP: 'payment_ref_num',
            Order.PaymentMethod.SNAPPPAY: 'snapppay_transaction_id',
            Order.PaymentMethod.TOROBPAY: 'torob_transaction_id',
        }.get(locked.payment_method)
        order_reference = str(order_fields.get(order_reference_field) or '').strip() if order_reference_field else ''
        if order_reference != evidence.provider_reference:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT,
                summary='Order provider reference does not match verified payment evidence.',
                details={
                    'order_reference_field': order_reference_field,
                    'order_reference': order_reference,
                    'provider_reference': evidence.provider_reference,
                },
                evidence=evidence,
            )
            raise FinalizationConflict('Order provider reference does not match verified evidence.')

        # Guard against reusing a provider reference on another order.
        if locked.payment_method == Order.PaymentMethod.SEP:
            ref_conflict = Order.objects.filter(payment_ref_num=evidence.provider_reference).exclude(payment_session__pk=locked.pk).exists()
        elif locked.payment_method == Order.PaymentMethod.SNAPPPAY:
            ref_conflict = Order.objects.filter(snapppay_transaction_id=evidence.provider_reference).exclude(payment_session__pk=locked.pk).exists()
        elif locked.payment_method == Order.PaymentMethod.TOROBPAY:
            ref_conflict = Order.objects.filter(torob_transaction_id=evidence.provider_reference).exclude(payment_session__pk=locked.pk).exists()
        else:
            ref_conflict = False
        if ref_conflict:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.PROVIDER_REFERENCE_CONFLICT,
                summary='Verified provider reference was already used by another order.',
                details={'provider_reference': evidence.provider_reference},
                evidence=evidence,
            )
            raise FinalizationConflict('Verified provider reference already used by another order.')

        # Snapshot is authoritative for order creation.
        coupon_snapshot = content.get('coupon')
        coupon_id = coupon_snapshot.get('coupon_id') if isinstance(coupon_snapshot, dict) else None
        if locked.coupon_id != coupon_id:
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INTEGRITY,
                summary='Payment session coupon does not match checkout snapshot.',
                details={'session_coupon_id': locked.coupon_id, 'snapshot_coupon_id': coupon_id},
                evidence=evidence,
            )
            raise FinalizationEvidenceError('Session coupon does not match snapshot.')

        if locked.payment_method != content.get('payment_method'):
            _record_blocked(
                locked,
                case_type=PaymentReconciliationCase.CaseType.SNAPSHOT_INTEGRITY,
                summary='Payment method does not match checkout snapshot.',
                details={'session_payment_method': locked.payment_method, 'snapshot_payment_method': content.get('payment_method')},
                evidence=evidence,
            )
            raise FinalizationEvidenceError('Payment method does not match snapshot.')

        # If the snapshot carries a coupon, serialize coupon lifecycle before
        # stock or order mutation. Keep CouponCode before CouponReservation.
        prelocked_reservation = None
        prelocked_coupon = None
        if coupon_id is not None:
            from apps.orders.coupon_accounting import (
                CouponAccountingConflict,
                validate_accounting_invariant,
            )

            prelocked_coupon = CouponCode.objects.select_for_update().get(pk=coupon_id)
            validate_accounting_invariant(prelocked_coupon)
            if prelocked_coupon.is_accounting_frozen:
                raise CouponAccountingConflict('Frozen coupon cannot be consumed.')

            now = timezone.now()
            if not (prelocked_coupon.valid_from <= now <= prelocked_coupon.valid_to):
                raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

            prelocked_reservation = (
                CouponReservation.objects.select_for_update()
                .filter(
                    coupon_id=coupon_id,
                    session=locked,
                    status=CouponReservation.Status.RESERVED,
                    is_accounting_authority=True,
                    accounting_session_key=f'session:{locked.pk}',
                    expires_at__gt=now,
                )
                .order_by('pk')
                .first()
            )
            if prelocked_reservation is None:
                terminal_reservation = (
                    CouponReservation.objects.select_for_update()
                    .filter(
                        coupon_id=coupon_id,
                        session=locked,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{locked.pk}',
                    )
                    .order_by('pk')
                    .first()
                )
                _record_blocked(
                    locked,
                    case_type=PaymentReconciliationCase.CaseType.LATE_PAYMENT_AFTER_TERMINAL_RESERVATION,
                    summary='Verified payment cannot finalize because coupon reservation is missing or expired.',
                    details={'provider_reference': evidence.provider_reference, 'coupon_id': coupon_id},
                    evidence=evidence,
                    reservation=terminal_reservation,
                )
                raise FinalizationConflict('Verified payment cannot finalize because coupon reservation is missing or expired.')

        # Lock variants in deterministic order before stock mutation.
        variant_ids = sorted({item['variant_id'] for item in content['items']})
        variants = {
            v.pk: v
            for v in PerfumeVariant.objects.select_for_update()
            .filter(pk__in=variant_ids)
            .order_by('pk')
        }

        for item in content['items']:
            variant = variants.get(item['variant_id'])
            if variant is None:
                raise stock_error_cls('Selected product variant no longer exists.')
            if variant.stock < item['quantity']:
                raise stock_error_cls('Insufficient stock for selected item.')

        for item in content['items']:
            variant = variants[item['variant_id']]
            variant.stock -= item['quantity']
            variant.save(update_fields=['stock'])
            if variant.stock <= 2:
                transaction.on_commit(lambda v_id=variant.pk: notify_admin_low_stock(v_id))

        address = content['address']
        order = Order.objects.create(
            user=locked.user,
            order_number=locked.session_key,
            full_name=address.get('full_name', ''),
            phone_number=address.get('phone_number', ''),
            province=address.get('province', ''),
            city=address.get('city', ''),
            address=address.get('address', ''),
            postal_code=address.get('postal_code', ''),
            total_price=content['total_price_toman'],
            discount_amount=content['discount_amount_toman'],
            coupon_discount=content['coupon_discount_toman'],
            shipping_cost=content['shipping_cost_toman'],
            final_price=content['final_price_toman'],
            status=Order.Status.PROCESSING,
            paid_at=timezone.now(),
            coupon_id=coupon_id,
            note=locked.note,
            torob_clid=locked.torob_clid,
            **dict(order_fields),
        )

        for item in content['items']:
            OrderItem.objects.create(
                order=order,
                variant_id=item['variant_id'],
                perfume_name=item['perfume_name'],
                size=item['size'],
                quantity=item['quantity'],
                price=item['price'],
                discount_percent=item['discount_percent'],
            )

        if order.coupon_id:
            from apps.orders.coupon_accounting import (
                CouponAccountingConflict,
                CouponAccountingMismatch,
                consume_reservation,
            )
            now = timezone.now()
            reservation = prelocked_reservation
            if reservation is None:
                terminal_reservation = (
                    CouponReservation.objects.select_for_update()
                    .filter(
                        coupon_id=order.coupon_id,
                        session=locked,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{locked.pk}',
                    )
                    .order_by('pk')
                    .first()
                )
                _record_blocked(
                    locked,
                    case_type=PaymentReconciliationCase.CaseType.LATE_PAYMENT_AFTER_TERMINAL_RESERVATION,
                    summary='Verified payment cannot finalize because coupon reservation is missing or expired.',
                    details={'provider_reference': evidence.provider_reference, 'coupon_id': order.coupon_id},
                    evidence=evidence,
                    reservation=terminal_reservation,
                )
                raise FinalizationConflict('Verified payment cannot finalize because coupon reservation is missing or expired.')

            coupon = prelocked_coupon
            if coupon is None:
                coupon = CouponCode.objects.select_for_update().get(pk=order.coupon_id)
            if coupon.is_accounting_frozen:
                raise CouponAccountingConflict('Frozen coupon cannot be consumed.')
            if not (coupon.valid_from <= now <= coupon.valid_to):
                raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')
            try:
                consume_reservation(reservation.pk, order_id=order.pk)
            except (CouponAccountingConflict, CouponAccountingMismatch) as exc:
                raise FinalizationConflict(str(exc)) from exc

        locked.status = PaymentSession.Status.COMPLETED
        locked.order = order
        locked.save(update_fields=['status', 'order', 'updated_at'])

        def _notify_new_order(o_id=order.pk):
            try:
                notify_admin_new_order(o_id)
            except Exception:  # noqa: BLE001 - notification must not break a verified payment
                logger.exception('Failed to notify admin for finalized order %s', o_id)

        transaction.on_commit(_notify_new_order)

    return order
