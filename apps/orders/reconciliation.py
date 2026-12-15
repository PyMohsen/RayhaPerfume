"""Payment reconciliation services.

Provider calls always happen outside database transactions. This module routes
verified successes to :func:`finalize_verified_session_payment`, records
definitive failures without inventing local success, and keeps unknown outcomes
pending until authoritative evidence arrives.

The DirectPayment helpers are intentionally independent of orders, stock, and
coupon accounting; they were extracted from the views layer so management
commands never import views.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from apps.products.models import PerfumeVariant

from .coupon_accounting import (
    CouponAccountingConflict,
    CouponAccountingMismatch,
    append_accounting_audit,
    release_reservation,
)
from .eitaayar import (
    notify_admin_direct_payment,
    notify_admin_new_order,
    notify_admin_low_stock,
)
from .finalization import (
    FinalizationConflict,
    FinalizationEvidenceError,
    VerifiedPaymentEvidence,
    finalize_verified_session_payment,
)
from .models import (
    CouponAccountingCase,
    CouponCode,
    CouponReservation,
    DirectPayment,
    FinancialEvidence,
    Order,
    PaymentReconciliationCase,
    PaymentRefund,
    PaymentSession,
    PaymentVoid,
)
from .snapppay import (
    SnappPayError,
    SnappPayService,
    SnappPayTerminalError,
    SnappPayTimeoutError,
)
from .torobpay import (
    TorobPayError,
    TorobPayService,
    TorobPayTerminalError,
    TorobPayTimeoutError,
)

logger = logging.getLogger(__name__)

GATEWAY_TERMINAL_STATES = {'REVERT', 'CANCEL', 'CANCELED', 'FAILED', 'EXPIRED'}

_STALE_POLICIES = {'retain', 'expire_local'}


class LateCouponReservationPayment(Exception):
    """A verified provider payment arrived without a live reservation authority."""


@dataclass(frozen=True)
class ReconcileResult:
    outcome: str
    order: object | None = None
    case: object | None = None
    detail_code: str = ''
    message: str = ''


# ---------------------------------------------------------------------------
# Shared evidence / case helpers
# ---------------------------------------------------------------------------


def _append_evidence(
    session: PaymentSession,
    *,
    kind: str,
    provider: str,
    provider_reference: str,
    amount_rial: int | None,
    payload: dict,
    actor_label: str,
    case=None,
):
    canonical = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')
    ).encode('utf-8')
    payload_hash = hashlib.sha256(canonical).hexdigest()
    if FinancialEvidence.objects.filter(
        session=session, kind=kind, payload_hash=payload_hash
    ).exists():
        return None
    return FinancialEvidence.append(
        session=session,
        reconciliation_case=case,
        kind=kind,
        provider=provider,
        provider_reference=provider_reference[:128],
        amount_rial=amount_rial,
        currency='IRR',
        payload_hash=payload_hash,
        payload=payload,
        observed_at=timezone.now(),
        actor_label=actor_label[:150],
    )


def _ensure_payment_case(
    session: PaymentSession,
    *,
    case_type: str,
    summary: str,
    details: dict,
    reservation=None,
):
    case = PaymentReconciliationCase.objects.filter(
        session=session,
        case_type=case_type,
        status=PaymentReconciliationCase.Status.OPEN,
    ).first()
    if case is not None:
        return case, False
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
        return (
            PaymentReconciliationCase.objects.get(open_case_key=case.open_case_key),
            False,
        )
    return case, True


def _authority_reservation(session: PaymentSession):
    return (
        CouponReservation.objects.filter(
            session=session, is_accounting_authority=True
        )
        .order_by('pk')
        .first()
    )


def _release_authority_for_failure(session: PaymentSession, *, reason: str):
    """Release a still-reserved authority row; never repair terminal rows."""
    reservation = _authority_reservation(session)
    if reservation is None:
        return None
    if reservation.status != CouponReservation.Status.RESERVED:
        _ensure_payment_case(
            session,
            case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_CONFLICT,
            summary='Definitive failure arrived after the coupon reservation became terminal.',
            details={
                'reservation_id': reservation.pk,
                'reservation_status': reservation.status,
            },
            reservation=reservation,
        )
        return None
    try:
        return release_reservation(
            reservation.pk, reason=CouponReservation.ReleaseReason.SESSION_FAILED
        )
    except (CouponAccountingConflict, CouponAccountingMismatch) as exc:
        _ensure_payment_case(
            session,
            case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_CONFLICT,
            summary='Definitive failure could not release the coupon reservation.',
            details={'reservation_id': reservation.pk, 'reason': str(exc)[:500]},
            reservation=reservation,
        )
        return None


def _revoke_session_grants(session: PaymentSession) -> None:
    for grant in session.result_grants.filter(revoked_at__isnull=True):
        grant.revoke()


def _mark_session_failed(
    session: PaymentSession,
    *,
    provider: str,
    provider_reference: str = '',
    reason: str,
    payload: dict | None = None,
) -> PaymentSession:
    """Terminal failure with reservation release and evidence in one transaction.

    Locks ``PaymentSession`` (rank 1) then delegates the reservation release to
    the coupon accounting service (``CouponCode`` rank 5 -> reservation rank 6).
    """
    with transaction.atomic():
        locked = PaymentSession.objects.select_for_update().get(pk=session.pk)
        if locked.status != PaymentSession.Status.PENDING:
            return locked
        locked.status = PaymentSession.Status.FAILED
        locked.save(update_fields=['status', 'updated_at'])
        _release_authority_for_failure(locked, reason=reason)
        _revoke_session_grants(locked)
        _append_evidence(
            locked,
            kind=FinancialEvidence.Kind.PROVIDER_STATUS,
            provider=provider,
            provider_reference=provider_reference,
            amount_rial=None,
            payload=payload
            or {
                'session_id': locked.pk,
                'provider': provider,
                'provider_reference': provider_reference,
                'outcome': 'definitive_failure',
                'reason': reason,
            },
            actor_label='payment_reconciliation',
        )
        return locked


def _record_unknown(
    session: PaymentSession,
    *,
    provider: str,
    provider_reference: str = '',
    reason: str,
    payload: dict | None = None,
    case_on_stale: bool = False,
) -> None:
    """Keep the session pending and retain the reservation; record evidence only.

    When the session is already past its expiry window, also open or reuse the
    documented ``provider_status_unavailable`` case. Age alone still never
    changes the session state or releases capacity.
    """
    _append_evidence(
        session,
        kind=FinancialEvidence.Kind.PROVIDER_STATUS,
        provider=provider,
        provider_reference=provider_reference,
        amount_rial=None,
        payload=payload
        or {
            'session_id': session.pk,
            'provider': provider,
            'provider_reference': provider_reference,
            'outcome': 'unknown',
            'reason': reason,
        },
        actor_label='payment_reconciliation',
    )
    if case_on_stale:
        _ensure_payment_case(
            session,
            case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_UNAVAILABLE,
            summary='Provider status is unavailable for a stale pending session.',
            details={
                'session_id': session.pk,
                'provider': provider,
                'provider_reference': provider_reference,
                'reason': reason,
            },
        )


def _verified_evidence(
    *, provider: str, provider_reference: str, amount_rial: int
) -> VerifiedPaymentEvidence:
    return VerifiedPaymentEvidence(
        provider=provider,
        provider_reference=str(provider_reference),
        amount_rial=amount_rial,
    )


# ---------------------------------------------------------------------------
# Session provider verification (shared with the views layer)
# ---------------------------------------------------------------------------


def _finalize_session_to_order(
    payment_session,
    *,
    order_fields,
    stock_error_cls=ValueError,
    verified_evidence=None,
):
    if verified_evidence is None:
        raise FinalizationEvidenceError(
            'Verified payment evidence is required for finalization.'
        )
    return finalize_verified_session_payment(
        payment_session,
        evidence=verified_evidence,
        order_fields=order_fields,
        stock_error_cls=stock_error_cls,
    )


def verify_and_create_snapppay_order(payment_session, *, service_cls=None):
    """Confirm SnappPay payment once, verify & settle, and materialize Order."""
    service_cls = service_cls or SnappPayService
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return payment_session.order

    lock_key = f'snapppay_verify_lock:{payment_session.session_key}'
    lock_acquired = cache.add(lock_key, '1', timeout=45)
    if not lock_acquired:
        for _ in range(6):
            time.sleep(0.5)
            refreshed = PaymentSession.objects.select_related('order').filter(
                pk=payment_session.pk
            ).first()
            if (
                refreshed
                and refreshed.status == PaymentSession.Status.COMPLETED
                and refreshed.order
            ):
                return refreshed.order
        raise SnappPayTimeoutError(
            'تراکنش اسنپ‌پی در حال تأیید است؛ لطفاً چند لحظه بعد دوباره بررسی کنید.'
        )

    try:
        refreshed = PaymentSession.objects.select_related('order').get(
            pk=payment_session.pk
        )
        if refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
            return refreshed.order

        service = service_cls()

        for item_data in refreshed.items_data:
            variant_id = item_data.get('variant_id')
            qty = item_data.get('quantity', 1)
            if variant_id:
                variant = PerfumeVariant.objects.filter(pk=variant_id).first()
                if not variant or variant.stock < qty:
                    reverted = False
                    try:
                        service.revert(refreshed.snapppay_payment_token)
                        reverted = True
                    except SnappPayError:
                        pass
                    err_cls = SnappPayTerminalError if reverted else SnappPayError
                    raise err_cls(
                        'موجودی کالای انتخابی به اتمام رسیده است؛ وجه به حساب شما بازگردانده می‌شود.'
                    )

        tx_id = service.verify_and_settle_transaction(
            payment_token=refreshed.snapppay_payment_token,
            expected_transaction_id=refreshed.snapppay_transaction_id,
            expected_amount_toman=refreshed.final_price,
        )

        status_data = service.get_status(refreshed.snapppay_payment_token)
        status = service._validate_status_payload(
            status_data,
            refreshed.snapppay_transaction_id,
            refreshed.final_price,
        )
        amount_rial = int(status_data['amount'])
        status_tx = str(status_data.get('transactionId') or '')
        if status != 'SETTLE' or status_tx != str(tx_id):
            raise SnappPayTerminalError('SnappPay settled status/reference mismatch.')

        if (
            Order.objects.filter(snapppay_transaction_id=tx_id)
            .exclude(payment_session__pk=refreshed.pk)
            .exists()
            or DirectPayment.objects.filter(snapppay_transaction_id=tx_id).exists()
        ):
            raise SnappPayTerminalError(
                'This SnappPay transaction reference has already been used.'
            )

        return _finalize_session_to_order(
            refreshed,
            order_fields={
                'payment_method': Order.PaymentMethod.SNAPPPAY,
                'snapppay_payment_token': refreshed.snapppay_payment_token,
                'snapppay_transaction_id': tx_id,
                'snapppay_cart_id': refreshed.pk,
                'ref_id': tx_id,
            },
            stock_error_cls=SnappPayError,
            verified_evidence=_verified_evidence(
                provider='snapppay',
                provider_reference=str(tx_id),
                amount_rial=amount_rial,
            ),
        )
    finally:
        cache.delete(lock_key)


def verify_and_create_torobpay_order(payment_session, *, service_cls=None):
    """Confirm the provider's current state, settle if needed, and create order once."""
    service_cls = service_cls or TorobPayService
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return payment_session.order

    lock_key = f'torobpay_verify_lock:{payment_session.session_key}'
    lock_acquired = cache.add(lock_key, '1', timeout=45)
    if not lock_acquired:
        for _ in range(6):
            time.sleep(0.5)
            refreshed = PaymentSession.objects.select_related('order').filter(
                pk=payment_session.pk
            ).first()
            if (
                refreshed
                and refreshed.status == PaymentSession.Status.COMPLETED
                and refreshed.order
            ):
                return refreshed.order
        raise TorobPayTimeoutError(
            'در حال بررسی تراکنش ترب‌پی هستیم. لطفاً بعداً دوباره بررسی کنید.'
        )

    try:
        refreshed = PaymentSession.objects.select_related('order').get(
            pk=payment_session.pk
        )
        if refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
            return refreshed.order

        service = service_cls()
        expected_amount_rial = int(refreshed.final_price) * 10

        def settled_transaction(status):
            try:
                amount_rial = int(status.get('amount'))
            except (TypeError, ValueError):
                amount_rial = None
            transaction_id = str(status.get('transactionId') or '')
            state = str(status.get('status') or '').upper()
            if (
                state not in ('SETTLE', 'SETTLED')
                or amount_rial != expected_amount_rial
                or not transaction_id
            ):
                raise TorobPayError(
                    'وضعیت نهایی یا مبلغ سفارش در ترب‌پی تأیید نشد.'
                )
            return transaction_id, amount_rial

        def _is_settled_state(value):
            return str(value or '').upper() in ('SETTLE', 'SETTLED', 'SUCCESS', 'DONE')

        def _is_verified_state(value):
            return str(value or '').upper() in ('VERIFY', 'VERIFIED')

        def _is_pending_state(value):
            return str(value or '').upper() in ('PENDING', 'PENDING_VERIFY', 'PENDING_SETTLE')

        def _settle_and_confirm(expected_tx=None):
            settlement = service.settle(refreshed.torob_payment_token)
            tx_id = str(settlement.get('transactionId') or expected_tx or '')
            settled_status = service.get_status(refreshed.torob_payment_token)
            settled_tx, amount_rial = settled_transaction(settled_status)
            if tx_id and settled_tx != tx_id:
                raise TorobPayTerminalError(
                    'شناسه تراکنش تسویه‌شده ترب‌پی مطابقت نداشت.'
                )
            if expected_tx and settled_tx != expected_tx:
                raise TorobPayTerminalError(
                    'شناسه تراکنش تسویه‌شده ترب‌پی با تأیید مطابقت نداشت.'
                )
            return settled_tx, amount_rial

        try:
            status = service.get_status(refreshed.torob_payment_token)
            state = str(status.get('status') or '').upper()
            if _is_settled_state(state):
                transaction_id, amount_rial = settled_transaction(status)
            elif _is_pending_state(state):
                verification = service.verify(refreshed.torob_payment_token)
                verified_transaction_id = str(verification.get('transactionId') or '')
                if not verified_transaction_id:
                    verified_transaction_id = str(status.get('transactionId') or '')
                transaction_id, amount_rial = _settle_and_confirm(expected_tx=verified_transaction_id or None)
            elif _is_verified_state(state):
                expected_tx = str(status.get('transactionId') or '') or None
                transaction_id, amount_rial = _settle_and_confirm(expected_tx=expected_tx)
            elif state in GATEWAY_TERMINAL_STATES:
                raise TorobPayTerminalError('تراکنش ترب‌پی لغو یا برگشت خورده است.')
            else:
                # Unknown-but-possibly-confirmable state: try settle before giving up.
                expected_tx = str(status.get('transactionId') or '') or None
                try:
                    transaction_id, amount_rial = _settle_and_confirm(expected_tx=expected_tx)
                except TorobPayError:
                    raise TorobPayError(f'وضعیت پرداخت در ترب‌پی قابل تأیید خودکار نیست ({state or "نامشخص"}).')
        except TorobPayTerminalError:
            raise
        except TorobPayError as payment_error:
            settled_status = service.get_status(refreshed.torob_payment_token)
            try:
                transaction_id, amount_rial = settled_transaction(settled_status)
            except TorobPayError:
                settled_state = str(settled_status.get('status') or '').upper()
                if settled_state in GATEWAY_TERMINAL_STATES:
                    raise TorobPayTerminalError(
                        'تراکنش ترب‌پی لغو یا برگشت خورده است.'
                    ) from payment_error
                if _is_verified_state(settled_state):
                    try:
                        transaction_id, amount_rial = _settle_and_confirm(
                            expected_tx=str(settled_status.get('transactionId') or '') or None
                        )
                    except TorobPayError:
                        raise payment_error
                else:
                    raise payment_error

        if (
            Order.objects.filter(torob_transaction_id=transaction_id)
            .exclude(payment_session__pk=refreshed.pk)
            .exists()
            or DirectPayment.objects.filter(torob_transaction_id=transaction_id).exists()
        ):
            raise TorobPayTerminalError(
                'این شناسه تراکنش ترب‌پی قبلاً در سیستم ثبت شده است.'
            )

        return _finalize_session_to_order(
            refreshed,
            order_fields={
                'payment_method': Order.PaymentMethod.TOROBPAY,
                'torob_payment_token': refreshed.torob_payment_token,
                'torob_transaction_id': transaction_id,
                'ref_id': transaction_id,
            },
            stock_error_cls=TorobPayError,
            verified_evidence=_verified_evidence(
                provider='torobpay',
                provider_reference=transaction_id,
                amount_rial=amount_rial,
            ),
        )
    finally:
        cache.delete(lock_key)


