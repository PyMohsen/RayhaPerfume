from datetime import timedelta
import hashlib
import json
import logging
import time
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.db import transaction
from django.db import DatabaseError, IntegrityError
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from apps.accounts.models import UserAddress
from apps.accounts.forms import UserAddressForm, IRAN_PROVINCES_CITIES
from apps.cart.cart import Cart
from apps.products.models import PerfumeVariant
from .models import (
    Order,
    OrderItem,
    CouponCode,
    PaymentSession,
    DirectPayment,
    PaymentResultGrant,
    CouponReservation,
    PaymentReconciliationCase,
    FinancialEvidence,
)
from .forms import OrderReturnForm, DirectPaymentForm
from .sep import SepPaymentService
from .snapppay import SnappPayError, SnappPayService, SnappPayTerminalError, SnappPayTimeoutError
from .torobpay import TorobPayError, TorobPayService, TorobPayTerminalError, TorobPayTimeoutError
from .postex import PostexTrackingService
from .eitaayar import (
    notify_admin_new_order,
    notify_admin_return_requested,
    notify_admin_return_cancelled,
    notify_admin_order_cancelled,
    notify_admin_direct_payment,
    notify_admin_low_stock,
)

logger = logging.getLogger(__name__)


def _remember_result_grant(request, grant):
    """Keep every live result grant in the visitor session, one per checkout tab."""
    tokens = request.session.get('payment_result_grants')
    if not isinstance(tokens, list):
        tokens = []
    token = str(grant.token)
    if token not in tokens:
        tokens.append(token)
    request.session['payment_result_grants'] = tokens[-20:]


def _result_login_redirect(request):
    login_url = reverse('accounts:login')
    return redirect(f'{login_url}?{urlencode({"next": request.get_full_path()})}')


def _order_result_status(order):
    if order.status in (Order.Status.PROCESSING, Order.Status.SHIPPED, Order.Status.DELIVERED):
        return 'success'
    return 'failed'


def _limited_order_result(order):
    """Only the fields an anonymous grant may reveal about an order payment."""
    return {
        'status': _order_result_status(order),
        'reference': order.order_number,
        'amount': order.final_price,
        'method': order.get_payment_method_display(),
        'paid_at': order.paid_at,
    }


def _limited_session_result(payment_session):
    """Only the fields an anonymous grant may reveal about a pending session."""
    if payment_session.status == PaymentSession.Status.COMPLETED:
        status = 'success'
    elif payment_session.status == PaymentSession.Status.PENDING:
        status = 'pending'
    else:
        status = 'failed'
    payment_order = payment_session.order
    return {
        'status': status,
        'reference': payment_session.session_key,
        'amount': payment_session.final_price,
        'method': payment_session.get_payment_method_display(),
        'paid_at': payment_order.paid_at if payment_order else None,
    }


def _limited_direct_payment_result(payment):
    """Only the fields an anonymous grant may reveal about a direct payment."""
    if payment.status == DirectPayment.Status.COMPLETED:
        status = 'success'
    elif payment.status == DirectPayment.Status.PENDING:
        status = 'pending'
    else:
        status = 'failed'
    return {
        'status': status,
        'reference': payment.tracking_number,
        'amount': payment.amount,
        'method': payment.get_payment_method_display(),
        'paid_at': payment.paid_at,
    }


def _user_can_view_payment(user, owner_id):
    return bool(
        user.is_authenticated
        and (user.is_staff or user.id == owner_id)
    )



GATEWAY_TERMINAL_STATES = {'REVERT', 'CANCEL', 'CANCELED', 'FAILED', 'EXPIRED'}


def restore_order_inventory_and_coupon(locked_order):
    """Restore variant stock and coupon usage count for a cancelled/refunded order."""
    for item in locked_order.items.select_related('variant').all():
        if item.variant_id:
            variant = item.variant.__class__.objects.select_for_update().get(
                pk=item.variant_id,
            )
            variant.stock += item.quantity
            variant.save(update_fields=['stock'])

    if locked_order.coupon_id:
        type(locked_order.coupon).objects.filter(
            pk=locked_order.coupon_id,
            used_count__gt=0,
        ).update(used_count=F('used_count') - 1)


def _allocate_snapppay_tx_id(*, is_direct=False):
    """Allocate a unique SnappPay transactionId (10 alphanumeric chars)."""
    for _ in range(10):
        tx_id = (
            DirectPayment.generate_snapppay_transaction_id()
            if is_direct
            else Order.generate_snapppay_transaction_id()
        )
        exists = (
            PaymentSession.objects.filter(snapppay_transaction_id=tx_id).exists()
            or Order.objects.filter(snapppay_transaction_id=tx_id).exists()
            or DirectPayment.objects.filter(snapppay_transaction_id=tx_id).exists()
        )
        if not exists:
            return tx_id
    raise RuntimeError('Could not allocate unique SnappPay transactionId.')


def _finalize_session_to_order(payment_session, *, order_fields, stock_error_cls=ValueError):
    """Atomically deduct stock and materialize an Order from a verified PaymentSession."""
    with transaction.atomic():
        payment_session = PaymentSession.objects.select_for_update().get(pk=payment_session.pk)
        if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
            return payment_session.order

        if payment_session.coupon_id:
            now = timezone.now()
            precheck_reservation = (
                CouponReservation.objects.select_for_update()
                .select_related('coupon')
                .filter(
                    coupon_id=payment_session.coupon_id,
                    session=payment_session,
                    status=CouponReservation.Status.RESERVED,
                    is_accounting_authority=True,
                    accounting_session_key=f'session:{payment_session.pk}',
                    expires_at__gt=now,
                )
                .order_by('pk')
                .first()
            )
            precheck_coupon = CouponCode.objects.select_for_update().get(pk=payment_session.coupon_id)
            if precheck_reservation is None:
                terminal_reservation = (
                    CouponReservation.objects.select_for_update()
                    .filter(
                        coupon_id=payment_session.coupon_id,
                        session=payment_session,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{payment_session.pk}',
                    )
                    .order_by('pk')
                    .first()
                )
                _record_late_coupon_payment(payment_session, terminal_reservation)
                raise LateCouponReservationPayment(
                    'Verified payment cannot finalize because coupon reservation is missing or expired.'
                )
            if precheck_coupon.is_accounting_frozen:
                raise CouponAccountingConflict('Frozen coupon cannot be consumed.')
            if not (precheck_coupon.valid_from <= now <= precheck_coupon.valid_to):
                raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

        for item_data in payment_session.items_data:
            variant_id = item_data.get('variant_id')
            qty = item_data.get('quantity', 1)
            if variant_id:
                variant = PerfumeVariant.objects.select_for_update().get(pk=variant_id)
                if variant.stock < qty:
                    raise stock_error_cls('موجودی سفارش تأییدشده کافی نیست؛ سفارش نیازمند بررسی است.')
                variant.stock -= qty
                variant.save(update_fields=['stock'])
                if variant.stock <= 2:
                    transaction.on_commit(lambda v_id=variant.id: notify_admin_low_stock(v_id))

        order = Order.objects.create(
            user=payment_session.user,
            order_number=payment_session.session_key,
            full_name=payment_session.full_name,
            phone_number=payment_session.phone_number,
            province=payment_session.province,
            city=payment_session.city,
            address=payment_session.address,
            postal_code=payment_session.postal_code,
            total_price=payment_session.total_price,
            discount_amount=payment_session.discount_amount,
            coupon_discount=payment_session.coupon_discount,
            shipping_cost=payment_session.shipping_cost,
            final_price=payment_session.final_price,
            status=Order.Status.PROCESSING,
            paid_at=timezone.now(),
            coupon=payment_session.coupon,
            note=payment_session.note,
            **order_fields,
        )

        for item_data in payment_session.items_data:
            variant_id = item_data.get('variant_id')
            variant = PerfumeVariant.objects.filter(pk=variant_id).first() if variant_id else None
            OrderItem.objects.create(
                order=order,
                variant=variant,
                perfume_name=item_data.get('perfume_name', ''),
                size=item_data.get('size', 0),
                quantity=item_data.get('quantity', 1),
                price=item_data.get('price', 0),
                discount_percent=item_data.get('discount_percent', 0),
            )

        if order.coupon:
            from apps.orders.coupon_accounting import (
                CouponAccountingConflict,
                CouponAccountingMismatch,
                consume_reservation,
            )

            now = timezone.now()
            reservation = (
                CouponReservation.objects.select_for_update()
                .filter(
                    coupon=order.coupon,
                    session=payment_session,
                    status=CouponReservation.Status.RESERVED,
                    is_accounting_authority=True,
                    accounting_session_key=f'session:{payment_session.pk}',
                    expires_at__gt=now,
                )
                .order_by('pk')
                .first()
            )
            if reservation is None:
                terminal_reservation = (
                    CouponReservation.objects.select_for_update()
                    .filter(
                        coupon=order.coupon,
                        session=payment_session,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{payment_session.pk}',
                    )
                    .order_by('pk')
                    .first()
                )
                provider_reference = (
                    payment_session.snapppay_transaction_id
                    if payment_session.payment_method == Order.PaymentMethod.SNAPPPAY
                    else payment_session.torob_payment_token
                    if payment_session.payment_method == Order.PaymentMethod.TOROBPAY
                    else payment_session.session_key
                )
                _record_late_coupon_payment(
                    payment_session,
                    terminal_reservation,
                    provider=payment_session.payment_method,
                    provider_reference=provider_reference,
                )
                raise LateCouponReservationPayment(
                    'Verified payment cannot finalize because coupon reservation is missing or expired.'
                )

            coupon = type(order.coupon).objects.select_for_update().get(pk=order.coupon_id)
            if coupon.is_accounting_frozen:
                raise CouponAccountingConflict('Frozen coupon cannot be consumed.')
            if not (coupon.valid_from <= now <= coupon.valid_to):
                raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

            try:
                consume_reservation(reservation.pk, order_id=order.pk)
            except (CouponAccountingConflict, CouponAccountingMismatch) as exc:
                raise CouponAccountingConflict(str(exc)) from exc

        payment_session.status = PaymentSession.Status.COMPLETED
        payment_session.order = order
        payment_session.save(update_fields=['status', 'order', 'updated_at'])

        transaction.on_commit(lambda o_id=order.id: notify_admin_new_order(o_id))

    return order


