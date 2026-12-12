"""Independent coupon accounting lifecycle services for Build A.

This module intentionally implements no checkout reservation creation, successor
recovery, TTL calculation, usage-limit increase, or payment finalization.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Optional

from django.core.exceptions import ValidationError
from django.db import IntegrityError, models, transaction
from django.conf import settings
from django.utils import timezone

from .models import (
    CouponAccountingAuditLog,
    CouponAccountingCase,
    CouponCode,
    CouponReservation,
    Order,
    PaymentSession,
)


class CouponAccountingConflict(ValidationError):
    """A lifecycle operation conflicts with current accounting state."""


class CouponAccountingMismatch(ValidationError):
    """An inconsistent state that must be recorded, never silently repaired."""


@dataclass(frozen=True)
class AccountingResult:
    action: str
    reservation: Optional[CouponReservation] = None
    coupon: Optional[CouponCode] = None
    case: Optional[CouponAccountingCase] = None


def validate_accounting_invariant(coupon: CouponCode) -> None:
    """Reject already-over-limit counter state without repairing it."""
    if coupon.used_count < 0 or coupon.reserved_count < 0:
        raise CouponAccountingMismatch('Counter values cannot be negative.')
    if coupon.used_count + coupon.reserved_count > coupon.usage_limit:
        raise CouponAccountingMismatch(
            'used_count + reserved_count exceeds usage_limit; no counter repair will be attempted.'
        )


def validate_accounting_admission(coupon: CouponCode) -> None:
    """Validate ordinary new-reservation admission capacity only."""
    validate_accounting_invariant(coupon)
    if coupon.used_count + coupon.reserved_count >= coupon.usage_limit:
        raise CouponAccountingConflict(
            'Ordinary reservation admission is exhausted.'
        )


def _mutate_consumption(coupon: CouponCode) -> tuple[int, int]:
    """Atomically move one reserved unit to used and verify rowcount."""
    before_reserved = coupon.reserved_count
    before_used = coupon.used_count
    updated = CouponCode.objects.filter(
        pk=coupon.pk,
        reserved_count__gt=0,
        used_count__lt=coupon.usage_limit,
    ).update(
        reserved_count=models.F('reserved_count') - 1,
        used_count=models.F('used_count') + 1,
    )
    if updated != 1:
        raise CouponAccountingMismatch(
            'Consumption counter update affected no row or was already inconsistent.'
        )
    coupon.refresh_from_db()
    validate_accounting_invariant(coupon)
    if coupon.reserved_count != before_reserved - 1:
        raise CouponAccountingMismatch('Consumption reserved_count mutation is inconsistent.')
    if coupon.used_count != before_used + 1:
        raise CouponAccountingMismatch('Consumption used_count mutation is inconsistent.')
    return before_reserved, before_used


def _mutate_release(coupon: CouponCode) -> int:
    """Atomically decrement reserved once and verify rowcount."""
    before_reserved = coupon.reserved_count
    updated = CouponCode.objects.filter(
        pk=coupon.pk,
        reserved_count__gt=0,
    ).update(
        reserved_count=models.F('reserved_count') - 1,
    )
    if updated != 1:
        raise CouponAccountingMismatch(
            'Release counter update affected no row or was already inconsistent.'
        )
    coupon.refresh_from_db()
    validate_accounting_invariant(coupon)
    if coupon.reserved_count != before_reserved - 1:
        raise CouponAccountingMismatch('Release reserved_count mutation is inconsistent.')
    return before_reserved


def _mutate_expiry(coupon: CouponCode) -> int:
    """Atomically decrement reserved for expiry and verify rowcount."""
    before_reserved = coupon.reserved_count
    updated = CouponCode.objects.filter(
        pk=coupon.pk,
        reserved_count__gt=0,
    ).update(
        reserved_count=models.F('reserved_count') - 1,
    )
    if updated != 1:
        raise CouponAccountingMismatch(
            'Expiry counter update affected no row or was already inconsistent.'
        )
    coupon.refresh_from_db()
    validate_accounting_invariant(coupon)
    if coupon.reserved_count != before_reserved - 1:
        raise CouponAccountingMismatch('Expiry reserved_count mutation is inconsistent.')
    return before_reserved


def validate_authority_keys(reservation: CouponReservation) -> None:
    """Validate deterministic authority key scope without changing the row."""
    expected_session = (
        f'session:{reservation.session_id}' if reservation.session_id else None
    )
    expected_order = (
        f'order:{reservation.order_id}' if reservation.order_id else None
    )

    if reservation.is_accounting_authority:
        if not (reservation.session_id or reservation.order_id):
            raise CouponAccountingMismatch(
                'Authority reservation has no session or order scope.'
            )
        if reservation.accounting_session_key != expected_session:
            raise CouponAccountingMismatch(
                'Authority session key does not match reservation scope.'
            )
        if reservation.accounting_order_key != expected_order:
            raise CouponAccountingMismatch(
                'Authority order key does not match reservation scope.'
            )
    elif reservation.accounting_session_key or reservation.accounting_order_key:
        raise CouponAccountingMismatch(
            'Non-authority reservation retains an authority key.'
        )


def create_checkout_reservation(session_id: int, coupon_id: int) -> AccountingResult:
    """Create or replay an ordinary checkout coupon reservation."""
    with transaction.atomic():
        session = PaymentSession.objects.select_for_update().get(pk=session_id)
        coupon = CouponCode.objects.select_for_update().get(pk=coupon_id)

        if session.coupon_id != coupon.pk:
            raise CouponAccountingMismatch('PaymentSession coupon scope mismatch.')

        matching = (
            CouponReservation.objects.select_for_update()
            .filter(
                coupon=coupon,
                session=session,
                is_accounting_authority=True,
                accounting_session_key=f'session:{session.pk}',
            )
            .order_by('pk')
        )
        matching_rows = list(matching)

        if len(matching_rows) > 1:
            first = matching_rows[0]
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.RESERVATION_STATE_CONFLICT,
                summary='Duplicate matching session coupon authority exists.',
                session=session,
                reservation=first,
                details={'session_id': session.pk, 'coupon_id': coupon.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                session=session,
                reservation=first,
                case=case,
                reason='Duplicate authority prevented new reservation creation.',
            )
            return AccountingResult(action='authority_conflict', reservation=first, coupon=coupon, case=case)

        if len(matching_rows) == 1:
            reservation = matching_rows[0]
            validate_authority_keys(reservation)
            if reservation.status == CouponReservation.Status.RESERVED:
                validate_accounting_invariant(coupon)
                return AccountingResult(action='reservation_already_exists', reservation=reservation, coupon=coupon)
            return AccountingResult(action='terminal_reservation', reservation=reservation, coupon=coupon)

        conflicting = (
            CouponReservation.objects.select_for_update()
            .filter(
                session=session,
                is_accounting_authority=True,
            )
            .exclude(coupon=coupon)
            .order_by('pk')
        )
        conflicting_rows = list(conflicting)
        if conflicting_rows:
            first = conflicting_rows[0]
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.RESERVATION_STATE_CONFLICT,
                summary='PaymentSession already has conflicting coupon authority.',
                session=session,
                reservation=first,
                details={'session_id': session.pk, 'coupon_id': coupon.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                session=session,
                reservation=first,
                case=case,
                reason='Conflicting authority prevented reservation creation.',
            )
            return AccountingResult(action='authority_conflict', reservation=first, coupon=coupon, case=case)

        if not getattr(settings, 'COUPON_RESERVATIONS_ENABLED', False):
            return AccountingResult(action='reservations_disabled', coupon=coupon)

        now = timezone.now()
        if coupon.is_accounting_frozen:
            raise CouponAccountingConflict('Frozen coupon cannot accept new reservations.')
        if not coupon.is_active:
            raise CouponAccountingConflict('Coupon is inactive.')
        if not (coupon.valid_from <= now <= coupon.valid_to):
            raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

        validate_accounting_invariant(coupon)
        validate_accounting_admission(coupon)

        expires_at = session.created_at + timedelta(minutes=settings.COUPON_RESERVATION_TTL_MINUTES)
        grace_until = expires_at

        if coupon.valid_to < expires_at:
            raise CouponAccountingConflict(
                'Coupon valid_to expires before the PaymentSession reservation window.'
            )

        before_reserved = coupon.reserved_count
        updated = CouponCode.objects.filter(
            pk=coupon.pk,
            reserved_count=coupon.reserved_count,
        ).update(reserved_count=models.F('reserved_count') + 1)
        if updated != 1:
            raise CouponAccountingMismatch('Reservation counter update affected no row.')

        coupon.refresh_from_db()
        validate_accounting_invariant(coupon)

        reservation = CouponReservation(
            coupon=coupon,
            session=session,
            status=CouponReservation.Status.RESERVED,
            origin=CouponReservation.Origin.CHECKOUT,
            is_accounting_authority=True,
            expires_at=expires_at,
            grace_until=grace_until,
        )
        reservation._apply_authority_keys()
        reservation.full_clean()
        try:
            reservation.save()
        except IntegrityError as exc:
            raise CouponAccountingConflict('Duplicate coupon authority prevented reservation creation.') from exc

        append_accounting_audit(
            coupon=coupon,
            event=CouponAccountingAuditLog.Event.RESERVATION_CREATED,
            session=session,
            reservation=reservation,
            reason='Checkout coupon reservation created.',
            before_reserved_count=before_reserved,
            after_reserved_count=coupon.reserved_count,
        )
        return AccountingResult(action='reservation_created', reservation=reservation, coupon=coupon)


def _counter_snapshot(coupon: CouponCode) -> dict:
    return {
        'before_reserved_count': coupon.reserved_count,
        'after_reserved_count': coupon.reserved_count,
        'before_used_count': coupon.used_count,
        'after_used_count': coupon.used_count,
        'before_legacy_unattributed_count': coupon.legacy_unattributed_count,
        'after_legacy_unattributed_count': coupon.legacy_unattributed_count,
        'before_usage_limit': coupon.usage_limit,
        'after_usage_limit': coupon.usage_limit,
        'before_is_frozen': coupon.is_accounting_frozen,
        'after_is_frozen': coupon.is_accounting_frozen,
        'before_frozen_reason': coupon.frozen_reason,
        'after_frozen_reason': coupon.frozen_reason,
        'before_legacy_baseline_established_at': coupon.legacy_baseline_established_at,
        'after_legacy_baseline_established_at': coupon.legacy_baseline_established_at,
        'before_legacy_baseline_source': coupon.legacy_baseline_source,
        'after_legacy_baseline_source': coupon.legacy_baseline_source,
    }


def append_accounting_audit(*, coupon, event, actor_type='system',
                           actor_id=None, actor_label='', session=None,
                           order=None, reservation=None, case=None,
                           reason='', metadata=None, **before_after) -> CouponAccountingAuditLog:
    """Append an accounting audit row only after relationship validation."""
    if coupon.pk is None:
        raise CouponAccountingMismatch('Audit coupon must be persisted.')
    if actor_type not in CouponAccountingAuditLog.ActorType.values:
        raise CouponAccountingMismatch('Audit actor type is unapproved.')
    if event not in CouponAccountingAuditLog.Event.values:
        raise CouponAccountingMismatch('Audit event type is unapproved.')
    if session is not None and reservation is not None:
        if reservation.session_id != session.pk:
            raise CouponAccountingMismatch('Audit session does not match reservation scope.')
    if order is not None and reservation is not None:
        if reservation.order_id not in (None, order.pk):
            raise CouponAccountingMismatch('Audit order does not match reservation scope.')
    if case is not None:
        if case.coupon_id != coupon.pk:
            raise CouponAccountingMismatch('Audit case does not belong to coupon.')
        if reservation is not None and case.subject_reservation_id not in (None, reservation.pk):
            raise CouponAccountingMismatch('Audit case does not belong to reservation.')

    data = _counter_snapshot(coupon)
    data.update(before_after)
    data.update({
        'coupon': coupon,
        'event': event,
        'actor_type': actor_type,
        'actor_id': actor_id,
        'actor_label': actor_label,
        'session': session,
        'order': order,
        'reservation': reservation,
        'case': case,
        'reason': reason,
        'metadata': metadata or {},
    })
    return CouponAccountingAuditLog.append(**data)


def _find_or_create_mismatch_case(*, coupon: CouponCode,
                                  case_type: str, summary: str,
                                  session: Optional[PaymentSession] = None,
                                  order: Optional[Order] = None,
                                  reservation: Optional[CouponReservation] = None,
                                  details: Optional[dict] = None) -> CouponAccountingCase:
    """Reuse or open an accepted accounting mismatch case; never repair counters."""
    qs = CouponAccountingCase.objects.select_for_update().filter(
        coupon=coupon,
        case_type=case_type,
        status=CouponAccountingCase.Status.OPEN,
    )
    if reservation is not None:
        qs = qs.filter(subject_reservation=reservation)
        if reservation.coupon_id != coupon.pk:
            raise CouponAccountingMismatch('Mismatch reservation does not belong to coupon.')
    elif session is not None:
        qs = qs.filter(session=session)
    elif order is not None:
        qs = qs.filter(order=order)

    case = qs.order_by('pk').first()
    if case is not None:
        return case

    case = CouponAccountingCase(
        coupon=coupon,
        session=session,
        order=order,
        subject_reservation=reservation,
        case_type=case_type,
        status=CouponAccountingCase.Status.OPEN,
        summary=summary,
        details=details or {},
    )
    case.full_clean()
    case.save()
    return case


def establish_coupon_accounting_baseline(
    coupon_id: int,
    *,
    source: str,
    actor_type: str = CouponAccountingAuditLog.ActorType.SYSTEM,
    actor_id: Optional[str] = None,
    actor_label: str = '',
) -> AccountingResult:
    if source not in ('migration', 'backfill', 'admin_case'):
        raise CouponAccountingMismatch('Invalid or unapproved baseline source.')
    """Write-once coupon baseline under the CouponCode lock."""
    with transaction.atomic():
        coupon = (
            CouponCode.objects.select_for_update()
            .get(pk=coupon_id)
        )

        if coupon.legacy_baseline_established_at is not None:
            return AccountingResult(action='baseline_already_established', coupon=coupon)

        counted_authority = CouponReservation.objects.select_for_update().filter(
            coupon=coupon,
            is_accounting_authority=True,
        ).order_by('pk')
        first_authority = counted_authority.first()
        if first_authority is not None:
            validate_authority_keys(first_authority)
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
                summary='Baseline establishment rejected: counted authority reservation already exists.',
                reservation=first_authority,
                details={'reservation_id': first_authority.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                actor_type=actor_type,
                actor_id=actor_id,
                actor_label=actor_label,
                reservation=first_authority,
                case=case,
                reason='Baseline establishment is write-once and cannot follow counted authority creation.',
            )
            return AccountingResult(action='baseline_blocked', coupon=coupon, case=case)

        before = _counter_snapshot(coupon)
        coupon.legacy_baseline_established_at = timezone.now()
        coupon.legacy_baseline_source = source
        coupon.save(update_fields=[
            'legacy_baseline_established_at',
            'legacy_baseline_source',
        ])

        append_accounting_audit(
            coupon=coupon,
            event=CouponAccountingAuditLog.Event.BACKFILL_RECORDED,
            actor_type=actor_type,
            actor_id=actor_id,
            actor_label=actor_label,
            reason='Write-once accounting baseline established.',
            before_legacy_baseline_established_at=before['before_legacy_baseline_established_at'],
            after_legacy_baseline_established_at=coupon.legacy_baseline_established_at,
            before_legacy_baseline_source=before['before_legacy_baseline_source'],
            after_legacy_baseline_source=coupon.legacy_baseline_source,
        )
        return AccountingResult(action='baseline_established', coupon=coupon)


def consume_reservation(reservation_id: int, *, order_id: int) -> AccountingResult:
    """Transfer reserved capacity to used for one verified order."""
    with transaction.atomic():
        reservation_stub = (
            CouponReservation.objects.select_related('session', 'coupon')
            .get(pk=reservation_id)
        )
        if reservation_stub.session_id:
            session = PaymentSession.objects.select_for_update().get(pk=reservation_stub.session_id)
        else:
            session = None
        order = Order.objects.select_for_update().get(pk=order_id)
        coupon = CouponCode.objects.select_for_update().get(pk=reservation_stub.coupon_id)
        reservation = (
            CouponReservation.objects.select_for_update()
            .select_related('coupon', 'session', 'order')
            .get(pk=reservation_id, coupon=coupon)
        )

        if reservation.coupon_id != coupon.pk:
            raise CouponAccountingMismatch('Reservation coupon scope mismatch.')
        if reservation.status == CouponReservation.Status.CONSUMED:
            if reservation.order_id == order.pk:
                validate_authority_keys(reservation)
                validate_accounting_invariant(coupon)
                return AccountingResult(
                    action='already_consumed', reservation=reservation, coupon=coupon,
                )
            raise CouponAccountingMismatch(
                'Consumed reservation is already attached to a different order.'
            )

        if reservation.status != CouponReservation.Status.RESERVED:
            raise CouponAccountingConflict(
                'Only a reserved coupon reservation can be consumed.'
            )

        validate_authority_keys(reservation)
        validate_accounting_invariant(coupon)

        if reservation.expires_at is None:
            raise CouponAccountingMismatch('Reserved reservation has no persisted expires_at.')
        if timezone.now() >= reservation.expires_at:
            raise CouponAccountingConflict('Reservation is hard-expired and cannot be consumed.')

        if reservation.session_id:
            if session.order_id and session.order_id != order.pk:
                raise CouponAccountingMismatch(
                    'PaymentSession is already linked to a different order.'
                )

        if reservation.order_id not in (None, order.pk):
            raise CouponAccountingMismatch(
                'Reservation is already attached to a different order.'
            )

        if coupon.reserved_count <= 0:
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
                summary='Consumption rejected: reserved_count is zero but reservation is reserved.',
                reservation=reservation,
                order=order,
                details={'reservation_id': reservation.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                reservation=reservation,
                case=case,
                order=order,
                reason='Consumption did not change counters because reserved_count was inconsistent.',
            )
            return AccountingResult(action='consumption_blocked', reservation=reservation, coupon=coupon, case=case)

        if coupon.used_count + 1 > coupon.usage_limit:
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.LIMIT_CONFLICT,
                summary='Consumption rejected: usage limit would be exceeded.',
                session=reservation.session,
                reservation=reservation,
                order=order,
                details={'reservation_id': reservation.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                reservation=reservation,
                case=case,
                session=reservation.session,
                order=order,
                reason='Consumption did not change counters because usage limit would be exceeded.',
            )
            return AccountingResult(action='consumption_blocked', reservation=reservation, coupon=coupon, case=case)

        before_reserved, before_used = _mutate_consumption(coupon)

        reservation.order = order
        reservation.status = CouponReservation.Status.CONSUMED
        reservation.consumed_at = timezone.now()
        reservation.counted_in_used_count = True
        reservation.counted_at = reservation.consumed_at
        reservation.save(update_fields=[
            'order',
            'status',
            'consumed_at',
            'counted_in_used_count',
            'counted_at',
        ])

        append_accounting_audit(
            coupon=coupon,
            event=CouponAccountingAuditLog.Event.RESERVATION_CONSUMED,
            session=reservation.session,
            order=order,
            reservation=reservation,
            reason='Reserved capacity transferred to used count.',
            before_reserved_count=before_reserved,
            after_reserved_count=coupon.reserved_count,
            before_used_count=before_used,
            after_used_count=coupon.used_count,
        )
        return AccountingResult(action='consumed', reservation=reservation, coupon=coupon)


def release_reservation(reservation_id: int, *, reason: str) -> AccountingResult:
    """Release only a reserved row. Consumed rows remain terminal."""
    with transaction.atomic():
        reservation_stub = (
            CouponReservation.objects.select_related('coupon', 'session')
            .get(pk=reservation_id)
        )
        if reservation_stub.session_id:
            PaymentSession.objects.select_for_update().get(pk=reservation_stub.session_id)
        coupon = CouponCode.objects.select_for_update().get(pk=reservation_stub.coupon_id)
        reservation = (
            CouponReservation.objects.select_for_update()
            .select_related('coupon', 'session', 'order')
            .get(pk=reservation_id, coupon=coupon)
        )

        validate_authority_keys(reservation)
        validate_accounting_invariant(coupon)

        if reservation.status == CouponReservation.Status.RELEASED:
            return AccountingResult(action='already_released', reservation=reservation, coupon=coupon)
        if reservation.status == CouponReservation.Status.CONSUMED:
            raise CouponAccountingConflict(
                'Consumed reservation is terminal; refund/cancellation must not reverse it.'
            )
        if reservation.status == CouponReservation.Status.EXPIRED:
            return AccountingResult(action='already_expired', reservation=reservation, coupon=coupon)
        if reservation.status != CouponReservation.Status.RESERVED:
            raise CouponAccountingConflict('Unknown or unsupported reservation state.')

        if coupon.reserved_count <= 0:
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
                summary='Release rejected: reserved_count is zero but reservation is reserved.',
                session=reservation.session,
                reservation=reservation,
                details={'reservation_id': reservation.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                reservation=reservation,
                case=case,
                session=reservation.session,
                reason='Release did not change counters because reserved_count was inconsistent.',
            )
            return AccountingResult(action='release_blocked', reservation=reservation, coupon=coupon, case=case)

        before_reserved = _mutate_release(coupon)

        reservation.status = CouponReservation.Status.RELEASED
        reservation.released_at = timezone.now()
        reservation.release_reason = reason
        reservation.save(update_fields=['status', 'released_at', 'release_reason'])

        append_accounting_audit(
            coupon=coupon,
            event=CouponAccountingAuditLog.Event.RESERVATION_RELEASED,
            session=reservation.session,
            order=reservation.order,
            reservation=reservation,
            reason=reason,
            before_reserved_count=before_reserved,
            after_reserved_count=coupon.reserved_count,
        )
        return AccountingResult(action='released', reservation=reservation, coupon=coupon)


def expire_reservation(reservation_id: int) -> AccountingResult:
    """Expire one existing reserved row using server time and persisted expires_at."""
    now = timezone.now()
    with transaction.atomic():
        reservation_stub = (
            CouponReservation.objects.only('coupon_id')
            .get(pk=reservation_id)
        )
        coupon = CouponCode.objects.select_for_update().get(pk=reservation_stub.coupon_id)
        reservation = (
            CouponReservation.objects.select_for_update()
            .select_related('coupon', 'session')
            .get(pk=reservation_id, coupon=coupon)
        )

        validate_authority_keys(reservation)
        validate_accounting_invariant(coupon)

        if reservation.status == CouponReservation.Status.EXPIRED:
            return AccountingResult(action='already_expired', reservation=reservation, coupon=coupon)
        if reservation.status == CouponReservation.Status.CONSUMED:
            raise CouponAccountingConflict(
                'Consumed reservation is terminal and cannot expire.'
            )
        if reservation.status == CouponReservation.Status.RELEASED:
            return AccountingResult(action='already_released', reservation=reservation, coupon=coupon)
        if reservation.status != CouponReservation.Status.RESERVED:
            raise CouponAccountingConflict('Unknown or unsupported reservation state.')

        if reservation.expires_at is None:
            raise CouponAccountingMismatch(
                'Reserved row has no persisted expires_at.'
            )
        if now < reservation.expires_at:
            return AccountingResult(action='not_expired', reservation=reservation, coupon=coupon)

        if coupon.reserved_count <= 0:
            case = _find_or_create_mismatch_case(
                coupon=coupon,
                case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
                summary='Expiry rejected: reserved_count is zero but reservation is reserved.',
                session=reservation.session,
                reservation=reservation,
                details={'reservation_id': reservation.pk},
            )
            append_accounting_audit(
                coupon=coupon,
                event=CouponAccountingAuditLog.Event.CASE_OPENED,
                reservation=reservation,
                case=case,
                session=reservation.session,
                reason='Expiry did not change counters because reserved_count was inconsistent.',
            )
            return AccountingResult(action='expiry_blocked', reservation=reservation, coupon=coupon, case=case)

        before_reserved = _mutate_expiry(coupon)

        reservation.status = CouponReservation.Status.EXPIRED
        reservation.expired_at = now
        reservation.save(update_fields=['status', 'expired_at'])

        append_accounting_audit(
            coupon=coupon,
            event=CouponAccountingAuditLog.Event.RESERVATION_EXPIRED,
            session=reservation.session,
            reservation=reservation,
            reason='Persisted reservation expiry elapsed.',
            before_reserved_count=before_reserved,
            after_reserved_count=coupon.reserved_count,
        )
        return AccountingResult(action='expired', reservation=reservation, coupon=coupon)


def expire_due_reservations(*, limit: Optional[int] = None) -> dict:
    """Expire a bounded batch using CouponCode -> sorted reservation IDs."""
    if limit is None:
        limit = settings.COUPON_RESERVATION_EXPIRY_BATCH_LIMIT
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise CouponAccountingMismatch('Expiry batch limit must be a positive integer.')

    now = timezone.now()
    expired = 0
    skipped = 0

    candidate_ids = list(
        CouponReservation.objects.filter(
            status=CouponReservation.Status.RESERVED,
            expires_at__isnull=False,
            expires_at__lte=now,
        ).order_by('coupon_id', 'pk').values_list('pk', flat=True)[:limit]
    )

    coupon_ids = list(
        CouponReservation.objects.filter(pk__in=candidate_ids)
        .order_by('coupon_id')
        .values_list('coupon_id', flat=True)
        .distinct()
    )

    for coupon_id in coupon_ids:
        with transaction.atomic():
            coupon = CouponCode.objects.select_for_update().get(pk=coupon_id)
            reservation_ids = sorted(
                CouponReservation.objects.filter(
                    pk__in=candidate_ids,
                    coupon=coupon,
                ).values_list('pk', flat=True)
            )
            rows = (
                CouponReservation.objects.select_for_update()
                .filter(pk__in=reservation_ids)
                .order_by('pk')
            )
            for reservation in rows:
                if reservation.status != CouponReservation.Status.RESERVED:
                    skipped += 1
                    continue
                if reservation.expires_at is None or reservation.expires_at > now:
                    skipped += 1
                    continue

                validate_authority_keys(reservation)
                validate_accounting_invariant(coupon)

                if coupon.reserved_count <= 0:
                    case = _find_or_create_mismatch_case(
                        coupon=coupon,
                        case_type=CouponAccountingCase.CaseType.COUNTER_MISMATCH,
                        summary='Expiry rejected: reserved_count is zero but reservation is reserved.',
                        session=reservation.session,
                        reservation=reservation,
                        details={'reservation_id': reservation.pk},
                    )
                    append_accounting_audit(
                        coupon=coupon,
                        event=CouponAccountingAuditLog.Event.CASE_OPENED,
                        reservation=reservation,
                        case=case,
                        session=reservation.session,
                        reason='Expiry did not change counters because reserved_count was inconsistent.',
                    )
                    skipped += 1
                    continue

                before_reserved = coupon.reserved_count
                coupon.reserved_count -= 1
                coupon.save(update_fields=['reserved_count'])

                reservation.status = CouponReservation.Status.EXPIRED
                reservation.expired_at = now
                reservation.save(update_fields=['status', 'expired_at'])

                append_accounting_audit(
                    coupon=coupon,
                    event=CouponAccountingAuditLog.Event.RESERVATION_EXPIRED,
                    session=reservation.session,
                    reservation=reservation,
                    reason='Persisted reservation expiry elapsed.',
                    before_reserved_count=before_reserved,
                    after_reserved_count=coupon.reserved_count,
                )
                expired += 1

    return {'expired': expired, 'skipped': skipped}