def record_late_coupon_payment(
    payment_session, reservation=None, provider='', provider_reference=''
):
    """Create/reuse late-payment reconciliation and preserve verified evidence."""
    with transaction.atomic():
        locked_session = PaymentSession.objects.select_for_update().get(
            pk=payment_session.pk
        )
        locked_reservation = None
        if reservation is not None:
            locked_reservation = CouponReservation.objects.select_for_update().get(
                pk=reservation.pk
            )

        existing = PaymentReconciliationCase.objects.select_for_update().filter(
            session=locked_session,
            case_type=PaymentReconciliationCase.CaseType.LATE_PAYMENT_AFTER_TERMINAL_RESERVATION,
            status=PaymentReconciliationCase.Status.OPEN,
        ).first()

        if existing is None:
            case = PaymentReconciliationCase(
                session=locked_session,
                coupon_reservation=locked_reservation,
                case_type=PaymentReconciliationCase.CaseType.LATE_PAYMENT_AFTER_TERMINAL_RESERVATION,
                status=PaymentReconciliationCase.Status.OPEN,
                summary='Verified payment arrived after terminal coupon reservation expiry.',
                details={
                    'session_id': locked_session.pk,
                    'reservation_id': locked_reservation.pk if locked_reservation else None,
                    'provider_verified': True,
                    'provider': provider,
                    'provider_reference': provider_reference,
                },
            )
            case.full_clean()
            try:
                case.save()
            except IntegrityError:
                case = PaymentReconciliationCase.objects.select_for_update().get(
                    open_case_key=case.open_case_key
                )
        else:
            case = existing

        evidence_payload = {
            'session_id': locked_session.pk,
            'reservation_id': locked_reservation.pk if locked_reservation else None,
            'provider': provider,
            'provider_reference': provider_reference,
            'amount_rial': int(locked_session.final_price) * 10,
            'late_reservation': True,
        }
        canonical = json.dumps(
            evidence_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')
        ).encode('utf-8')
        payload_hash = hashlib.sha256(canonical).hexdigest()

        existing_evidence = FinancialEvidence.objects.filter(
            reconciliation_case=case,
            kind=FinancialEvidence.Kind.PROVIDER_VERIFY,
            payload_hash=payload_hash,
        ).first()
        if existing_evidence is None:
            FinancialEvidence.append(
                session=locked_session,
                reconciliation_case=case,
                kind=FinancialEvidence.Kind.PROVIDER_VERIFY,
                provider=provider,
                provider_reference=provider_reference,
                amount_rial=int(locked_session.final_price) * 10,
                currency='IRR',
                payload_hash=payload_hash,
                payload=evidence_payload,
                observed_at=timezone.now(),
                actor_label='automatic late-payment reconciliation',
            )
        return case