def _verify_and_create_snapppay_order(payment_session):
    """Confirm SnappPay payment once, verify & settle, and materialize Order."""
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return payment_session.order

    lock_key = f'snapppay_verify_lock:{payment_session.session_key}'
    lock_acquired = cache.add(lock_key, '1', timeout=45)
    if not lock_acquired:
        # Another concurrent callback is already verifying; wait briefly for completion.
        for _ in range(6):
            time.sleep(0.5)
            refreshed = PaymentSession.objects.select_related('order').filter(pk=payment_session.pk).first()
            if refreshed and refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
                return refreshed.order
        raise SnappPayTimeoutError('تراکنش اسنپ‌پی در حال تأیید است؛ لطفاً چند لحظه بعد دوباره بررسی کنید.')

    try:
        refreshed = PaymentSession.objects.select_related('order').get(pk=payment_session.pk)
        if refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
            return refreshed.order

        service = SnappPayService()

        # Pre-check stock before Verify/Settle; if out of stock, try reverting before settlement.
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
                    raise err_cls('موجودی کالای انتخابی به اتمام رسیده است؛ وجه به حساب شما بازگردانده می‌شود.')

        tx_id = service.verify_and_settle_transaction(
            payment_token=refreshed.snapppay_payment_token,
            expected_transaction_id=refreshed.snapppay_transaction_id,
            expected_amount_toman=refreshed.final_price,
        )

        if (
            Order.objects.filter(snapppay_transaction_id=tx_id).exists()
            or DirectPayment.objects.filter(snapppay_transaction_id=tx_id).exists()
        ):
            raise SnappPayTerminalError('این شناسه تراکنش اسنپ‌پی قبلاً در سیستم ثبت شده است.')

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
        )
    finally:
        cache.delete(lock_key)


def _verify_and_create_torobpay_order(payment_session):
    """Confirm the provider's current state, settle if needed, and create order once."""
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return payment_session.order

    lock_key = f'torobpay_verify_lock:{payment_session.session_key}'
    lock_acquired = cache.add(lock_key, '1', timeout=45)
    if not lock_acquired:
        for _ in range(6):
            time.sleep(0.5)
            refreshed = PaymentSession.objects.select_related('order').filter(pk=payment_session.pk).first()
            if refreshed and refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
                return refreshed.order
        raise TorobPayTimeoutError('تراکنش ترب‌پی در حال تأیید است؛ لطفاً چند لحظه بعد دوباره بررسی کنید.')

    try:
        refreshed = PaymentSession.objects.select_related('order').get(pk=payment_session.pk)
        if refreshed.status == PaymentSession.Status.COMPLETED and refreshed.order:
            return refreshed.order

        service = TorobPayService()

        def settled_transaction(status):
            try:
                amount_matches = int(status.get('amount')) == int(refreshed.final_price) * 10
            except (TypeError, ValueError):
                amount_matches = False
            transaction_id = str(status.get('transactionId') or '')
            if str(status.get('status') or '').upper() != 'SETTLE' or not amount_matches or not transaction_id:
                raise TorobPayError('وضعیت نهایی یا مبلغ سفارش در ترب‌پی تأیید نشد.')
            return transaction_id

        try:
            status = service.get_status(refreshed.torob_payment_token)
            try:
                status_amount_matches = int(status.get('amount')) == int(refreshed.final_price) * 10
            except (TypeError, ValueError):
                status_amount_matches = False
            if not status_amount_matches:
                raise TorobPayTerminalError('مبلغ سفارش با وضعیت ترب‌پی مطابقت ندارد.')

            state = str(status.get('status') or '').upper()
            if state == 'SETTLE':
                transaction_id = settled_transaction(status)
            elif state == 'PENDING':
                verification = service.verify(refreshed.torob_payment_token)
                verified_transaction_id = str(verification.get('transactionId') or '')
                if not verified_transaction_id:
                    raise TorobPayError('پاسخ تأیید ترب‌پی شناسه تراکنش ندارد.')
                settlement = service.settle(refreshed.torob_payment_token)
                transaction_id = str(settlement.get('transactionId') or '')
                if transaction_id != verified_transaction_id:
                    raise TorobPayTerminalError('شناسه تراکنش در تأیید و تسویه ترب‌پی یکسان نیست.')
            elif state == 'VERIFY':
                settlement = service.settle(refreshed.torob_payment_token)
                transaction_id = str(settlement.get('transactionId') or '')
                if not transaction_id:
                    raise TorobPayError('پاسخ تسویه ترب‌پی شناسه تراکنش ندارد.')
            elif state in GATEWAY_TERMINAL_STATES:
                raise TorobPayTerminalError('تراکنش ترب‌پی لغو یا برگشت خورده است.')
            else:
                raise TorobPayError('سفارش در وضعیت قابل تأیید ترب‌پی نیست.')
        except TorobPayTerminalError:
            raise
        except TorobPayError as payment_error:
            # Recover from a timeout or a previously processed callback if settlement
            # completed at TorobPay but the merchant did not receive its response.
            settled_status = service.get_status(refreshed.torob_payment_token)
            try:
                transaction_id = settled_transaction(settled_status)
            except TorobPayError:
                settled_state = str(settled_status.get('status') or '').upper()
                if settled_state in GATEWAY_TERMINAL_STATES:
                    raise TorobPayTerminalError('تراکنش ترب‌پی لغو یا برگشت خورده است.') from payment_error
                raise payment_error

        return _finalize_session_to_order(
            refreshed,
            order_fields={
                'payment_method': Order.PaymentMethod.TOROBPAY,
                'torob_payment_token': refreshed.torob_payment_token,
                'torob_transaction_id': transaction_id,
                'ref_id': transaction_id,
            },
            stock_error_cls=TorobPayError,
        )
    finally:
        cache.delete(lock_key)


def _mark_payment_session_failed(payment_session):
    with transaction.atomic():
        locked = PaymentSession.objects.select_for_update().get(pk=payment_session.pk)
        if locked.status == PaymentSession.Status.PENDING:
            locked.status = PaymentSession.Status.FAILED
            locked.save(update_fields=['status', 'updated_at'])
        return locked


class LateCouponReservationPayment(Exception):
    """A verified provider payment arrived without a live reservation authority."""


def _record_late_coupon_payment(payment_session, reservation=None, provider='', provider_reference=''):
    """Create/reuse late-payment reconciliation and preserve verified evidence."""
    from django.db import IntegrityError

    with transaction.atomic():
        locked_session = PaymentSession.objects.select_for_update().get(pk=payment_session.pk)
        locked_reservation = None
        if reservation is not None:
            locked_reservation = CouponReservation.objects.select_for_update().get(pk=reservation.pk)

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
            evidence_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(',', ':'),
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


def _mark_direct_payment_failed(payment):
    with transaction.atomic():
        locked = DirectPayment.objects.select_for_update().get(pk=payment.pk)
        if locked.status == DirectPayment.Status.PENDING:
            locked.status = DirectPayment.Status.FAILED
            locked.save(update_fields=['status', 'updated_at'])
        return locked


def reconcile_pending_payment_session(
    payment_session,
    *,
    allow_pending_verify=True,
    expire_after_minutes=None,
):
    """Query gateway status for a pending PaymentSession and verify/settle or fail it."""
    if expire_after_minutes is None:
        expire_after_minutes = settings.PAYMENT_SESSION_EXPIRY_MINUTES
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return 'completed', payment_session.order, 'سفارش قبلاً ثبت شده است.'
    if payment_session.status == PaymentSession.Status.FAILED:
        return 'failed', None, 'این پرداخت قبلاً ناموفق ثبت شده است.'

    is_expired = (
        expire_after_minutes is not None
        and timezone.now() - payment_session.created_at >= timedelta(minutes=expire_after_minutes)
    )

    if payment_session.payment_method == Order.PaymentMethod.SNAPPPAY and payment_session.snapppay_payment_token:
        service = SnappPayService()
        if service.mock_enabled and not allow_pending_verify:
            try:
                status_data = service.get_status(payment_session.snapppay_payment_token)
            except SnappPayError as exc:
                if is_expired:
                    _mark_payment_session_failed(payment_session)
                    return 'failed', None, str(exc)
                return 'pending', None, str(exc)
            state = str(status_data.get('status') or '').upper()
            if state in GATEWAY_TERMINAL_STATES:
                _mark_payment_session_failed(payment_session)
                return 'failed', None, 'تراکنش در اسنپ‌پی لغو یا برگشت خورده است.'
            if state == 'PENDING':
                if is_expired:
                    _mark_payment_session_failed(payment_session)
                    return 'failed', None, 'مهلت پرداخت اسنپ‌پی به پایان رسیده است.'
                return 'pending', None, 'پرداخت هنوز در شبیه‌ساز اسنپ‌پی تأیید نشده است.'

        try:
            order = _verify_and_create_snapppay_order(payment_session)
            return 'completed', order, 'پرداخت اسنپ‌پی تأیید و سفارش ثبت شد.'
        except LateCouponReservationPayment as exc:
            return 'pending', None, str(exc)
        except SnappPayTerminalError as exc:
            _mark_payment_session_failed(payment_session)
            return 'failed', None, str(exc)
        except SnappPayTimeoutError as exc:
            return 'pending', None, str(exc)
        except SnappPayError as exc:
            if exc.status_code == 429 or exc.error_code == 1053:
                return 'pending', None, str(exc)
            if is_expired or exc.error_code in (1007, 1036):
                _mark_payment_session_failed(payment_session)
                return 'failed', None, str(exc)
            return 'pending', None, str(exc)
        except (DatabaseError, ValueError) as exc:
            logger.exception('Could not finalize SnappPay session %s during reconciliation: %s', payment_session.session_key, exc)
            return 'pending', None, 'پرداخت تأیید شده اما ثبت سفارش نیازمند بررسی است.'

    if payment_session.payment_method == Order.PaymentMethod.TOROBPAY and payment_session.torob_payment_token:
        try:
            order = _verify_and_create_torobpay_order(payment_session)
            return 'completed', order, 'پرداخت ترب‌پی تأیید و سفارش ثبت شد.'
        except LateCouponReservationPayment as exc:
            return 'pending', None, str(exc)
        except TorobPayTerminalError as exc:
            _mark_payment_session_failed(payment_session)
            return 'failed', None, str(exc)
        except TorobPayTimeoutError as exc:
            return 'pending', None, str(exc)
        except TorobPayError as exc:
            if is_expired:
                _mark_payment_session_failed(payment_session)
                return 'failed', None, str(exc)
            return 'pending', None, str(exc)
        except (DatabaseError, ValueError) as exc:
            logger.exception('Could not finalize TorobPay session %s during reconciliation: %s', payment_session.session_key, exc)
            return 'pending', None, 'پرداخت تأیید شده اما ثبت سفارش نیازمند بررسی است.'

    if is_expired:
        _mark_payment_session_failed(payment_session)
        return 'failed', None, 'مهلت تکمیل این جلسه پرداخت به پایان رسیده است.'
    return 'pending', None, 'اطلاعات توکن درگاه برای استعلام خودکار موجود نیست.'


@login_required
def checkout_view(request):
    """صفحه تکمیل سفارش"""
    cart = Cart(request)
    if not cart:
        messages.warning(request, 'سبد خرید شما خالی است.')
        return redirect('cart:detail')

    address_form = UserAddressForm() if not request.user.addresses.exists() else None
    return render(request, 'orders/checkout.html', _checkout_context(request, address_form))