# ---------------------------------------------------------------------------
# Session reconciliation
# ---------------------------------------------------------------------------


def reconcile_session(
    session_id: int,
    *,
    allow_pending_verify: bool = True,
    expire_after_minutes: int | None = None,
    now=None,
    snapppay_service_cls=None,
    torobpay_service_cls=None,
) -> ReconcileResult:
    """Reconcile one PaymentSession against its provider.

    Provider calls run outside any transaction. Success is handed to the shared
    finalizer; definitive failure marks the session failed and releases only a
    still-reserved authority reservation; unknown outcomes keep the session
    pending and retain the reservation.
    """
    session = PaymentSession.objects.select_related('order').filter(pk=session_id).first()
    if session is None:
        raise PaymentSession.DoesNotExist(f'PaymentSession {session_id} does not exist.')

    if session.status == PaymentSession.Status.COMPLETED and session.order_id:
        return ReconcileResult(
            outcome='completed', order=session.order, detail_code='already_completed'
        )
    if session.status == PaymentSession.Status.FAILED:
        return ReconcileResult(outcome='failed', detail_code='already_failed')
    if session.status in {
        PaymentSession.Status.VOIDED,
        PaymentSession.Status.REVERSED,
    }:
        return ReconcileResult(outcome='failed', detail_code='terminal')
    if session.status != PaymentSession.Status.PENDING:
        return ReconcileResult(outcome='review', detail_code='non_pending')

    if now is None:
        now = timezone.now()
    ttl = (
        settings.PAYMENT_SESSION_EXPIRY_MINUTES
        if expire_after_minutes is None
        else expire_after_minutes
    )
    is_expired = ttl is not None and now - session.created_at >= timedelta(minutes=ttl)

    def _unknown(*args, **kwargs):
        kwargs['case_on_stale'] = is_expired
        return _record_unknown(*args, **kwargs)

    if (
        session.payment_method == Order.PaymentMethod.SNAPPPAY
        and session.snapppay_payment_token
    ):
        snapppay_service_cls = snapppay_service_cls or SnappPayService
        service = snapppay_service_cls()
        if service.mock_enabled and not allow_pending_verify:
            try:
                status_data = service.get_status(session.snapppay_payment_token)
            except SnappPayError as exc:
                _unknown(
                    session,
                    provider='snapppay',
                    provider_reference=session.snapppay_transaction_id or '',
                    reason=str(exc),
                )
                return ReconcileResult(outcome='pending', detail_code='provider_unknown')
            state = str(status_data.get('status') or '').upper()
            if state in GATEWAY_TERMINAL_STATES:
                _mark_session_failed(
                    session,
                    provider='snapppay',
                    provider_reference=session.snapppay_transaction_id or '',
                    reason=f'terminal_state:{state}',
                )
                return ReconcileResult(outcome='failed', detail_code='provider_terminal')
            if state == 'PENDING':
                _unknown(
                    session,
                    provider='snapppay',
                    provider_reference=session.snapppay_transaction_id or '',
                    reason='provider_pending',
                )
                return ReconcileResult(outcome='pending', detail_code='provider_pending')

        try:
            order = verify_and_create_snapppay_order(
                session, service_cls=snapppay_service_cls
            )
            return ReconcileResult(outcome='completed', order=order)
        except LateCouponReservationPayment as exc:
            return ReconcileResult(
                outcome='review', detail_code='late_reservation', message=str(exc)
            )
        except (FinalizationConflict, FinalizationEvidenceError) as exc:
            logger.warning(
                'SnappPay finalization blocked during reconciliation for %s: %s',
                session.session_key,
                exc,
            )
            return ReconcileResult(
                outcome='review',
                detail_code='finalization_blocked',
                message='Verified payment could not be finalized; manual review is required.',
            )
        except SnappPayTerminalError as exc:
            _mark_session_failed(
                session,
                provider='snapppay',
                provider_reference=session.snapppay_transaction_id or '',
                reason=str(exc),
            )
            return ReconcileResult(
                outcome='failed', detail_code='provider_terminal', message=str(exc)
            )
        except SnappPayTimeoutError as exc:
            _unknown(
                session, provider='snapppay', reason=str(exc)
            )
            return ReconcileResult(
                outcome='pending', detail_code='provider_timeout', message=str(exc)
            )
        except SnappPayError as exc:
            if exc.status_code == 429 or exc.error_code == 1053:
                _unknown(session, provider='snapppay', reason=str(exc))
                return ReconcileResult(
                    outcome='pending', detail_code='provider_throttled', message=str(exc)
                )
            if exc.error_code in (1007, 1036):
                _mark_session_failed(
                    session,
                    provider='snapppay',
                    provider_reference=session.snapppay_transaction_id or '',
                    reason=str(exc),
                )
                return ReconcileResult(
                    outcome='failed', detail_code='provider_terminal', message=str(exc)
                )
            _unknown(session, provider='snapppay', reason=str(exc))
            return ReconcileResult(
                outcome='pending', detail_code='provider_unknown', message=str(exc)
            )
        except (DatabaseError, ValueError) as exc:
            logger.exception(
                'Could not finalize SnappPay session %s during reconciliation: %s',
                session.session_key,
                exc,
            )
            return ReconcileResult(
                outcome='review',
                detail_code='finalization_error',
                message='Verified payment could not be finalized; manual review is required.',
            )

    if (
        session.payment_method == Order.PaymentMethod.TOROBPAY
        and session.torob_payment_token
    ):
        try:
            order = verify_and_create_torobpay_order(
                session, service_cls=torobpay_service_cls
            )
            return ReconcileResult(outcome='completed', order=order)
        except LateCouponReservationPayment as exc:
            return ReconcileResult(
                outcome='review', detail_code='late_reservation', message=str(exc)
            )
        except TorobPayTerminalError as exc:
            _mark_session_failed(
                session, provider='torobpay', reason=str(exc)
            )
            return ReconcileResult(
                outcome='failed', detail_code='provider_terminal', message=str(exc)
            )
        except TorobPayTimeoutError as exc:
            _unknown(session, provider='torobpay', reason=str(exc))
            return ReconcileResult(
                outcome='pending', detail_code='provider_timeout', message=str(exc)
            )
        except (FinalizationConflict, FinalizationEvidenceError) as exc:
            logger.warning(
                'TorobPay finalization blocked during reconciliation for %s: %s',
                session.session_key,
                exc,
            )
            return ReconcileResult(
                outcome='review',
                detail_code='finalization_blocked',
                message='Verified payment could not be finalized; manual review is required.',
            )
        except TorobPayError as exc:
            _unknown(session, provider='torobpay', reason=str(exc))
            return ReconcileResult(
                outcome='pending', detail_code='provider_unknown', message=str(exc)
            )
        except (DatabaseError, ValueError) as exc:
            logger.exception(
                'Could not finalize TorobPay session %s during reconciliation: %s',
                session.session_key,
                exc,
            )
            return ReconcileResult(
                outcome='review',
                detail_code='finalization_error',
                message='پرداخت تأیید شده اما ثبت سفارش نیازمند بررسی است.',
            )

    # SEP and sessions without a verifiable reference have no status API.
    # Age alone is never evidence of non-payment.
    _unknown(
        session,
        provider=session.payment_method or 'unknown',
        reason='missing_provider_reference',
    )
    detail = 'provider_status_unavailable' if is_expired else 'missing_provider_reference'
    return ReconcileResult(outcome='pending', detail_code=detail)