def _checkout_context(request, address_form=None):
    cart = Cart(request)
    items = cart.get_items()
    addresses = list(request.user.addresses.all())
    selected_address = addresses[0] if len(addresses) == 1 else None

    coupon_discount = 0
    coupon = None
    coupon_code = request.session.get('coupon_code')
    if coupon_code:
        try:
            coupon = CouponCode.objects.get(code__iexact=coupon_code)
            if coupon.is_valid:
                coupon_discount = coupon.calculate_discount(cart.get_total_price())
        except CouponCode.DoesNotExist:
            pass

    shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
    total = cart.get_total_price()
    final_price = total - coupon_discount + shipping_cost
    snapppay_eligibility = SnappPayService().check_eligibility(final_price)
    return {
        'items': items,
        'addresses': addresses,
        'selected_address': selected_address,
        'address_form': address_form,
        'address_cities': IRAN_PROVINCES_CITIES,
        'note_value': request.POST.get('note', ''),
        'total_price': cart.get_total_original_price(),
        'discount_amount': cart.get_total_discount(),
        'subtotal': total,
        'coupon_discount': coupon_discount,
        'coupon': coupon,
        'shipping_cost': shipping_cost,
        'final_price': final_price,
        'torobpay_eligible': TorobPayService().is_eligible(final_price),
        'snapppay_eligible': snapppay_eligibility['eligible'],
        'snapppay_title': snapppay_eligibility['title_message'],
        'snapppay_description': snapppay_eligibility['description'],
    }


@login_required
@require_POST
def apply_coupon_view(request):
    """اعمال کد تخفیف (AJAX)"""
    code = request.POST.get('code', '').strip().upper()
    cart = Cart(request)
    if not cart:
        return JsonResponse({'error': 'سبد خرید شما خالی است'}, status=400)

    try:
        coupon = CouponCode.objects.get(code__iexact=code)
    except CouponCode.DoesNotExist:
        return JsonResponse({'error': 'کد تخفیف نامعتبر است'}, status=400)

    if not coupon.is_valid:
        return JsonResponse({'error': 'کد تخفیف منقضی شده یا به حد استفاده رسیده'}, status=400)

    total = cart.get_total_price()
    if total < coupon.min_order_amount:
        return JsonResponse({
            'error': f'حداقل مبلغ سفارش برای این کد {coupon.min_order_amount:,} تومان است'
        }, status=400)

    discount = coupon.calculate_discount(total)
    request.session['coupon_code'] = coupon.code
    shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
    final_price = total - discount + shipping_cost

    return JsonResponse({
        'success': True,
        'code': coupon.code,
        'discount': discount,
        'discount_percent': coupon.discount_percent,
        'final_price': final_price,
        'snapppay': SnappPayService().check_eligibility(final_price),
        'torobpay_eligible': TorobPayService().is_eligible(final_price),
        'message': f'کد تخفیف {coupon.discount_percent}% اعمال شد',
    })


@login_required
@require_POST
def remove_coupon_view(request):
    """حذف کد تخفیف"""
    if 'coupon_code' in request.session:
        del request.session['coupon_code']

    cart = Cart(request)
    if cart:
        shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
        final_price = cart.get_total_price() + shipping_cost
        snapppay = SnappPayService().check_eligibility(final_price)
        torobpay_eligible = TorobPayService().is_eligible(final_price)
    else:
        final_price = 0
        snapppay = {'eligible': False, 'title_message': '', 'description': ''}
        torobpay_eligible = False

    return JsonResponse({
        'success': True,
        'final_price': final_price,
        'snapppay': snapppay,
        'torobpay_eligible': torobpay_eligible,
        'message': 'کد تخفیف حذف شد',
    })


@login_required
@require_POST
def create_order_view(request):
    """ایجاد جلسه پرداخت و هدایت به درگاه (بدون ثبت سفارش قبل از پرداخت)"""
    cart = Cart(request)
    if not cart:
        messages.warning(request, 'سبد خرید شما خالی است.')
        return redirect('cart:detail')

    address_id = request.POST.get('address_id')
    note = request.POST.get('note', '')
    payment_method = request.POST.get('payment_method', Order.PaymentMethod.SEP)
    if payment_method not in Order.PaymentMethod.values:
        messages.error(request, 'روش پرداخت انتخاب‌شده معتبر نیست.')
        return redirect('orders:checkout')

    # دریافت یا ایجاد آدرس
    if not address_id:
        addresses = list(request.user.addresses.all())
        if len(addresses) == 1:
            address = addresses[0]
        elif len(addresses) > 1:
            messages.error(request, 'لطفاً یکی از آدرس‌های تحویل را انتخاب کنید.')
            return redirect('orders:checkout')
        else:
            address_fields = UserAddressForm.base_fields
            if not any(field_name in request.POST for field_name in address_fields):
                messages.error(request, 'لطفاً یک آدرس برای ارسال سفارش انتخاب کنید.')
                return redirect('orders:checkout')

            address_form = UserAddressForm(request.POST)
            if not address_form.is_valid():
                return render(
                    request,
                    'orders/checkout.html',
                    _checkout_context(request, address_form),
                )

            address = address_form.save(commit=False)
            address.user = request.user
            address.save()
    else:
        try:
            address = UserAddress.objects.get(pk=address_id, user=request.user)
        except (UserAddress.DoesNotExist, ValueError, TypeError):
            messages.error(request, 'آدرس انتخاب شده معتبر نیست. لطفاً یک آدرس معتبر انتخاب کنید.')
            return redirect('orders:checkout')

    # بررسی موجودی
    items = cart.get_items()
    for item in items:
        if item['variant'].stock < item['quantity']:
            messages.error(
                request,
                f'موجودی {item["variant"].perfume.name} ({item["variant"].get_size_display()}) '
                f'کافی نیست. موجودی فعلی: {item["variant"].stock}'
            )
            return redirect('cart:detail')

    # محاسبه مبالغ
    total_price = cart.get_total_original_price()
    discount_amount = cart.get_total_discount()
    subtotal = cart.get_total_price()

    # کد تخفیف
    coupon = None
    coupon_discount = 0
    coupon_code = request.session.get('coupon_code')
    if coupon_code:
        try:
            coupon = CouponCode.objects.get(code__iexact=coupon_code)
            if coupon.is_valid:
                coupon_discount = coupon.calculate_discount(subtotal)
        except CouponCode.DoesNotExist:
            pass

    shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
    final_price = subtotal - coupon_discount + shipping_cost

    # Eligibility is checked again at order submission; never trust a stale UI choice.
    if payment_method == Order.PaymentMethod.TOROBPAY and not TorobPayService().is_eligible(final_price):
        messages.error(request, 'پرداخت اعتباری ترب‌پی برای این سفارش در دسترس نیست. روش دیگری انتخاب کنید.')
        return redirect('orders:checkout')

    if payment_method == Order.PaymentMethod.SNAPPPAY and not SnappPayService().is_eligible(final_price):
        messages.error(request, 'پرداخت اقساطی و اعتباری اسنپ‌پی برای این سفارش در دسترس نیست. روش دیگری انتخاب کنید.')
        return redirect('orders:checkout')

    # ساخت اطلاعات جلسه پرداخت (هیچ سفارشی در Order ساخته نمی‌شود)
    address_data = {
        'full_name': address.full_name,
        'phone_number': address.phone_number,
        'province': address.province,
        'city': address.city,
        'address': address.address,
        'postal_code': address.postal_code,
    }
    items_data = [
        {
            'variant_id': item['variant'].pk,
            'perfume_name': item['variant'].perfume.name,
            'size': item['variant'].size,
            'quantity': item['quantity'],
            'price': item['variant'].price,
            'discount_percent': item['variant'].discount_percent,
        }
        for item in items
    ]
    order_number = Order.generate_order_number()
    snapppay_tx_id = (
        _allocate_snapppay_tx_id()
        if payment_method == Order.PaymentMethod.SNAPPPAY
        else None
    )

    payment_session = PaymentSession.objects.create(
        user=request.user,
        session_key=order_number,
        payment_method=payment_method,
        address_data=address_data,
        items_data=items_data,
        total_price=total_price,
        discount_amount=discount_amount,
        coupon_discount=coupon_discount,
        shipping_cost=shipping_cost,
        final_price=final_price,
        coupon=coupon,
        note=note,
        snapppay_transaction_id=snapppay_tx_id,
        status=PaymentSession.Status.PENDING,
    )

    if coupon is not None:
        from apps.orders.coupon_accounting import (
            CouponAccountingConflict,
            CouponAccountingMismatch,
            create_checkout_reservation,
        )
        try:
            reservation_result = create_checkout_reservation(payment_session.pk, coupon.pk)
        except (CouponAccountingConflict, CouponAccountingMismatch) as exc:
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            messages.error(request, str(exc))
            return redirect('orders:checkout')
        if reservation_result.action not in ('reservation_created', 'reservation_already_exists'):
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            messages.error(request, 'رزرو کد تخفیف انجام نشد؛ لطفاً دوباره تلاش کنید.')
            return redirect('orders:checkout')

    _remember_result_grant(request, PaymentResultGrant.issue_for_session(payment_session))
    request.session.pop('pending_payment_session', None)

    callback_url = request.build_absolute_uri(
        reverse('orders:payment_callback')
    )

    if payment_method == Order.PaymentMethod.SNAPPPAY:
        snapppay_return_url = getattr(settings, 'SNAPPPAY_RETURN_URL', '').strip() or callback_url
        try:
            result = SnappPayService().create_payment(
                payment_session=payment_session,
                items=items,
                return_url=snapppay_return_url,
            )
        except SnappPayError as exc:
            logger.error('SnappPay token request failed for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            messages.error(request, 'خطا در اتصال به اسنپ‌پی. لطفاً روش دیگری انتخاب یا دوباره تلاش کنید.')
            return redirect('orders:checkout')

        payment_session.snapppay_payment_token = result['payment_token']
        payment_session.save(update_fields=['snapppay_payment_token', 'updated_at'])
        return render(request, 'orders/redirect_to_gateway.html', {
            'gateway_url': result['payment_page_url'],
            'order': payment_session,
            'payment_provider': 'snapppay',
        })

    if payment_method == Order.PaymentMethod.TOROBPAY:
        try:
            result = TorobPayService().create_payment(
                order=payment_session,
                items=items,
                return_url=callback_url,
            )
        except TorobPayError as exc:
            logger.error('TorobPay token request failed for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            messages.error(request, 'خطا در اتصال به ترب‌پی. لطفاً روش دیگری انتخاب یا دوباره تلاش کنید.')
            return redirect('orders:checkout')

        payment_session.torob_payment_token = result['payment_token']
        payment_session.save(update_fields=['torob_payment_token', 'updated_at'])
        return render(request, 'orders/redirect_to_gateway.html', {
            'gateway_url': result['payment_page_url'],
            'order': payment_session,
            'payment_provider': 'torobpay',
        })

    # Existing SEP bank card flow.
    sep = SepPaymentService()
    result = sep.request_payment(
        amount=final_price,
        res_num=payment_session.session_key,
        callback_url=callback_url,
        mobile=request.user.phone_number,
    )

    if result['success']:
        payment_session.payment_token = result['token']
        payment_session.save(update_fields=['payment_token', 'updated_at'])
        return render(request, 'orders/redirect_to_gateway.html', {
            'gateway_url': result['url'],
            'payment_token': result['token'],
            'order': payment_session,
        })
    else:
        logger.error(
            'SEP token request failed for session %s: %s',
            payment_session.session_key,
            result.get('error', 'unknown error'),
        )
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        if settings.DEBUG:
            messages.error(
                request,
                f'خطا در اتصال به درگاه پرداخت: {result.get("error", "خطای نامشخص")}',
            )
        else:
            messages.error(request, 'خطا در اتصال به درگاه پرداخت. لطفاً دوباره تلاش کنید.')
        return redirect('cart:detail')


@require_http_methods(['GET'])
def snapppay_mock_gateway_view(request):
    """شبیه‌ساز محلی درگاه اسنپ‌پی؛ فقط در حالت DEBUG=True و SNAPPPAY_MOCK_MODE=True فعال است."""
    service = SnappPayService()
    if not service.mock_enabled:
        raise Http404()

    payment_token = (request.GET.get('paymentToken') or '').strip()
    return_url = (request.GET.get('returnURL') or '').strip()
    if not payment_token or not url_has_allowed_host_and_scheme(
        return_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        raise Http404()

    try:
        tx_data = service.get_status(payment_token)
    except SnappPayError as exc:
        raise Http404() from exc

    amount_rial = int(tx_data.get('amount') or 0)
    amount_toman = amount_rial // 10
    return render(request, 'orders/snapppay_mock_gateway.html', {
        'payment_token': payment_token,
        'transaction_id': tx_data.get('transactionId', ''),
        'tx_status': str(tx_data.get('status') or 'PENDING').upper(),
        'amount_rial': amount_rial,
        'amount_toman': amount_toman,
        'installment_toman': amount_toman // 4,
        'return_url': return_url,
    })


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def payment_callback_view(request):
    """دریافت نتیجه درگاه؛ سفارش فقط در صورت پرداخت قطعی و موفق ثبت می‌شود."""
    callback_data = request.POST if request.method == 'POST' else request.GET
    res_num = (callback_data.get('ResNum') or '').strip()
    callback_transaction_id = (callback_data.get('transactionId') or '').strip()
    state = callback_data.get('State', '').strip().upper()
    ref_num = callback_data.get('RefNum')

    payment_session = None
    if callback_transaction_id:
        payment_session = (
            PaymentSession.objects.filter(
                session_key=callback_transaction_id,
                payment_method=Order.PaymentMethod.TOROBPAY,
            ).first()
            or PaymentSession.objects.filter(
                snapppay_transaction_id=callback_transaction_id,
                payment_method=Order.PaymentMethod.SNAPPPAY,
            ).first()
        )
        if payment_session is None:
            direct_payment = DirectPayment.objects.filter(
                snapppay_transaction_id=callback_transaction_id,
                payment_method=Order.PaymentMethod.SNAPPPAY,
            ).first()
            if direct_payment is not None:
                return _handle_snapppay_direct_pay_callback(request, direct_payment, callback_data)
    elif res_num:
        payment_session = PaymentSession.objects.filter(
            session_key=res_num,
            payment_method=Order.PaymentMethod.SEP,
        ).first()
    else:
        logger.warning('Payment callback received without identifier.')
        return redirect('core:home')

    if payment_session is None:
        logger.warning('Payment session not found for callback identifier.')
        return redirect('core:home')

    # Callbacks never authenticate a user. Result pages are protected by an
    # authenticated owner/staff check or a short-lived PaymentResultGrant.

    # اگر سفارش این پرداخت قبلاً با موفقیت ساخته شده باشد (مثلاً رفرش یا تکرار کال‌بک)
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return redirect('orders:payment_result', order_number=payment_session.order.order_number)

    if payment_session.payment_method == Order.PaymentMethod.SNAPPPAY:
        if payment_session.status == PaymentSession.Status.FAILED:
            _restore_snapppay_cart(request, payment_session)
            return redirect('orders:payment_failure')

        snapp_state = callback_data.get('state', '').strip().upper()
        amount = callback_data.get('amount', '').strip()
        try:
            amount_matches = int(amount) == int(payment_session.final_price) * 10
        except (TypeError, ValueError):
            amount_matches = False

        if (
            snapp_state != 'OK'
            or not callback_transaction_id
            or callback_transaction_id != payment_session.snapppay_transaction_id
            or not amount_matches
            or not payment_session.snapppay_payment_token
        ):
            SnappPayService().mark_mock_failed(payment_session.snapppay_payment_token)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            _restore_snapppay_cart(request, payment_session)
            return redirect('orders:payment_failure')

        try:
            order = _verify_and_create_snapppay_order(payment_session)
        except LateCouponReservationPayment as exc:
            logger.warning('Late coupon reservation payment: %s', exc)
            request.session['pending_payment_session'] = payment_session.session_key
            return redirect('orders:payment_failure')
        except SnappPayTimeoutError as exc:
            logger.warning('SnappPay verification/settlement timed out for session %s: %s', payment_session.session_key, exc)
            request.session['pending_payment_session'] = payment_session.session_key
            request.session['skip_auto_reconcile_once'] = True
            _restore_snapppay_cart(request, payment_session)
            return redirect('orders:payment_failure')
        except SnappPayError as exc:
            if exc.status_code == 429 or exc.error_code == 1053:
                logger.warning('SnappPay verification/settlement rate-limited or ongoing for session %s: %s', payment_session.session_key, exc)
                request.session['pending_payment_session'] = payment_session.session_key
                request.session['skip_auto_reconcile_once'] = True
                _restore_snapppay_cart(request, payment_session)
                return redirect('orders:payment_failure')
            logger.error('SnappPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            request.session.pop('pending_payment_session', None)
            request.session.pop('skip_auto_reconcile_once', None)
            _restore_snapppay_cart(request, payment_session)
            return redirect('orders:payment_failure')
        except (DatabaseError, ValueError) as exc:
            logger.exception('SnappPay order creation failed for session %s: %s', payment_session.session_key, exc)
            request.session['pending_payment_session'] = payment_session.session_key
            request.session['skip_auto_reconcile_once'] = True
            _restore_snapppay_cart(request, payment_session)
            return redirect('orders:payment_failure')

        try:
            Cart(request).clear()
            request.session.pop('coupon_code', None)
            request.session.pop('pending_payment_session', None)
            request.session.pop('skip_auto_reconcile_once', None)
        except Exception:
            pass

        return redirect('orders:payment_result', order_number=order.order_number)

    if payment_session.payment_method == Order.PaymentMethod.TOROBPAY:
        transaction_id = callback_transaction_id
        state = callback_data.get('state', '').strip().upper()
        amount = callback_data.get('amount', '').strip()
        try:
            amount_matches = int(amount) == int(payment_session.final_price) * 10
        except (TypeError, ValueError):
            amount_matches = False

        if (
            state != 'OK'
            or not transaction_id
            or transaction_id != payment_session.session_key
            or not amount_matches
            or not payment_session.torob_payment_token
        ):
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            request.session.pop('pending_payment_session', None)
            request.session.pop('skip_auto_reconcile_once', None)
            return redirect('orders:payment_failure')

        try:
            order = _verify_and_create_torobpay_order(payment_session)
        except LateCouponReservationPayment as exc:
            logger.warning('Late coupon reservation payment: %s', exc)
            request.session['pending_payment_session'] = payment_session.session_key
            return redirect('orders:payment_failure')
        except TorobPayTimeoutError as exc:
            logger.warning('TorobPay verification/settlement timed out for session %s: %s', payment_session.session_key, exc)
            request.session['pending_payment_session'] = payment_session.session_key
            request.session['skip_auto_reconcile_once'] = True
            return redirect('orders:payment_failure')
        except TorobPayError as exc:
            logger.error('TorobPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            request.session.pop('pending_payment_session', None)
            request.session.pop('skip_auto_reconcile_once', None)
            return redirect('orders:payment_failure')
        except (DatabaseError, ValueError) as exc:
            logger.exception('TorobPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
            request.session['pending_payment_session'] = payment_session.session_key
            request.session['skip_auto_reconcile_once'] = True
            return redirect('orders:payment_failure')

        try:
            Cart(request).clear()
            request.session.pop('coupon_code', None)
            request.session.pop('pending_payment_session', None)
            request.session.pop('skip_auto_reconcile_once', None)
        except Exception:
            pass

        return redirect('orders:payment_result', order_number=order.order_number)

    if payment_session.payment_method != Order.PaymentMethod.SEP:
        return redirect('orders:payment_failure')

    # اگر کاربر انصراف داده یا درگاه سپ خطا برگردانده باشد
    if state != 'OK' or not ref_num:
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return redirect('orders:payment_failure')

    callback_terminal = callback_data.get('TerminalId')
    if callback_terminal and str(callback_terminal) != str(settings.SEP_TERMINAL_ID):
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return redirect('orders:payment_failure')

    result = SepPaymentService().verify_payment(ref_num=ref_num, amount=payment_session.final_price)
    if not result['success']:
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return redirect('orders:payment_failure')

    try:
        with transaction.atomic():
            payment_session = PaymentSession.objects.select_for_update().get(pk=payment_session.pk)
            if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
                return redirect('orders:payment_result', order_number=payment_session.order.order_number)

            if payment_session.coupon_id:
                now = timezone.now()
                precheck_reservation = (
                    CouponReservation.objects.select_for_update()
                    .select_related('coupon')
                    .filter(
                        coupon_id=payment_session.coupon_id,
                        session=payment_session,
                        status=CouponReservation.Status.RESERVED,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{payment_session.pk}',
                        expires_at__gt=now,
                    )
                    .order_by('pk')
                    .first()
                )
                precheck_coupon = CouponCode.objects.select_for_update().get(pk=payment_session.coupon_id)
                if precheck_reservation is None:
                    raise LateCouponReservationPayment(
                        'Verified payment cannot finalize because coupon reservation is missing or expired.'
                    )
                if precheck_coupon.is_accounting_frozen:
                    raise CouponAccountingConflict('Frozen coupon cannot be consumed.')
                if not (precheck_coupon.valid_from <= now <= precheck_coupon.valid_to):
                    raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

            if Order.objects.filter(payment_ref_num=result['payment_ref_num']).exists():
                raise IntegrityError('SEP RefNum was already used for another order.')

            # بررسی و کسر موجودی واریانت‌ها
            for item_data in payment_session.items_data:
                variant_id = item_data.get('variant_id')
                qty = item_data.get('quantity', 1)
                if variant_id:
                    variant = PerfumeVariant.objects.select_for_update().get(pk=variant_id)
                    if variant.stock < qty:
                        raise ValueError(f"Insufficient stock for {variant}")
                    variant.stock -= qty
                    variant.save(update_fields=['stock'])
                    if variant.stock <= 2:
                        transaction.on_commit(lambda v_id=variant.id: notify_admin_low_stock(v_id))

            # ایجاد سفارش نهایی در وضعیت "در حال پردازش"
            order = Order.objects.create(
                user=payment_session.user,
                order_number=payment_session.session_key,
                full_name=payment_session.full_name,
                phone_number=payment_session.phone_number,
                province=payment_session.province,
                city=payment_session.city,
                address=payment_session.address,
                postal_code=payment_session.postal_code,
                total_price=payment_session.total_price,
                discount_amount=payment_session.discount_amount,
                coupon_discount=payment_session.coupon_discount,
                shipping_cost=payment_session.shipping_cost,
                final_price=payment_session.final_price,
                status=Order.Status.PROCESSING,
                payment_method=Order.PaymentMethod.SEP,
                payment_token=payment_session.payment_token,
                payment_ref_num=result['payment_ref_num'],
                ref_id=result['ref_id'],
                paid_at=timezone.now(),
                coupon=payment_session.coupon,
                note=payment_session.note,
            )

            for item_data in payment_session.items_data:
                variant_id = item_data.get('variant_id')
                variant = PerfumeVariant.objects.filter(pk=variant_id).first() if variant_id else None
                OrderItem.objects.create(
                    order=order,
                    variant=variant,
                    perfume_name=item_data.get('perfume_name', ''),
                    size=item_data.get('size', 0),
                    quantity=item_data.get('quantity', 1),
                    price=item_data.get('price', 0),
                    discount_percent=item_data.get('discount_percent', 0),
                )

            if order.coupon:
                from apps.orders.coupon_accounting import (
                    CouponAccountingConflict,
                    CouponAccountingMismatch,
                    consume_reservation,
                )

                now = timezone.now()
                reservation = (
                    CouponReservation.objects.select_for_update()
                    .filter(
                        coupon=order.coupon,
                        session=payment_session,
                        status=CouponReservation.Status.RESERVED,
                        is_accounting_authority=True,
                        accounting_session_key=f'session:{payment_session.pk}',
                        expires_at__gt=now,
                    )
                    .order_by('pk')
                    .first()
                )
                if reservation is None:
                    terminal_reservation = (
                        CouponReservation.objects.select_for_update()
                        .filter(
                            coupon=order.coupon,
                            session=payment_session,
                            is_accounting_authority=True,
                            accounting_session_key=f'session:{payment_session.pk}',
                        )
                        .order_by('pk')
                        .first()
                    )
                    provider_reference = (
                        result.get('payment_ref_num')
                        or result.get('ref_id')
                        or payment_session.session_key
                    )
                _record_late_coupon_payment(
                    payment_session,
                    terminal_reservation,
                    provider=payment_session.payment_method,
                    provider_reference=provider_reference,
                )
                raise LateCouponReservationPayment(
                    'Verified payment cannot finalize because coupon reservation is missing or expired.'
                )

                coupon = type(order.coupon).objects.select_for_update().get(pk=order.coupon_id)
                if coupon.is_accounting_frozen:
                    raise CouponAccountingConflict('Frozen coupon cannot be consumed.')
                if not (coupon.valid_from <= now <= coupon.valid_to):
                    raise CouponAccountingConflict('Coupon is outside valid-from/valid-to range.')

                try:
                    consume_reservation(reservation.pk, order_id=order.pk)
                except (CouponAccountingConflict, CouponAccountingMismatch) as exc:
                    raise CouponAccountingConflict(str(exc)) from exc

            payment_session.status = PaymentSession.Status.COMPLETED
            payment_session.order = order
            payment_session.save(update_fields=['status', 'order', 'updated_at'])
            transaction.on_commit(lambda o_id=order.id: notify_admin_new_order(o_id))
    except LateCouponReservationPayment as exc:
        logger.warning('Late coupon reservation payment: %s', exc)
        request.session['pending_payment_session'] = payment_session.session_key
        return redirect('orders:payment_failure')
    except IntegrityError:
        return redirect('orders:payment_failure')
    except (DatabaseError, ValueError) as exc:
        logger.exception('Could not create order for session %s: %s', payment_session.session_key, exc)
        return redirect('orders:payment_failure')

    try:
        Cart(request).clear()
        request.session.pop('coupon_code', None)
    except Exception:
        pass

    return redirect('orders:payment_result', order_number=order.order_number)


def _restore_snapppay_cart(request, payment_session):
    """Restore checkout items if the gateway return arrived without the original session."""
    cart = Cart(request)
    if cart:
        return

    restored_items = {}
    for item in payment_session.items_data or []:
        variant_id = item.get('variant_id')
        try:
            quantity = int(item.get('quantity') or 0)
        except (TypeError, ValueError):
            continue
        if variant_id and quantity > 0:
            restored_items[str(variant_id)] = {
                'quantity': quantity,
                'price': item.get('price', 0),
            }

    if restored_items:
        cart.cart.update(restored_items)
        cart.save()


def payment_failure_view(request):
    """صفحه نتیجه پرداخت ناموفق یا در حال بررسی برای تراکنش‌های معلق درگاه"""
    pending_session = None
    is_pending = False
    error_message = 'متأسفانه پرداخت انجام نشد یا توسط کاربر لغو گردید. هیچ سفارشی ثبت نشد.'

    skip_auto_reconcile = bool(request.session.pop('skip_auto_reconcile_once', False))
    session_key = (
        request.GET.get('session')
        or request.session.get('pending_payment_session')
        or ''
    ).strip()

    if session_key:
        ps = PaymentSession.objects.select_related('order').filter(
            session_key=session_key,
        ).first()
        if ps is not None and not _user_can_view_payment(request.user, ps.user_id):
            grant = PaymentResultGrant.resolve(request, session=ps)
            if grant is not None:
                return render(request, 'orders/payment_result_limited.html', {
                    'limited_result': _limited_session_result(ps),
                })
        elif ps is not None:
            if ps.status == PaymentSession.Status.COMPLETED and ps.order:
                request.session.pop('pending_payment_session', None)
                return redirect('orders:payment_result', order_number=ps.order.order_number)
            if (
                ps.status == PaymentSession.Status.PENDING
                and ps.payment_method in (Order.PaymentMethod.SNAPPPAY, Order.PaymentMethod.TOROBPAY)
                and (ps.snapppay_payment_token or ps.torob_payment_token)
            ):
                if skip_auto_reconcile:
                    pending_session = ps
                    is_pending = True
                    error_message = 'پاسخ نهایی درگاه هنوز دریافت نشده است. لطفاً وضعیت پرداخت را مجدداً بررسی کنید.'
                else:
                    outcome, order, msg = reconcile_pending_payment_session(
                        ps,
                        allow_pending_verify=True,
                        expire_after_minutes=None,
                    )
                    if outcome == 'completed' and order:
                        try:
                            Cart(request).clear()
                            request.session.pop('coupon_code', None)
                            request.session.pop('pending_payment_session', None)
                        except Exception:
                            pass
                        return redirect('orders:payment_result', order_number=order.order_number)
                    if outcome == 'pending':
                        pending_session = ps
                        is_pending = True
                        error_message = msg or 'پرداخت شما در انتظار تأیید نهایی از سوی درگاه است.'
                    else:
                        request.session.pop('pending_payment_session', None)
                        if msg:
                            error_message = msg
            elif ps.status == PaymentSession.Status.FAILED:
                request.session.pop('pending_payment_session', None)

    return render(request, 'orders/payment_result.html', {
        'order': None,
        'success': False,
        'is_pending': is_pending,
        'pending_session': pending_session,
        'error_message': error_message,
    })


def payment_result_view(request, order_number):
    """صفحه نتیجه پرداخت موفق؛ فقط مالک/کارکنان یا یک مجوز کوتاه‌عمر محدود"""
    order = Order.objects.select_related('user').filter(order_number=order_number).first()
    if order is None:
        raise Http404

    if not _user_can_view_payment(request.user, order.user_id):
        payment_session = getattr(order, 'payment_session', None)
        grant = (
            PaymentResultGrant.resolve(request, session=payment_session)
            if payment_session is not None
            else None
        )
        if grant is None:
            if not request.user.is_authenticated:
                return _result_login_redirect(request)
            raise Http404
        return render(request, 'orders/payment_result_limited.html', {
            'limited_result': _limited_order_result(order),
        })

    success = order.status in [
        Order.Status.PROCESSING,
        Order.Status.SHIPPED,
        Order.Status.DELIVERED,
    ]
    if success:
        Cart(request).clear()
        request.session.pop('coupon_code', None)
    return render(request, 'orders/payment_result.html', {
        'order': order,
        'success': success,
    })


@login_required
def order_detail_view(request, order_number):
    """جزئیات سفارش"""
    order = get_object_or_404(
        Order,
        order_number=order_number,
        user=request.user,
    )
    items = order.items.all()
    tracking = PostexTrackingService().get_tracking(order.tracking_code)

    context = {
        'order': order,
        'items': items,
        'tracking': tracking,
    }
    return render(request, 'orders/order_detail.html', context)


def _retry_gateway_verification(request, order_number, *, payment_method, provider_label):
    """Shared handler for retrying pending SnappPay/TorobPay checkout sessions."""
    order = Order.objects.filter(order_number=order_number, user=request.user).first()
    if order:
        return redirect('orders:detail', order_number=order.order_number)

    payment_session = PaymentSession.objects.filter(
        session_key=order_number,
        user=request.user,
        payment_method=payment_method,
        status=PaymentSession.Status.PENDING,
    ).first()

    has_token = bool(
        payment_session
        and (
            payment_session.snapppay_payment_token
            if payment_method == Order.PaymentMethod.SNAPPPAY
            else payment_session.torob_payment_token
        )
    )
    if not payment_session or not has_token:
        messages.error(request, f'این پرداخت برای بررسی مجدد {provider_label} قابل استفاده نیست.')
        return redirect('cart:detail')

    outcome, order, msg = reconcile_pending_payment_session(
        payment_session,
        allow_pending_verify=True,
        expire_after_minutes=None,
    )
    if outcome == 'completed' and order:
        try:
            Cart(request).clear()
            request.session.pop('coupon_code', None)
            request.session.pop('pending_payment_session', None)
        except Exception:
            pass
        messages.success(request, f'پرداخت {provider_label} تأیید شد و سفارش شما با موفقیت ثبت شد.')
        return redirect('orders:detail', order_number=order.order_number)

    if outcome == 'pending':
        request.session['pending_payment_session'] = payment_session.session_key
        messages.warning(request, f'{provider_label} هنوز پرداخت را تأیید نکرده است. کمی بعد دوباره تلاش کنید.')
        return redirect('orders:payment_failure')

    request.session.pop('pending_payment_session', None)
    messages.error(request, msg or f'پرداخت در {provider_label} ناموفق یا لغو شده است.')
    return redirect('orders:payment_failure')


@login_required
@require_POST
def retry_torobpay_verification_view(request, order_number):
    """بررسی مجدد پرداخت ترب‌پی در صورت قطعی اتصال کاربر پس از پرداخت"""
    return _retry_gateway_verification(
        request,
        order_number,
        payment_method=Order.PaymentMethod.TOROBPAY,
        provider_label='ترب‌پی',
    )


@login_required
@require_POST
def retry_snapppay_verification_view(request, order_number):
    """بررسی مجدد پرداخت اسنپ‌پی در صورت قطعی اتصال کاربر پس از پرداخت"""
    return _retry_gateway_verification(
        request,
        order_number,
        payment_method=Order.PaymentMethod.SNAPPPAY,
        provider_label='اسنپ‌پی',
    )


@login_required
@require_POST
def cancel_order_view(request, order_number):
    """لغو سفارش توسط کاربر (فقط در وضعیت در حال پردازش)"""
    order = get_object_or_404(Order, order_number=order_number, user=request.user)

    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            if not order.can_cancel:
                messages.error(request, 'این سفارش قابل لغو نیست.')
                return redirect('orders:detail', order_number=order.order_number)

            if (
                order.payment_method == Order.PaymentMethod.TOROBPAY
                and order.torob_payment_token
            ):
                try:
                    TorobPayService().cancel_transaction(order.torob_payment_token)
                except TorobPayError as cancel_error:
                    logger.error(
                        'TorobPay cancellation failed for order %s: %s',
                        order.order_number,
                        cancel_error,
                    )
                    messages.error(
                        request,
                        'لغو سفارش در ترب‌پی تأیید نشد؛ سفارش در سایت هم لغو نشد. کمی بعد دوباره تلاش کنید.',
                    )
                    return redirect('orders:detail', order_number=order.order_number)

            if (
                order.payment_method == Order.PaymentMethod.SNAPPPAY
                and order.snapppay_payment_token
            ):
                try:
                    SnappPayService().cancel_transaction(order.snapppay_payment_token)
                except SnappPayError as cancel_error:
                    logger.error(
                        'SnappPay cancellation failed for order %s: %s',
                        order.order_number,
                        cancel_error,
                    )
                    messages.error(
                        request,
                        'لغو سفارش در اسنپ‌پی تأیید نشد؛ سفارش در سایت هم لغو نشد. کمی بعد دوباره تلاش کنید.',
                    )
                    return redirect('orders:detail', order_number=order.order_number)

            # برگشت موجودی و استفاده از کد تخفیف
            if order.status == Order.Status.PROCESSING:
                restore_order_inventory_and_coupon(order)

            order.status = Order.Status.CANCELLED
            order.save(update_fields=['status', 'updated_at'])
            transaction.on_commit(lambda o_id=order.id: notify_admin_order_cancelled(o_id))
    except DatabaseError:
        logger.exception('Could not save cancellation for order %s.', order.order_number)
        messages.error(request, 'لغو سفارش ثبت نشد؛ لطفاً دوباره تلاش کنید یا با پشتیبانی تماس بگیرید.')
        return redirect('orders:detail', order_number=order.order_number)

    messages.success(request, 'سفارش شما با موفقیت لغو شد.')
    return redirect('orders:detail', order_number=order.order_number)


@login_required
@require_POST
def request_return_view(request, order_number):
    """درخواست مرجوعی سفارش توسط کاربر با ذکر علت و بارگذاری اختیاری تصویر"""
    order = get_object_or_404(Order, order_number=order_number, user=request.user)

    if not order.can_return:
        messages.error(request, 'امکان ثبت درخواست مرجوعی برای این سفارش در وضعیت فعلی وجود ندارد.')
        return redirect('orders:detail', order_number=order.order_number)

    form = OrderReturnForm(request.POST, request.FILES)
    if not form.is_valid():
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, error)
        return redirect('orders:detail', order_number=order.order_number)

    reason = form.cleaned_data['return_reason']
    image = form.cleaned_data.get('return_image')

    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            if not order.can_return:
                messages.error(request, 'امکان ثبت درخواست مرجوعی برای این سفارش در وضعیت فعلی وجود ندارد.')
                return redirect('orders:detail', order_number=order.order_number)

            # اگر تصویر جدیدی ارسال شده و قبلاً تصویری ذخیره شده باشد، فایل قبلی را پاک می‌کنیم
            if image and order.return_image:
                try:
                    order.return_image.delete(save=False)
                except Exception:
                    pass

            order.pre_return_status = order.status
            order.status = Order.Status.RETURN_REQUESTED
            order.return_reason = reason
            if image:
                order.return_image = image
            order.return_requested_at = timezone.now()

            update_fields = [
                'status',
                'pre_return_status',
                'return_reason',
                'return_requested_at',
                'updated_at',
            ]
            if image:
                update_fields.append('return_image')

            order.save(update_fields=update_fields)
            transaction.on_commit(lambda o_id=order.id: notify_admin_return_requested(o_id))
    except DatabaseError:
        logger.exception('Could not save return request for order %s.', order.order_number)
        messages.error(request, 'خطا در ثبت درخواست مرجوعی؛ لطفاً دوباره تلاش کنید یا با پشتیبانی تماس بگیرید.')
        return redirect('orders:detail', order_number=order.order_number)

    messages.success(request, 'درخواست مرجوعی شما با موفقیت ثبت شد.')
    return redirect('orders:detail', order_number=order.order_number)


@login_required
@require_POST
def cancel_return_request_view(request, order_number):
    """لغو درخواست مرجوعی توسط کاربر و بازگشت به وضعیت قبلی سفارش"""
    order = get_object_or_404(Order, order_number=order_number, user=request.user)

    if not order.can_cancel_return:
        messages.error(request, 'امکان لغو درخواست مرجوعی برای این سفارش وجود ندارد.')
        return redirect('orders:detail', order_number=order.order_number)

    try:
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order.pk)
            if not order.can_cancel_return:
                messages.error(request, 'امکان لغو درخواست مرجوعی برای این سفارش وجود ندارد.')
                return redirect('orders:detail', order_number=order.order_number)

            revert_status = order.pre_return_status or Order.Status.DELIVERED
            valid_statuses = [
                choice[0]
                for choice in Order.Status.choices
                if choice[0] != Order.Status.RETURN_REQUESTED
            ]
            if revert_status not in valid_statuses:
                revert_status = Order.Status.DELIVERED

            # پاک‌سازی فایل تصویر مرجوعی در صورت لغو
            if order.return_image:
                try:
                    order.return_image.delete(save=False)
                except Exception:
                    pass
                order.return_image = None

            order.status = revert_status
            order.pre_return_status = ''
            order.return_reason = ''
            order.return_requested_at = None
            order.save(update_fields=[
                'status',
                'pre_return_status',
                'return_reason',
                'return_image',
                'return_requested_at',
                'updated_at',
            ])
            transaction.on_commit(lambda o_id=order.id: notify_admin_return_cancelled(o_id))
    except DatabaseError:
        logger.exception('Could not cancel return request for order %s.', order.order_number)
        messages.error(request, 'خطا در لغو درخواست مرجوعی؛ لطفاً دوباره تلاش کنید.')
        return redirect('orders:detail', order_number=order.order_number)

    messages.success(request, 'درخواست مرجوعی با موفقیت لغو شد')
    return redirect('orders:detail', order_number=order.order_number)


# ==============================================================================
# پرداخت مستقیم / دلخواه (/pay)
# ==============================================================================

def _check_snapppay_eligibility_response(request):
    """Parse amount query param and query SnappPay eligibility dynamically."""
    amount_raw = request.GET.get('amount', '')
    persian_arabic = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
    cleaned = str(amount_raw).translate(persian_arabic).replace(',', '').replace('،', '').replace(' ', '').strip()
    try:
        amount = int(cleaned)
    except (TypeError, ValueError):
        return JsonResponse({'eligible': False, 'title_message': '', 'description': ''})

    if amount < 1000 or amount > 500_000_000:
        return JsonResponse({'eligible': False, 'title_message': '', 'description': ''})

    return JsonResponse(SnappPayService().check_eligibility(amount))


@require_GET
def snapppay_eligible_view(request):
    """بررسی پویای امکان پرداخت اسنپ‌پی برای نمایش در صفحه محصول (PDP)"""
    return _check_snapppay_eligibility_response(request)


@login_required
@require_GET
def direct_pay_snapppay_eligible_view(request):
    """بررسی پویای امکان پرداخت اسنپ‌پی برای مبلغ واردشده در صفحه پرداخت مستقیم"""
    return _check_snapppay_eligibility_response(request)


@login_required
def direct_pay_view(request):
    """
    صفحه پرداخت آزاد/مستقیم با تعیین مبلغ، روش پرداخت (سپ، اسنپ‌پی یا ترب‌پی) و توضیحات.
    ورود به این صفحه نیازمند ورود کاربر به حساب کاربری است.
    """
    if request.method == 'POST':
        form = DirectPaymentForm(request.POST)
        if form.is_valid():
            amount = form.cleaned_data['amount']
            payment_method = form.cleaned_data['payment_method']
            description = form.cleaned_data['description']

            if payment_method == Order.PaymentMethod.SNAPPPAY and not SnappPayService().is_eligible(amount):
                messages.error(request, 'پرداخت اسنپ‌پی برای این مبلغ در دسترس نیست. لطفاً درگاه دیگری انتخاب کنید.')
                return render(request, 'orders/pay.html', {'form': form})

            snapppay_tx_id = (
                _allocate_snapppay_tx_id(is_direct=True)
                if payment_method == Order.PaymentMethod.SNAPPPAY
                else None
            )

            payment = DirectPayment.objects.create(
                user=request.user,
                amount=amount,
                payment_method=payment_method,
                description=description,
                snapppay_transaction_id=snapppay_tx_id,
                status=DirectPayment.Status.PENDING,
            )
            _remember_result_grant(request, PaymentResultGrant.issue_for_direct_payment(payment))

            try:
                callback_url = request.build_absolute_uri(reverse('pay_callback'))
            except Exception:
                callback_url = request.build_absolute_uri('/pay/callback/')

            if payment_method == Order.PaymentMethod.SNAPPPAY:
                snapppay_return_url = getattr(settings, 'SNAPPPAY_RETURN_URL', '').strip() or callback_url
                try:
                    result = SnappPayService().create_direct_payment(
                        payment=payment,
                        return_url=snapppay_return_url,
                    )
                except SnappPayError as exc:
                    logger.error('SnappPay direct pay failed for %s: %s', payment.tracking_number, exc)
                    payment.status = DirectPayment.Status.FAILED
                    payment.save(update_fields=['status', 'updated_at'])
                    messages.error(request, 'خطا در اتصال به اسنپ‌پی. لطفاً درگاه سپ را انتخاب یا دوباره تلاش کنید.')
                    return render(request, 'orders/pay.html', {'form': form})

                payment.snapppay_payment_token = result['payment_token']
                payment.save(update_fields=['snapppay_payment_token', 'updated_at'])
                return render(request, 'orders/redirect_to_gateway.html', {
                    'gateway_url': result['payment_page_url'],
                    'order': payment,
                    'payment_provider': 'snapppay',
                })

            if payment_method == Order.PaymentMethod.TOROBPAY:
                try:
                    result = TorobPayService().create_direct_payment(
                        payment=payment,
                        return_url=callback_url,
                    )
                except TorobPayError as exc:
                    logger.error('TorobPay direct pay failed for %s: %s', payment.tracking_number, exc)
                    payment.status = DirectPayment.Status.FAILED
                    payment.save(update_fields=['status', 'updated_at'])
                    messages.error(request, 'خطا در اتصال به ترب‌پی. لطفاً درگاه سپ را انتخاب یا دوباره تلاش کنید.')
                    return render(request, 'orders/pay.html', {'form': form})

                payment.torob_payment_token = result['payment_token']
                payment.save(update_fields=['torob_payment_token', 'updated_at'])
                return render(request, 'orders/redirect_to_gateway.html', {
                    'gateway_url': result['payment_page_url'],
                    'order': payment,
                    'payment_provider': 'torobpay',
                })

            # درگاه بانکی سپ
            sep = SepPaymentService()
            result = sep.request_payment(
                amount=payment.amount,
                res_num=payment.tracking_number,
                callback_url=callback_url,
                mobile=request.user.phone_number,
            )

            if result.get('success'):
                payment.payment_token = result['token']
                payment.save(update_fields=['payment_token', 'updated_at'])
                return render(request, 'orders/redirect_to_gateway.html', {
                    'gateway_url': result['url'],
                    'payment_token': result['token'],
                    'order': payment,
                })
            else:
                logger.error('SEP direct pay failed for %s: %s', payment.tracking_number, result.get('error'))
                payment.status = DirectPayment.Status.FAILED
                payment.save(update_fields=['status', 'updated_at'])
                error_msg = result.get('error', 'خطا در اتصال به درگاه پرداخت سپ')
                messages.error(request, error_msg)
                return render(request, 'orders/pay.html', {'form': form})
    else:
        form = DirectPaymentForm()

    return render(request, 'orders/pay.html', {'form': form})


def _verify_and_settle_snapppay_direct_payment_detailed(payment):
    """Return ('completed'|'terminal'|'timeout'|'error', message, error_code) for SnappPay DirectPayment."""
    if payment.payment_method != Order.PaymentMethod.SNAPPPAY or not payment.snapppay_payment_token:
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
        service = SnappPayService()
        tx_id = service.verify_and_settle_transaction(
            payment_token=payment.snapppay_payment_token,
            expected_transaction_id=payment.snapppay_transaction_id,
            expected_amount_toman=payment.amount,
        )

        if (
            DirectPayment.objects.filter(snapppay_transaction_id=tx_id).exclude(pk=payment.pk).exists()
            or Order.objects.filter(snapppay_transaction_id=tx_id).exists()
        ):
            return 'terminal', 'این شناسه تراکنش اسنپ‌پی قبلاً در سیستم ثبت شده است.', None

        with transaction.atomic():
            locked = DirectPayment.objects.select_for_update().get(pk=payment.pk)
            if locked.status == DirectPayment.Status.COMPLETED:
                return 'completed', 'پرداخت قبلاً ثبت و تأیید شده است.', None

            locked.status = DirectPayment.Status.COMPLETED
            locked.snapppay_transaction_id = tx_id
            locked.ref_id = tx_id
            locked.paid_at = timezone.now()
            locked.save(update_fields=['status', 'snapppay_transaction_id', 'ref_id', 'paid_at', 'updated_at'])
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


def verify_and_settle_snapppay_direct_payment(payment):
    """
    استعلام، تأیید (Verify) و تسویه (Settle) پرداخت مستقیم اسنپ‌پی به صورت امن و اتمیک.
    """
    outcome, message, _ = _verify_and_settle_snapppay_direct_payment_detailed(payment)
    return outcome == 'completed', message


def _handle_snapppay_direct_pay_callback(request, payment, callback_data):
    """پردازش مشترک بازگشت اسنپ‌پی برای پرداخت مستقیم (بدون ورود خودکار)"""
    if payment.status == DirectPayment.Status.COMPLETED:
        return redirect('pay_result', tracking_number=payment.tracking_number)

    if payment.status in (DirectPayment.Status.FAILED, DirectPayment.Status.CANCELLED):
        return redirect('pay_result', tracking_number=payment.tracking_number)

    state = callback_data.get('state', '').strip().upper()
    amount = callback_data.get('amount', '').strip()
    tx_id = (callback_data.get('transactionId') or '').strip()
    try:
        amount_matches = int(amount) == int(payment.amount) * 10
    except (TypeError, ValueError):
        amount_matches = False

    if (
        state != 'OK'
        or not tx_id
        or tx_id != payment.snapppay_transaction_id
        or not amount_matches
        or not payment.snapppay_payment_token
    ):
        SnappPayService().mark_mock_failed(payment.snapppay_payment_token)
        payment.status = DirectPayment.Status.FAILED
        payment.save(update_fields=['status', 'updated_at'])
        return redirect('pay_result', tracking_number=payment.tracking_number)

    success, message = verify_and_settle_snapppay_direct_payment(payment)
    if not success:
        logger.error('SnappPay direct payment verification failed for %s: %s', payment.tracking_number, message)
        payment.status = DirectPayment.Status.PENDING
        payment.save(update_fields=['status', 'updated_at'])

    return redirect('pay_result', tracking_number=payment.tracking_number)


def _verify_and_settle_torobpay_direct_payment_detailed(payment):
    """Return ('completed'|'terminal'|'timeout'|'error', message) for TorobPay DirectPayment."""
    if payment.payment_method != Order.PaymentMethod.TOROBPAY or not payment.torob_payment_token:
        return 'terminal', 'توکن پرداخت ترب‌پی یافت نشد.'

    service = TorobPayService()
    try:
        status = service.get_status(payment.torob_payment_token)
        try:
            amount_matches = int(status.get('amount')) == int(payment.amount) * 10
        except (TypeError, ValueError):
            amount_matches = False

        if not amount_matches:
            return 'terminal', 'مبلغ سفارش در ترب‌پی با مبلغ پرداخت مطابقت ندارد.'

        state = str(status.get('status') or '').upper()
        if state == 'SETTLE':
            tx_id = str(status.get('transactionId') or '')
        elif state == 'PENDING':
            v = service.verify(payment.torob_payment_token)
            verified_tx = str(v.get('transactionId') or '')
            s = service.settle(payment.torob_payment_token)
            tx_id = str(s.get('transactionId') or verified_tx)
        elif state == 'VERIFY':
            s = service.settle(payment.torob_payment_token)
            tx_id = str(s.get('transactionId') or '')
        elif state in GATEWAY_TERMINAL_STATES:
            return 'terminal', f'وضعیت پرداخت در ترب‌پی: {state}'
        else:
            return 'error', f'وضعیت پرداخت در ترب‌پی: {state}'

        # جلوگیری از حملات Replay: این شناسه نباید قبلاً برای پرداخت یا سفارش دیگری ثبت شده باشد
        if (
            DirectPayment.objects.filter(torob_transaction_id=tx_id).exclude(pk=payment.pk).exists()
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
            payment.save(update_fields=['status', 'torob_transaction_id', 'ref_id', 'paid_at', 'updated_at'])
            transaction.on_commit(lambda p_id=payment.id: notify_admin_direct_payment(p_id))
        return 'completed', 'پرداخت با موفقیت تأیید و تسویه شد.'
    except TorobPayTimeoutError as exc:
        return 'timeout', str(exc)
    except TorobPayError as exc:
        # در صورت بروز خطا در مرحله تسویه، یک بار دیگر وضعیت را استعلام می‌کنیم
        try:
            settled_status = service.get_status(payment.torob_payment_token)
            settled_state = str(settled_status.get('status') or '').upper()
            if settled_state == 'SETTLE':
                tx_id = str(settled_status.get('transactionId') or '')
                if not (
                    DirectPayment.objects.filter(torob_transaction_id=tx_id).exclude(pk=payment.pk).exists()
                    or Order.objects.filter(torob_transaction_id=tx_id).exists()
                ):
                    with transaction.atomic():
                        payment = DirectPayment.objects.select_for_update().get(pk=payment.pk)
                        if payment.status == DirectPayment.Status.COMPLETED:
                            return 'completed', 'پرداخت قبلاً تکمیل شده است.'
                        payment.status = DirectPayment.Status.COMPLETED
                        payment.torob_transaction_id = tx_id
                        payment.ref_id = tx_id
                        payment.paid_at = timezone.now()
                        payment.save(update_fields=['status', 'torob_transaction_id', 'ref_id', 'paid_at', 'updated_at'])
                        transaction.on_commit(lambda p_id=payment.id: notify_admin_direct_payment(p_id))
                    return 'completed', 'پرداخت با موفقیت تسویه و تأیید شد.'
            if settled_state in GATEWAY_TERMINAL_STATES:
                return 'terminal', f'وضعیت پرداخت در ترب‌پی: {settled_state}'
        except TorobPayTimeoutError:
            return 'timeout', str(exc)
        except Exception:
            pass
        return 'error', str(exc)


def verify_and_settle_direct_payment(payment):
    """
    استعلام وضعیت پرداخت مستقیم از ترب‌پی و تسویه در صورت لزوم.
    در صورت موفقیت (True, پیام) و در صورت عدم تأیید (False, پیام خطا) بازمی‌گرداند.
    همچنین از حملات Replay Attack و ثبت مجدد تراکنش‌های قبلی جلوگیری می‌کند.
    """
    outcome, message = _verify_and_settle_torobpay_direct_payment_detailed(payment)
    return outcome == 'completed', message


def reconcile_pending_direct_payment(
    payment,
    *,
    allow_pending_verify=True,
    expire_after_minutes=None,
):
    """Query gateway status for a pending DirectPayment and verify/settle or fail it."""
    if expire_after_minutes is None:
        expire_after_minutes = settings.PAYMENT_SESSION_EXPIRY_MINUTES
    if payment.status == DirectPayment.Status.COMPLETED:
        return 'completed', payment, 'پرداخت قبلاً ثبت و تأیید شده است.'
    if payment.status in (DirectPayment.Status.FAILED, DirectPayment.Status.CANCELLED):
        return 'failed', None, 'این تراکنش ناموفق یا لغو شده است.'

    is_expired = (
        expire_after_minutes is not None
        and timezone.now() - payment.created_at >= timedelta(minutes=expire_after_minutes)
    )

    if payment.payment_method == Order.PaymentMethod.SNAPPPAY and payment.snapppay_payment_token:
        service = SnappPayService()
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

        outcome, message, error_code = _verify_and_settle_snapppay_direct_payment_detailed(payment)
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

    if payment.payment_method == Order.PaymentMethod.TOROBPAY and payment.torob_payment_token:
        outcome, message = _verify_and_settle_torobpay_direct_payment_detailed(payment)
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


@csrf_exempt
@require_http_methods(['GET', 'POST'])
def direct_pay_callback_view(request):
    """دریافت نتیجه پرداخت مستقیم از درگاه سپ، ترب‌پی یا اسنپ‌پی به صورت اتمیک و امن"""
    callback_data = request.POST if request.method == 'POST' else request.GET
    res_num = (callback_data.get('ResNum') or '').strip()
    callback_transaction_id = (callback_data.get('transactionId') or '').strip()

    if callback_transaction_id:
        snapp_payment = DirectPayment.objects.filter(
            snapppay_transaction_id=callback_transaction_id,
            payment_method=Order.PaymentMethod.SNAPPPAY,
        ).first()
        if snapp_payment is not None:
            return _handle_snapppay_direct_pay_callback(request, snapp_payment, callback_data)

    tracking_number = callback_transaction_id or res_num
    if not tracking_number:
        logger.warning('Direct payment callback without tracking identifier.')
        return redirect('core:home')

    payment = DirectPayment.objects.filter(tracking_number=tracking_number).first()
    if payment is None:
        logger.warning('Direct payment not found for tracking: %s', tracking_number)
        return redirect('core:home')

    # Callbacks never authenticate a user or overwrite a single result token.
    # The read-only result page relies on a scoped, expiring PaymentResultGrant.

    # اگر قبلاً تکمیل شده باشد
    if payment.status == DirectPayment.Status.COMPLETED:
        return redirect('pay_result', tracking_number=payment.tracking_number)

    # بازگشت از درگاه ترب‌پی
    if payment.payment_method == Order.PaymentMethod.TOROBPAY:
        state = callback_data.get('state', '').strip().upper()
        amount = callback_data.get('amount', '').strip()
        try:
            amount_matches = int(amount) == int(payment.amount) * 10
        except (TypeError, ValueError):
            amount_matches = False

        if state != 'OK' or not amount_matches or not payment.torob_payment_token:
            payment.status = DirectPayment.Status.FAILED
            payment.save(update_fields=['status', 'updated_at'])
            return redirect('pay_result', tracking_number=payment.tracking_number)

        success, message = verify_and_settle_direct_payment(payment)
        if not success:
            logger.error('TorobPay direct payment verification failed for %s: %s', payment.tracking_number, message)
            # اگر پرداخت در ترب‌پی موفق بوده (state=OK) ولی به دلیل کندی شبکه استعلام انجام نشد،
            # وضعیت در انتظار (PENDING) می‌ماند تا امکان استعلام مجدد وجود داشته باشد
            payment.status = DirectPayment.Status.PENDING
            payment.save(update_fields=['status', 'updated_at'])

        return redirect('pay_result', tracking_number=payment.tracking_number)

    # بازگشت از درگاه سپ
    if payment.payment_method != Order.PaymentMethod.SEP:
        return redirect('core:home')

    state = callback_data.get('State', '').strip().upper()
    ref_num = callback_data.get('RefNum')
    callback_terminal = callback_data.get('TerminalId')

    if callback_terminal and str(callback_terminal) != str(settings.SEP_TERMINAL_ID):
        payment.status = DirectPayment.Status.FAILED
        payment.save(update_fields=['status', 'updated_at'])
        return redirect('pay_result', tracking_number=payment.tracking_number)

    if state != 'OK' or not ref_num:
        payment.status = DirectPayment.Status.FAILED
        payment.save(update_fields=['status', 'updated_at'])
        return redirect('pay_result', tracking_number=payment.tracking_number)

    sep_result = SepPaymentService().verify_payment(ref_num=ref_num, amount=payment.amount)
    if not sep_result.get('success'):
        payment.status = DirectPayment.Status.FAILED
        payment.save(update_fields=['status', 'updated_at'])
        return redirect('pay_result', tracking_number=payment.tracking_number)

    verified_ref_num = str(sep_result.get('payment_ref_num', ref_num))

    # جلوگیری از Replay Attack: این RefNum نباید برای پرداخت یا سفارش دیگری استفاده شده باشد
    if (
        DirectPayment.objects.filter(payment_ref_num=verified_ref_num).exclude(pk=payment.pk).exists()
        or Order.objects.filter(payment_ref_num=verified_ref_num).exists()
    ):
        logger.error('SEP RefNum %s has already been used for another payment/order!', verified_ref_num)
        payment.status = DirectPayment.Status.FAILED
        payment.save(update_fields=['status', 'updated_at'])
        return redirect('pay_result', tracking_number=payment.tracking_number)

    with transaction.atomic():
        payment = DirectPayment.objects.select_for_update().get(pk=payment.pk)
        if payment.status == DirectPayment.Status.COMPLETED:
            return redirect('pay_result', tracking_number=payment.tracking_number)

        payment.status = DirectPayment.Status.COMPLETED
        payment.ref_id = str(sep_result.get('ref_id', ref_num))
        payment.payment_ref_num = verified_ref_num
        payment.card_number = str(callback_data.get('CID') or '')
        payment.paid_at = timezone.now()
        payment.save(update_fields=['status', 'ref_id', 'payment_ref_num', 'card_number', 'paid_at', 'updated_at'])
        transaction.on_commit(lambda p_id=payment.id: notify_admin_direct_payment(p_id))

    return redirect('pay_result', tracking_number=payment.tracking_number)


def direct_pay_result_view(request, tracking_number):
    """نمایش نتیجه پرداخت مستقیم؛ مالک/کارکنان یا مجوز کوتاه‌عمر محدود"""
    payment = get_object_or_404(
        DirectPayment.objects.select_related('user'),
        tracking_number=tracking_number,
    )

    if not _user_can_view_payment(request.user, payment.user_id):
        grant = PaymentResultGrant.resolve(request, direct_payment=payment)
        if grant is None:
            if not request.user.is_authenticated:
                return _result_login_redirect(request)
            return redirect('core:home')
        return render(request, 'orders/pay_result_limited.html', {
            'limited_result': _limited_direct_payment_result(payment),
        })

    # اگر پرداخت ترب‌پی هنوز تکمیل نشده است، یک بار به صورت خودکار استعلام می‌گیریم
    if (
        payment.payment_method == Order.PaymentMethod.TOROBPAY
        and payment.status != DirectPayment.Status.COMPLETED
        and payment.torob_payment_token
    ):
        if payment.status == DirectPayment.Status.PENDING:
            reconcile_pending_direct_payment(
                payment,
                allow_pending_verify=True,
                expire_after_minutes=None,
            )
            payment.refresh_from_db()
        else:
            success, _ = verify_and_settle_direct_payment(payment)
            if success:
                payment.refresh_from_db()

    # اگر پرداخت اسنپ‌پی در وضعیت در انتظار است، یک بار به صورت خودکار استعلام می‌گیریم
    if (
        payment.payment_method == Order.PaymentMethod.SNAPPPAY
        and payment.status == DirectPayment.Status.PENDING
        and payment.snapppay_payment_token
    ):
        reconcile_pending_direct_payment(
            payment,
            allow_pending_verify=True,
            expire_after_minutes=None,
        )
        payment.refresh_from_db()

    return render(request, 'orders/pay_result.html', {
        'payment': payment,
        'success': payment.status == DirectPayment.Status.COMPLETED,
        'is_pending': payment.status == DirectPayment.Status.PENDING,
    })


@login_required
@require_POST
def retry_direct_pay_torobpay_view(request, tracking_number):
    """استعلام و بررسی مجدد پرداخت ترب‌پی در صورت بروز خطای تایم‌اوت یا کندی شبکه"""
    payment = get_object_or_404(DirectPayment, tracking_number=tracking_number)
    if not _user_can_view_payment(request.user, payment.user_id):
        return redirect('core:home')
    if payment.payment_method != Order.PaymentMethod.TOROBPAY or not payment.torob_payment_token:
        messages.error(request, 'این پرداخت مربوط به درگاه ترب‌پی نیست.')
        return redirect('pay_result', tracking_number=payment.tracking_number)

    if payment.status == DirectPayment.Status.COMPLETED:
        messages.info(request, 'این پرداخت قبلاً با موفقیت تأیید شده است.')
        return redirect('pay_result', tracking_number=payment.tracking_number)

    success, message = verify_and_settle_direct_payment(payment)
    if success:
        messages.success(request, 'پرداخت شما در ترب‌پی با موفقیت استعلام و تأیید شد.')
    else:
        messages.warning(request, f'استعلام پرداخت ترب‌پی با خطا مواجه شد: {message}')

    return redirect('pay_result', tracking_number=payment.tracking_number)


@login_required
@require_POST
def retry_direct_pay_snapppay_view(request, tracking_number):
    """استعلام و بررسی مجدد پرداخت اسنپ‌پی در صورت بروز خطای تایم‌اوت یا کندی شبکه"""
    payment = get_object_or_404(DirectPayment, tracking_number=tracking_number)
    if not _user_can_view_payment(request.user, payment.user_id):
        return redirect('core:home')

    if payment.payment_method != Order.PaymentMethod.SNAPPPAY or not payment.snapppay_payment_token:
        messages.error(request, 'این پرداخت مربوط به درگاه اسنپ‌پی نیست.')
        return redirect('pay_result', tracking_number=payment.tracking_number)

    if payment.status == DirectPayment.Status.COMPLETED:
        messages.info(request, 'این پرداخت قبلاً با موفقیت تأیید شده است.')
        return redirect('pay_result', tracking_number=payment.tracking_number)

    if payment.status != DirectPayment.Status.PENDING:
        messages.error(request, 'این تراکنش ناموفق یا لغو شده است و امکان استعلام مجدد برای آن وجود ندارد.')
        return redirect('pay_result', tracking_number=payment.tracking_number)

    outcome, _, message = reconcile_pending_direct_payment(
        payment,
        allow_pending_verify=True,
        expire_after_minutes=None,
    )
    if outcome == 'completed':
        messages.success(request, 'پرداخت شما در اسنپ‌پی با موفقیت استعلام و تأیید شد.')
    else:
        messages.warning(request, f'استعلام پرداخت اسنپ‌پی با خطا مواجه شد: {message}')

    return redirect('pay_result', tracking_number=payment.tracking_number)