def reconcile_pending_sessions(
    *,
    batch_size: int | None = None,
    min_age_minutes: int | None = None,
    max_age_minutes: int | None = None,
    expire_after_minutes: int | None = None,
    dry_run: bool = False,
    now=None,
) -> dict:
    """Reconcile a bounded batch of PENDING sessions with per-session isolation."""
    if now is None:
        now = timezone.now()
    if batch_size is None:
        batch_size = 100
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
        raise ValueError('batch_size must be a positive integer.')
    if min_age_minutes is None:
        min_age_minutes = settings.PAYMENT_RECONCILIATION_MIN_AGE_MINUTES
    if max_age_minutes is None:
        max_age_minutes = settings.PAYMENT_RECONCILIATION_MAX_AGE_MINUTES
    min_age_minutes = max(0, int(min_age_minutes))
    max_age_minutes = max(min_age_minutes, int(max_age_minutes))

    session_ids = list(
        PaymentSession.objects.filter(
            status=PaymentSession.Status.PENDING,
            created_at__lte=now - timedelta(minutes=min_age_minutes),
            created_at__gte=now - timedelta(minutes=max_age_minutes),
        )
        .filter(
            Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
            | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
        )
        .order_by('created_at')
        .values_list('pk', flat=True)[:batch_size]
    )

    stats = {
        'checked': 0,
        'completed': 0,
        'failed': 0,
        'pending': 0,
        'review': 0,
        'errors': 0,
    }

    for session_id in session_ids:
        stats['checked'] += 1
        if dry_run:
            continue
        try:
            result = reconcile_session(
                session_id,
                allow_pending_verify=False,
                expire_after_minutes=expire_after_minutes,
                now=now,
            )
        except Exception:  # noqa: BLE001 - one session must not abort the batch
            stats['errors'] += 1
            logger.exception('Reconciliation failed for PaymentSession %s', session_id)
            continue
        if result.outcome in stats:
            stats[result.outcome] += 1

    return stats


# ---------------------------------------------------------------------------
# Stale unverified session policy
# ---------------------------------------------------------------------------


def _validate_policy(policy: str) -> str:
    value = (policy or '').strip().lower()
    if not value:
        raise ImproperlyConfigured('Stale session policy must not be empty.')
    if value not in _STALE_POLICIES:
        raise ImproperlyConfigured(
            "Stale session policy must be 'retain' or 'expire_local'."
        )
    return value


def _validate_authorized_evidence(
    evidence,
    *,
    session: PaymentSession,
    actor,
) -> FinancialEvidence:
    """Validate persisted evidence and actor authorization for expire_local.

    Free-form dictionaries and caller labels are not authorization. The evidence
    must be an append-only FinancialEvidence row with an exact session relationship
    and an authenticated, active, staff user who created it.
    """
    if evidence is None:
        raise ImproperlyConfigured('Expire-local reconciliation requires persisted evidence.')

    if not isinstance(evidence, FinancialEvidence):
        raise ImproperlyConfigured(
            'Expire-local reconciliation requires a FinancialEvidence instance.'
        )
    if evidence.pk is None:
        raise ImproperlyConfigured('Expire-local evidence must be persisted.')
    if evidence.session_id != session.pk:
        raise ImproperlyConfigured('Expire-local evidence belongs to a different session.')

    payload_session_id = (evidence.payload or {}).get('session_id')
    if payload_session_id != session.pk:
        raise ImproperlyConfigured(
            'Expire-local evidence payload session ID does not match the session.'
        )

    created_by = evidence.created_by
    if created_by is None:
        raise ImproperlyConfigured('Expire-local evidence has no authenticated actor.')
    from apps.accounts.models import CustomUser

    if not isinstance(created_by, CustomUser):
        raise ImproperlyConfigured('Expire-local evidence actor is not an actual CustomUser.')
    if actor is not None:
        if not isinstance(actor, CustomUser):
            raise ImproperlyConfigured('Expire-local evidence actor type is invalid.')
        if actor.pk != created_by.pk:
            raise ImproperlyConfigured('Expire-local evidence actor does not match the caller.')
    if not getattr(created_by, 'is_active', False):
        raise ImproperlyConfigured('Expire-local evidence actor is not active.')
    if not getattr(created_by, 'is_staff', False):
        raise ImproperlyConfigured('Expire-local evidence actor is not staff.')

    if not created_by.is_superuser:
        if not (
            created_by.has_perm('orders.change_paymentsession')
            or created_by.has_perm('orders.change_paymentreconciliationcase')
        ):
            raise ImproperlyConfigured(
                'Expire-local evidence actor lacks reconciliation authorization.'
            )

    if evidence.kind not in {
        FinancialEvidence.Kind.PROVIDER_STATEMENT,
        FinancialEvidence.Kind.ADMIN_NOTE,
    }:
        raise ImproperlyConfigured(
            'Expire-local evidence kind must be provider_statement or admin_note.'
        )

    return evidence


def _stale_case(session: PaymentSession, *, policy: str, reason: str, evidence=None):
    case, _ = _ensure_payment_case(
        session,
        case_type=PaymentReconciliationCase.CaseType.PROVIDER_STATUS_UNAVAILABLE,
        summary='Stale unverified session has no authoritative non-payment evidence.',
        details={
            'session_id': session.pk,
            'policy': policy,
            'reason': reason,
            'has_attestation': evidence is not None,
        },
    )
    return case


def expire_stale_unverified_session(
    session_id: int,
    *,
    policy: str,
    actor_label: str,
    evidence=None,
    actor=None,
    expire_after_minutes: int | None = None,
    now=None,
) -> str:
    """Apply the explicit stale-session policy to one session.

    Locks ``PaymentSession`` (rank 1) -> ``Order`` (rank 2, if linked) ->
    ``CouponCode`` (rank 5) -> authority ``CouponReservation`` (rank 6). The
    session is never changed through a queryset update.
    """
    policy = _validate_policy(policy)
    if now is None:
        now = timezone.now()
    ttl = (
        settings.PAYMENT_SESSION_EXPIRY_MINUTES
        if expire_after_minutes is None
        else expire_after_minutes
    )
    if ttl is None or ttl <= 0:
        return 'disabled'

    with transaction.atomic():
        session = PaymentSession.objects.select_for_update().get(pk=session_id)

        if session.status != PaymentSession.Status.PENDING:
            return 'not_pending'

        if session.order_id:
            Order.objects.select_for_update().get(pk=session.order_id)
            _stale_case(
                session, policy=policy, reason='linked_order', evidence=evidence
            )
            return 'linked_order'

        linked_order = (
            Order.objects.select_for_update()
            .filter(payment_session=session)
            .order_by('pk')
            .first()
        )
        if linked_order is not None:
            _stale_case(
                session, policy=policy, reason='linked_order', evidence=evidence
            )
            return 'linked_order'

        if (
            session.provider_verified_amount_rial
            or session.provider_verified_reference
        ):
            _stale_case(
                session, policy=policy, reason='verified_evidence', evidence=evidence
            )
            return 'verified_evidence'

        if session.cancel_intent_status != PaymentSession.CancelIntent.NONE:
            _stale_case(
                session, policy=policy, reason='cancel_in_progress', evidence=evidence
            )
            return 'cancel_in_progress'

        active_refunds = list(
            session.refunds.select_for_update().exclude(
                status__in=[
                    PaymentRefund.Status.REJECTED,
                    PaymentRefund.Status.CANCELLED,
                ]
            )
        )
        if active_refunds:
            _stale_case(
                session, policy=policy, reason='refund_present', evidence=evidence
            )
            return 'refund_present'

        confirmed_void = (
            PaymentVoid.objects.select_for_update()
            .filter(session=session, status=PaymentVoid.Status.CONFIRMED)
            .first()
        )
        if confirmed_void is not None:
            _stale_case(
                session, policy=policy, reason='void_confirmed', evidence=evidence
            )
            return 'void_confirmed'

        if session.created_at > now - timedelta(minutes=ttl):
            return 'not_stale'

        if policy == 'retain':
            _stale_case(
                session, policy=policy, reason='retain_policy', evidence=evidence
            )
            return 'retained'

        if evidence is None:
            _stale_case(
                session,
                policy=policy,
                reason='non_payment_evidence_required',
                evidence=None,
            )
            return 'evidence_required'

        try:
            evidence = _validate_authorized_evidence(
                evidence,
                session=session,
                actor=actor,
            )
        except ImproperlyConfigured:
            _stale_case(
                session,
                policy=policy,
                reason='non_authorized_evidence',
                evidence=None,
            )
            return 'evidence_required'

        # SEP has no status API: require provider_statement or an approved
        # persisted ADMIN_NOTE with a staff actor. ADMIN_NOTE alone is never
        # inferred to be provider evidence.
        if (
            session.payment_method == Order.PaymentMethod.SEP
            and evidence.kind not in {
                FinancialEvidence.Kind.PROVIDER_STATEMENT,
                FinancialEvidence.Kind.ADMIN_NOTE,
            }
        ):
            _stale_case(
                session,
                policy=policy,
                reason='sep_authoritative_evidence_required',
                evidence=evidence,
            )
            return 'evidence_required'

        reservation = _authority_reservation(session)
        if reservation is not None:
            coupon = CouponCode.objects.select_for_update().get(
                pk=reservation.coupon_id
            )
            reservation = (
                CouponReservation.objects.select_for_update()
                .select_related('coupon', 'session')
                .get(pk=reservation.pk, coupon=coupon)
            )
            blocking_case = CouponAccountingCase.objects.filter(
                subject_reservation=reservation,
                status=CouponAccountingCase.Status.OPEN,
                case_type__in=[
                    CouponAccountingCase.CaseType.RESERVATION_STATE_CONFLICT,
                    CouponAccountingCase.CaseType.SUCCESSOR_DISPUTE,
                ],
            ).exists()
            if (
                reservation.status != CouponReservation.Status.RESERVED
                or reservation.order_id is not None
                or reservation.counted_in_used_count
                or blocking_case
            ):
                _stale_case(
                    session,
                    policy=policy,
                    reason='reservation_not_releasable',
                    evidence=evidence,
                )
                return 'reservation_conflict'

        session.status = PaymentSession.Status.FAILED
        session.save(update_fields=['status', 'updated_at'])
        if reservation is not None:
            release_reservation(
                reservation.pk,
                reason=CouponReservation.ReleaseReason.SESSION_EXPIRED,
            )
        _revoke_session_grants(session)

        provider = evidence.provider
        reference = evidence.provider_reference
        _append_evidence(
            session,
            kind=evidence.kind,
            provider=provider,
            provider_reference=reference,
            amount_rial=None,
            payload={
                'session_id': session.pk,
                'policy': policy,
                'actor_label': actor_label,
                'evidence_id': evidence.pk,
                'evidence_kind': evidence.kind,
            },
            actor_label=actor_label or 'stale_session_policy',
        )
        return 'expired_local'


# ---------------------------------------------------------------------------
# DirectPayment verification and reconciliation
# ---------------------------------------------------------------------------


def _mark_direct_payment_failed(payment):
    with transaction.atomic():
        locked = DirectPayment.objects.select_for_update().get(pk=payment.pk)
        if locked.status == DirectPayment.Status.PENDING:
            locked.status = DirectPayment.Status.FAILED
            locked.save(update_fields=['status', 'updated_at'])
        return locked


def verify_and_settle_snapppay_direct_payment_detailed(
    payment, *, service_cls=None
):
    """Return ('completed'|'terminal'|'timeout'|'error', message, error_code)."""
    service_cls = service_cls or SnappPayService
    if (
        payment.payment_method != Order.PaymentMethod.SNAPPPAY
        or not payment.snapppay_payment_token
    ):
        return 'terminal', 'توکن پرداخت اسنپ‌پی یافت نشد.', None

    if payment.status == DirectPayment.Status.COMPLETED:
        return 'completed', 'پرداخت قبلاً ثبت و تأیید شده است.', None

    lock_key = f'snapppay_direct_lock:{payment.tracking_number}'
    lock_acquired = cache.add(lock_key, '1', timeout=45)
    if not lock_acquired:
        for _ in range(6):
            time.sleep(0.5)
            refreshed = DirectPayment.objects.filter(pk=payment.pk).first()
            if refreshed and refreshed.status == DirectPayment.Status.COMPLETED:
                return 'completed', 'پرداخت با موفقیت تأیید شد.', None
        return 'timeout', 'تراکنش در حال بررسی است؛ لطفاً چند لحظه بعد دوباره تلاش کنید.', None

    try:
        service = service_cls()
        tx_id = service.verify_and_settle_transaction(
            payment_token=payment.snapppay_payment_token,
            expected_transaction_id=payment.snapppay_transaction_id,
            expected_amount_toman=payment.amount,
        )

        if (
            DirectPayment.objects.filter(snapppay_transaction_id=tx_id)
            .exclude(pk=payment.pk)
            .exists()
            or Order.objects.filter(snapppay_transaction_id=tx_id).exists()
        ):
            return (
                'terminal',
                'این شناسه تراکنش اسنپ‌پی قبلاً در سیستم ثبت شده است.',
                None,
            )

        with transaction.atomic():
            locked = DirectPayment.objects.select_for_update().get(pk=payment.pk)
            if locked.status == DirectPayment.Status.COMPLETED:
                return 'completed', 'پرداخت قبلاً ثبت و تأیید شده است.', None

            locked.status = DirectPayment.Status.COMPLETED
            locked.snapppay_transaction_id = tx_id
            locked.ref_id = tx_id
            locked.paid_at = timezone.now()
            locked.save(
                update_fields=[
                    'status',
                    'snapppay_transaction_id',
                    'ref_id',
                    'paid_at',
                    'updated_at',
                ]
            )
            transaction.on_commit(lambda p_id=locked.id: notify_admin_direct_payment(p_id))
        return 'completed', 'پرداخت اسنپ‌پی با موفقیت تأیید و تسویه شد.', None
    except SnappPayTerminalError as exc:
        return 'terminal', str(exc), exc.error_code
    except SnappPayTimeoutError as exc:
        return 'timeout', str(exc), exc.error_code
    except SnappPayError as exc:
        return 'error', str(exc), exc.error_code
    finally:
        cache.delete(lock_key)


def verify_and_settle_snapppay_direct_payment(payment, *, service_cls=None):
    outcome, message, _ = verify_and_settle_snapppay_direct_payment_detailed(
        payment, service_cls=service_cls
    )
    return outcome == 'completed', message


def verify_and_settle_torobpay_direct_payment_detailed(payment, *, service_cls=None):
    """Return ('completed'|'terminal'|'timeout'|'error', message)."""
    service_cls = service_cls or TorobPayService
    if (
        payment.payment_method != Order.PaymentMethod.TOROBPAY
        or not payment.torob_payment_token
    ):
        return 'terminal', 'توکن پرداخت ترب‌پی یافت نشد.'

    service = service_cls()
    try:
        status = service.get_status(payment.torob_payment_token)
        try:
            amount_matches = int(status.get('amount')) == int(payment.amount) * 10
        except (TypeError, ValueError):
            amount_matches = False

        if not amount_matches:
            return 'terminal', 'مبلغ سفارش در ترب‌پی با مبلغ پرداخت مطابقت نداشت.'

        def _is_settled_state(value):
            return str(value or '').upper() in ('SETTLE', 'SETTLED', 'SUCCESS', 'DONE')

        def _is_verified_state(value):
            return str(value or '').upper() in ('VERIFY', 'VERIFIED')

        def _is_pending_state(value):
            return str(value or '').upper() in ('PENDING', 'PENDING_VERIFY', 'PENDING_SETTLE')

        def _extract_tx(payload, fallback=''):
            return str((payload or {}).get('transactionId') or fallback or '')

        def _confirm_settled(expected_tx=None):
            settled_status = service.get_status(payment.torob_payment_token)
            settled_state = str(settled_status.get('status') or '').upper()
            if not _is_settled_state(settled_state):
                raise TorobPayError(f'وضعیت پرداخت در ترب‌پی قابل تأیید خودکار نیست ({settled_state or "نامشخص"}).')
            try:
                settled_amount_matches = int(settled_status.get('amount')) == int(payment.amount) * 10
            except (TypeError, ValueError):
                settled_amount_matches = False
            if not settled_amount_matches:
                raise TorobPayTerminalError('مبلغ سفارش در ترب‌پی با مبلغ پرداخت مطابقت نداشت.')
            tx_id = _extract_tx(settled_status, fallback=expected_tx)
            if not tx_id:
                raise TorobPayError('پاسخ تسویه ترب‌پی شناسه تراکنش نداشت.')
            if expected_tx and tx_id != expected_tx:
                raise TorobPayTerminalError('شناسه تراکنش تسویه‌شده ترب‌پی مطابقت نداشت.')
            return tx_id

        def _settle_and_confirm(expected_tx=None):
            settlement = service.settle(payment.torob_payment_token)
            settled_tx = _extract_tx(settlement, fallback=expected_tx)
            return _confirm_settled(expected_tx=settled_tx or expected_tx)

        state = str(status.get('status') or '').upper()
        current_tx = _extract_tx(status)
        if _is_settled_state(state):
            tx_id = current_tx
            if not tx_id:
                return 'error', 'پاسخ ترب‌پی شناسه تراکنش نداشت.'
        elif _is_pending_state(state):
            v = service.verify(payment.torob_payment_token)
            verified_tx = _extract_tx(v, fallback=current_tx)
            tx_id = _settle_and_confirm(expected_tx=verified_tx or None)
        elif _is_verified_state(state):
            tx_id = _settle_and_confirm(expected_tx=current_tx or None)
        elif state in GATEWAY_TERMINAL_STATES:
            return 'terminal', f'وضعیت پرداخت در ترب‌پی: {state}'
        else:
            # Unknown-but-possibly-confirmable state: try settle before giving up.
            try:
                tx_id = _settle_and_confirm(expected_tx=current_tx or None)
            except TorobPayError:
                return 'error', f'وضعیت پرداخت در ترب‌پی: {state or "نامشخص"}'

        if not tx_id:
            return 'error', 'شناسه تراکنش ترب‌پی نامعتبر است.'

        if (
            DirectPayment.objects.filter(torob_transaction_id=tx_id)
            .exclude(pk=payment.pk)
            .exists()
            or Order.objects.filter(torob_transaction_id=tx_id).exists()
        ):
            return 'terminal', 'این شناسه تراکنش ترب‌پی قبلاً در سیستم ثبت شده است.'

        with transaction.atomic():
            payment = DirectPayment.objects.select_for_update().get(pk=payment.pk)
            if payment.status == DirectPayment.Status.COMPLETED:
                return 'completed', 'پرداخت قبلاً ثبت و تأیید شده است.'

            payment.status = DirectPayment.Status.COMPLETED
            payment.torob_transaction_id = tx_id
            payment.ref_id = tx_id
            payment.paid_at = timezone.now()
            payment.save(
                update_fields=[
                    'status',
                    'torob_transaction_id',
                    'ref_id',
                    'paid_at',
                    'updated_at',
                ]
            )
            transaction.on_commit(lambda p_id=payment.id: notify_admin_direct_payment(p_id))
        return 'completed', 'پرداخت با موفقیت تأیید و تسویه شد.'
    except TorobPayTimeoutError as exc:
        return 'timeout', str(exc)
    except TorobPayError as exc:
        try:
            settled_status = service.get_status(payment.torob_payment_token)
            settled_state = str(settled_status.get('status') or '').upper()
            if _is_settled_state(settled_state):
                try:
                    settled_amount_matches = int(settled_status.get('amount')) == int(payment.amount) * 10
                except (TypeError, ValueError):
                    settled_amount_matches = False
                tx_id = str(settled_status.get('transactionId') or '')
                if settled_amount_matches and tx_id and not (
                    DirectPayment.objects.filter(torob_transaction_id=tx_id)
                    .exclude(pk=payment.pk)
                    .exists()
                    or Order.objects.filter(torob_transaction_id=tx_id).exists()
                ):
                    with transaction.atomic():
                        payment = DirectPayment.objects.select_for_update().get(
                            pk=payment.pk
                        )
                        if payment.status == DirectPayment.Status.COMPLETED:
                            return 'completed', 'پرداخت قبلاً تأیید شده است.'
                        payment.status = DirectPayment.Status.COMPLETED
                        payment.torob_transaction_id = tx_id
                        payment.ref_id = tx_id
                        payment.paid_at = timezone.now()
                        payment.save(
                            update_fields=[
                                'status',
                                'torob_transaction_id',
                                'ref_id',
                                'paid_at',
                                'updated_at',
                            ]
                        )
                        transaction.on_commit(
                            lambda p_id=payment.id: notify_admin_direct_payment(p_id)
                        )
                    return 'completed', 'پرداخت با موفقیت تسویه و تأیید شد.'
            if settled_state in GATEWAY_TERMINAL_STATES:
                return 'terminal', f'وضعیت پرداخت در ترب‌پی: {settled_state}'
            if _is_verified_state(settled_state):
                # Try one more settle/confirm pass when provider reports verified.
                try:
                    tx_id = _settle_and_confirm(expected_tx=str(settled_status.get('transactionId') or '') or None)
                    if tx_id and not (
                        DirectPayment.objects.filter(torob_transaction_id=tx_id)
                        .exclude(pk=payment.pk).exists()
                        or Order.objects.filter(torob_transaction_id=tx_id).exists()
                    ):
                        with transaction.atomic():
                            payment = DirectPayment.objects.select_for_update().get(pk=payment.pk)
                            if payment.status == DirectPayment.Status.COMPLETED:
                                return 'completed', 'پرداخت قبلاً تأیید شده است.'
                            payment.status = DirectPayment.Status.COMPLETED
                            payment.torob_transaction_id = tx_id
                            payment.ref_id = tx_id
                            payment.paid_at = timezone.now()
                            payment.save(update_fields=['status','torob_transaction_id','ref_id','paid_at','updated_at'])
                            transaction.on_commit(lambda p_id=payment.id: notify_admin_direct_payment(p_id))
                        return 'completed', 'پرداخت با موفقیت تسویه و تأیید شد.'
                except Exception:
                    pass
        except TorobPayTimeoutError:
            return 'timeout', str(exc)
        except Exception:  # noqa: BLE001 - preserve the original error
            pass
        return 'error', str(exc)


def verify_and_settle_direct_payment(payment, *, service_cls=None):
    outcome, message = verify_and_settle_torobpay_direct_payment_detailed(
        payment, service_cls=service_cls
    )
    return outcome == 'completed', message


def reconcile_pending_direct_payment(
    payment,
    *,
    allow_pending_verify=True,
    expire_after_minutes=None,
    snapppay_service_cls=None,
    torobpay_service_cls=None,
):
    """Query gateway status for a pending DirectPayment and verify/settle or fail it.

    Direct payments do not own coupons, stock, or orders; this path therefore
    only mutates the DirectPayment row.
    """
    if expire_after_minutes is None:
        expire_after_minutes = settings.PAYMENT_SESSION_EXPIRY_MINUTES
    if isinstance(expire_after_minutes, bool) or expire_after_minutes < 0:
        raise ValueError('expire_after_minutes must be 0 or a positive integer.')
    if payment.status == DirectPayment.Status.COMPLETED:
        return 'completed', payment, 'پرداخت قبلاً ثبت و تأیید شده است.'
    if payment.status in (DirectPayment.Status.FAILED, DirectPayment.Status.CANCELLED):
        return 'failed', None, 'این تراکنش ناموفق یا لغو شده است.'

    is_expired = (
        expire_after_minutes > 0
        and timezone.now() - payment.created_at >= timedelta(minutes=expire_after_minutes)
    )

    if (
        payment.payment_method == Order.PaymentMethod.SNAPPPAY
        and payment.snapppay_payment_token
    ):
        snapppay_service_cls = snapppay_service_cls or SnappPayService
        service = snapppay_service_cls()
        if service.mock_enabled and not allow_pending_verify:
            try:
                status_data = service.get_status(payment.snapppay_payment_token)
            except SnappPayError as exc:
                if is_expired:
                    _mark_direct_payment_failed(payment)
                    return 'failed', None, str(exc)
                return 'pending', None, str(exc)
            state = str(status_data.get('status') or '').upper()
            if state in GATEWAY_TERMINAL_STATES:
                _mark_direct_payment_failed(payment)
                return 'failed', None, 'تراکنش در اسنپ‌پی لغو یا برگشت خورده است.'
            if state == 'PENDING':
                if is_expired:
                    _mark_direct_payment_failed(payment)
                    return 'failed', None, 'مهلت پرداخت اسنپ‌پی به پایان رسیده است.'
                return 'pending', None, 'پرداخت هنوز در شبیه‌ساز اسنپ‌پی تأیید نشده است.'

        outcome, message, error_code = (
            verify_and_settle_snapppay_direct_payment_detailed(
                payment, service_cls=snapppay_service_cls
            )
        )
        if outcome == 'completed':
            payment.refresh_from_db()
            return 'completed', payment, message
        if outcome == 'terminal' or (
            outcome == 'error'
            and error_code != 1053
            and (is_expired or error_code in (1007, 1036))
        ):
            _mark_direct_payment_failed(payment)
            return 'failed', None, message
        return 'pending', None, message

    if (
        payment.payment_method == Order.PaymentMethod.TOROBPAY
        and payment.torob_payment_token
    ):
        outcome, message = verify_and_settle_torobpay_direct_payment_detailed(
            payment, service_cls=torobpay_service_cls
        )
        if outcome == 'completed':
            payment.refresh_from_db()
            return 'completed', payment, message
        if outcome == 'terminal' or (outcome == 'error' and is_expired):
            _mark_direct_payment_failed(payment)
            return 'failed', None, message
        return 'pending', None, message

    if is_expired:
        _mark_direct_payment_failed(payment)
        return 'failed', None, 'مهلت تکمیل این پرداخت به پایان رسیده است.'
    return 'pending', None, 'اطلاعات توکن درگاه برای استعلام خودکار موجود نیست.'


def reconcile_pending_direct_payments(
    *,
    batch_size: int | None = None,
    min_age_minutes: int | None = None,
    max_age_minutes: int | None = None,
    expire_after_minutes: int | None = None,
    dry_run: bool = False,
    now=None,
) -> dict:
    """Reconcile a bounded batch of PENDING DirectPayments."""
    if now is None:
        now = timezone.now()
    if batch_size is None:
        batch_size = 100
    if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size <= 0:
        raise ValueError('batch_size must be a positive integer.')
    if min_age_minutes is None:
        min_age_minutes = settings.PAYMENT_RECONCILIATION_MIN_AGE_MINUTES
    if max_age_minutes is None:
        max_age_minutes = settings.PAYMENT_RECONCILIATION_MAX_AGE_MINUTES
    min_age_minutes = max(0, int(min_age_minutes))
    max_age_minutes = max(min_age_minutes, int(max_age_minutes))

    payment_ids = list(
        DirectPayment.objects.filter(
            status=DirectPayment.Status.PENDING,
            created_at__lte=now - timedelta(minutes=min_age_minutes),
            created_at__gte=now - timedelta(minutes=max_age_minutes),
        )
        .filter(
            Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
            | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
        )
        .order_by('created_at')
        .values_list('pk', flat=True)[:batch_size]
    )

    stats = {
        'checked': 0,
        'completed': 0,
        'failed': 0,
        'pending': 0,
        'errors': 0,
    }

    for payment_id in payment_ids:
        stats['checked'] += 1
        if dry_run:
            continue
        payment = DirectPayment.objects.filter(pk=payment_id).first()
        if payment is None:
            stats['errors'] += 1
            continue
        try:
            outcome, _, _ = reconcile_pending_direct_payment(
                payment,
                allow_pending_verify=False,
                expire_after_minutes=expire_after_minutes,
            )
        except Exception:  # noqa: BLE001 - one payment must not abort the batch
            stats['errors'] += 1
            logger.exception('Reconciliation failed for DirectPayment %s', payment_id)
            continue
        if outcome in stats:
            stats[outcome] += 1

    return stats
