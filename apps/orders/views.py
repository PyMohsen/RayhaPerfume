import logging
import time
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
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
from .models import (
    Order,
    CouponCode,
    PaymentSession,
    DirectPayment,
    PaymentResultGrant,
)
from .forms import OrderReturnForm, DirectPaymentForm
from .sep import SepPaymentService
from .snapppay import SnappPayError, SnappPayService, SnappPayTerminalError, SnappPayTimeoutError
from .torobpay import TorobPayError, TorobPayService, TorobPayTerminalError, TorobPayTimeoutError
from .torob_tracking import get_torob_clid_from_request
from .postex import PostexTrackingService
from .eitaayar import (
    notify_admin_return_requested,
    notify_admin_return_cancelled,
    notify_admin_order_cancelled,
    notify_admin_direct_payment,
)
from .snapshot import build_canonical_snapshot_content, create_active_snapshot
from .finalization import (
    FinalizationConflict,
    FinalizationEvidenceError,
    VerifiedPaymentEvidence,
    finalize_verified_session_payment,
)
from .reconciliation import (
    LateCouponReservationPayment,
    reconcile_pending_direct_payment as reconcile_pending_direct_payment_service,
    reconcile_session as reconcile_pending_payment_session_service,
    verify_and_create_snapppay_order,
    verify_and_create_torobpay_order,
    verify_and_settle_direct_payment as verify_and_settle_direct_payment_service,
    verify_and_settle_snapppay_direct_payment as verify_and_settle_snapppay_direct_payment_service,
    verify_and_settle_snapppay_direct_payment_detailed,
    verify_and_settle_torobpay_direct_payment_detailed,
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
    """Only the fields an anonymous grant may reveal about a payment session."""
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        status = 'success'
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


def _payment_failure_redirect(payment_session):
    """Send users to the terminal failure page with the session identifier.

    If background reconciliation later finalizes a genuinely paid session, the
    failure page can redirect the visitor to the real success result.
    """
    query = urlencode({'session': payment_session.session_key})
    return redirect(f"{reverse('orders:payment_failure')}?{query}")

GATEWAY_TERMINAL_STATES = {'REVERT', 'CANCEL', 'CANCELED', 'FAILED', 'EXPIRED'}

def _callback_retry_delays():
    """Short backoff used only for transient provider failures during callbacks."""
    configured = getattr(settings, 'PAYMENT_CALLBACK_RETRY_DELAYS', (0.5, 1.0, 2.0))
    return tuple(float(delay) for delay in (configured or ()) if delay > 0)


def _is_retryable_provider_error(exc):
    """Only transient gateway errors are retried; terminal answers stay terminal."""
    if isinstance(exc, (TorobPayTerminalError, SnappPayTerminalError)):
        return False
    if isinstance(exc, (TorobPayTimeoutError, SnappPayTimeoutError)):
        return True
    if isinstance(exc, TorobPayError):
        return True
    if isinstance(exc, SnappPayError):
        return exc.status_code == 429 or exc.error_code == 1053
    return False


def _verify_with_callback_retries(operation):
    """Retry verified-payment finalization when the provider is temporarily unreachable."""
    delays = _callback_retry_delays()
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except Exception as exc:
            if attempt >= len(delays) or not _is_retryable_provider_error(exc):
                raise
            logger.warning(
                'Transient gateway error during callback (attempt %s/%s): %s',
                attempt + 1,
                len(delays) + 1,
                exc,
            )
            time.sleep(delays[attempt])
    raise RuntimeError('Unreachable callback retry state.')


def _verify_direct_payment_with_callback_retries(operation):
    """Retry a (outcome, message) direct-payment verifier on transient outcomes."""
    delays = _callback_retry_delays()
    result = None
    for attempt in range(len(delays) + 1):
        result = operation()
        outcome = result[0]
        if outcome in ('completed', 'terminal') or attempt >= len(delays):
            return result
        logger.warning(
            'Transient direct-payment verification outcome (attempt %s/%s): %s',
            attempt + 1,
            len(delays) + 1,
            result[1],
        )
        time.sleep(delays[attempt])
    return result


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


def _finalize_session_to_order(payment_session, *, order_fields, stock_error_cls=ValueError, verified_evidence=None):
    """Compat wrapper: finalize only with verified evidence + active snapshot."""
    if verified_evidence is None:
        raise FinalizationEvidenceError('Verified payment evidence is required for finalization.')
    return finalize_verified_session_payment(
        payment_session,
        evidence=verified_evidence,
        order_fields=order_fields,
        stock_error_cls=stock_error_cls,
    )


def _verify_and_create_snapppay_order(payment_session):
    """View-layer wrapper preserving the injectable provider service seam."""
    return verify_and_create_snapppay_order(
        payment_session, service_cls=SnappPayService
    )


def _verify_and_create_torobpay_order(payment_session):
    """View-layer wrapper preserving the injectable provider service seam."""
    return verify_and_create_torobpay_order(
        payment_session, service_cls=TorobPayService
    )


def reconcile_pending_payment_session(
    payment_session,
    *,
    allow_pending_verify=True,
    expire_after_minutes=None,
):
    """Query gateway status for a pending PaymentSession via the shared service.

    The tuple return shape is kept for the existing view/admin call sites.
    """
    result = reconcile_pending_payment_session_service(
        payment_session.pk,
        allow_pending_verify=allow_pending_verify,
        expire_after_minutes=expire_after_minutes,
        snapppay_service_cls=SnappPayService,
        torobpay_service_cls=TorobPayService,
    )
    if result.outcome == 'completed':
        return 'completed', result.order, result.message or '????? ????? ??? ??? ???.'
    if result.outcome == 'failed':
        return 'failed', None, result.message or '??? ?????? ?????? ??? ??? ???.'
    return 'pending', None, result.message or '?????? ?? ?????? ????? ????? ?? ??? ????? ???.'


def _resolve_checkout_coupon(request, subtotal):
    """Return (coupon, discount, removed_invalid_coupon) for the session coupon."""
    coupon_code = request.session.get('coupon_code')
    if not coupon_code:
        return None, 0, False

    try:
        coupon = CouponCode.objects.get(code__iexact=coupon_code)
    except CouponCode.DoesNotExist:
        request.session.pop('coupon_code', None)
        messages.warning(
            request,
            f'کد تخفیف {coupon_code} نامعتبر است و حذف شد. مبلغ بدون تخفیف محاسبه شد.',
        )
        return None, 0, True

    if (
        not coupon.is_valid
        or coupon.is_accounting_frozen
        or coupon.used_count + coupon.reserved_count >= coupon.usage_limit
    ):
        request.session.pop('coupon_code', None)
        messages.warning(
            request,
            f'کد تخفیف {coupon_code} به سقف استفاده رسیده، منقضی یا مسدود است و حذف شد. '
            'مبلغ بدون تخفیف محاسبه شد.',
        )
        return None, 0, True

    return coupon, coupon.calculate_discount(subtotal), False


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
    cart_totals = cart.get_totals(items)
    addresses = list(request.user.addresses.all())
    selected_address = addresses[0] if len(addresses) == 1 else None

    coupon, coupon_discount, _ = _resolve_checkout_coupon(
        request, cart_totals['total_price']
    )

    shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
    final_price = cart_totals['total_price'] - coupon_discount + shipping_cost
    snapppay_eligibility = SnappPayService().check_eligibility(final_price)
    return {
        'items': items,
        'addresses': addresses,
        'selected_address': selected_address,
        'address_form': address_form,
        'address_cities': IRAN_PROVINCES_CITIES,
        'note_value': request.POST.get('note', ''),
        'total_price': cart_totals['total_original_price'],
        'discount_amount': cart_totals['total_discount'],
        'subtotal': cart_totals['total_price'],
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

    total = cart.get_totals()['total_price']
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
        final_price = cart.get_totals()['total_price'] + shipping_cost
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

    # Retrieve or create the delivery address.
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

    # Check stock.
    items = cart.get_items()
    cart_totals = cart.get_totals(items)
    for item in items:
        if item['variant'].stock < item['quantity']:
            messages.error(
                request,
                f'موجودی {item["variant"].perfume.name} ({item["variant"].get_size_display()}) '
                f'کافی نیست. موجودی فعلی: {item["variant"].stock}'
            )
            return redirect('cart:detail')
    # Calculate amounts.

    total_price = cart_totals['total_original_price']
    discount_amount = cart_totals['total_discount']
    subtotal = cart_totals['total_price']

    # Discount code.
    coupon, coupon_discount, coupon_removed = _resolve_checkout_coupon(request, subtotal)
    if coupon_removed:
        return redirect('orders:checkout')

    shipping_cost = getattr(settings, 'SHIPPING_COST', 0)
    final_price = subtotal - coupon_discount + shipping_cost

    # Eligibility is checked again at order submission; never trust a stale UI choice.
    if payment_method == Order.PaymentMethod.TOROBPAY and not TorobPayService().is_eligible(final_price):
        messages.error(request, 'پرداخت اعتباری ترب‌پی برای این سفارش در دسترس نیست. روش دیگری انتخاب کنید.')
        return redirect('orders:checkout')

    if payment_method == Order.PaymentMethod.SNAPPPAY and not SnappPayService().is_eligible(final_price):
        messages.error(request, 'پرداخت اقساطی و اعتباری اسنپ‌پی برای این سفارش در دسترس نیست. روش دیگری انتخاب کنید.')
        return redirect('orders:checkout')

    # Build the payment session without creating an order yet.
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

    coupon_snapshot = None
    if coupon is not None:
        coupon_snapshot = {
            'coupon_id': coupon.pk,
            'code': coupon.code,
            'discount_percent': coupon.discount_percent,
        }

    snapshot_content = build_canonical_snapshot_content(
        payment_method=payment_method,
        address=address_data,
        items=items_data,
        total_price_toman=total_price,
        discount_amount_toman=discount_amount,
        coupon_discount_toman=coupon_discount,
        shipping_cost_toman=shipping_cost,
        final_price_toman=final_price,
        coupon=coupon_snapshot,
    )

    try:
        with transaction.atomic():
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
                torob_clid=get_torob_clid_from_request(request),
                snapppay_transaction_id=snapppay_tx_id,
                status=PaymentSession.Status.PENDING,
            )

            create_active_snapshot(payment_session, content=snapshot_content)

            if coupon is not None:
                from apps.orders.coupon_accounting import (
                    CouponAccountingConflict,
                    CouponAccountingMismatch,
                    create_checkout_reservation,
                )
                reservation_result = create_checkout_reservation(payment_session.pk, coupon.pk)
                if reservation_result.action not in ('reservation_created', 'reservation_already_exists'):
                    raise ValueError('Unexpected coupon reservation result.')
    except (CouponAccountingConflict, CouponAccountingMismatch, ValueError) as exc:
        logger.warning('Checkout session creation blocked: %s', exc)
        messages.error(request, str(exc) if str(exc) else 'خطا در ثبت سفارش. لطفاً دوباره تلاش کنید.')
        return redirect('orders:checkout')
    _remember_result_grant(request, PaymentResultGrant.issue_for_session(payment_session))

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

    # Handle an order already created for this payment, such as on a repeated callback.
    if payment_session.status == PaymentSession.Status.COMPLETED and payment_session.order:
        return redirect('orders:payment_result', order_number=payment_session.order.order_number)

    if payment_session.payment_method == Order.PaymentMethod.SNAPPPAY:
        if payment_session.status == PaymentSession.Status.FAILED:
            _restore_snapppay_cart(request, payment_session)
            return _payment_failure_redirect(payment_session)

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
            return _payment_failure_redirect(payment_session)

        def _complete_snapppay():
            return _verify_with_callback_retries(
                lambda: _verify_and_create_snapppay_order(payment_session)
            )

        try:
            order = _complete_snapppay()
        except LateCouponReservationPayment as exc:
            logger.warning('Late coupon reservation payment: %s', exc)
            return _payment_failure_redirect(payment_session)
        except (FinalizationConflict, FinalizationEvidenceError) as exc:
            logger.warning('SnappPay finalization blocked for session %s: %s', payment_session.session_key, exc)
            return _payment_failure_redirect(payment_session)
        except SnappPayTimeoutError as exc:
            logger.warning('SnappPay verification/settlement still unavailable for session %s: %s', payment_session.session_key, exc)
            _restore_snapppay_cart(request, payment_session)
            return _payment_failure_redirect(payment_session)
        except SnappPayTerminalError as exc:
            logger.error('SnappPay terminal failure for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            _restore_snapppay_cart(request, payment_session)
            return _payment_failure_redirect(payment_session)
        except SnappPayError as exc:
            if _is_retryable_provider_error(exc):
                logger.warning('SnappPay verification/settlement still unavailable for session %s: %s', payment_session.session_key, exc)
            else:
                logger.error('SnappPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
                payment_session.status = PaymentSession.Status.FAILED
                payment_session.save(update_fields=['status', 'updated_at'])
            _restore_snapppay_cart(request, payment_session)
            return _payment_failure_redirect(payment_session)
        except (DatabaseError, ValueError) as exc:
            logger.exception('SnappPay order creation failed for session %s: %s', payment_session.session_key, exc)
            _restore_snapppay_cart(request, payment_session)
            return _payment_failure_redirect(payment_session)

        try:
            Cart(request).clear()
            request.session.pop('coupon_code', None)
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
            return _payment_failure_redirect(payment_session)

        def _complete_torobpay():
            return _verify_with_callback_retries(
                lambda: _verify_and_create_torobpay_order(payment_session)
            )

        try:
            order = _complete_torobpay()
        except LateCouponReservationPayment as exc:
            logger.warning('Late coupon reservation payment: %s', exc)
            return _payment_failure_redirect(payment_session)
        except (FinalizationConflict, FinalizationEvidenceError) as exc:
            logger.warning('TorobPay finalization blocked for session %s: %s', payment_session.session_key, exc)
            return _payment_failure_redirect(payment_session)
        except TorobPayTerminalError as exc:
            logger.error('TorobPay terminal failure for session %s: %s', payment_session.session_key, exc)
            payment_session.status = PaymentSession.Status.FAILED
            payment_session.save(update_fields=['status', 'updated_at'])
            return _payment_failure_redirect(payment_session)
        except TorobPayError as exc:
            if _is_retryable_provider_error(exc):
                logger.warning('TorobPay verification/settlement still unavailable for session %s: %s', payment_session.session_key, exc)
            else:
                logger.error('TorobPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
                payment_session.status = PaymentSession.Status.FAILED
                payment_session.save(update_fields=['status', 'updated_at'])
            return _payment_failure_redirect(payment_session)
        except (DatabaseError, ValueError) as exc:
            logger.exception('TorobPay verification/settlement failed for session %s: %s', payment_session.session_key, exc)
            return _payment_failure_redirect(payment_session)

        try:
            Cart(request).clear()
            request.session.pop('coupon_code', None)
        except Exception:
            pass

        return redirect('orders:payment_result', order_number=order.order_number)

    if payment_session.payment_method != Order.PaymentMethod.SEP:
        return _payment_failure_redirect(payment_session)

    # Handle a cancellation or an error returned by SEP.
    if state != 'OK' or not ref_num:
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return _payment_failure_redirect(payment_session)

    callback_terminal = callback_data.get('TerminalId')
    if callback_terminal and str(callback_terminal) != str(settings.SEP_TERMINAL_ID):
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return _payment_failure_redirect(payment_session)

    result = SepPaymentService().verify_payment(ref_num=ref_num, amount=payment_session.final_price)
    if not result['success']:
        payment_session.status = PaymentSession.Status.FAILED
        payment_session.save(update_fields=['status', 'updated_at'])
        return _payment_failure_redirect(payment_session)

    try:
        verified_amount_rial = result.get('amount_rial')
        order = _finalize_session_to_order(
            payment_session,
            order_fields={
                'payment_method': Order.PaymentMethod.SEP,
                'payment_token': payment_session.payment_token,
                'payment_ref_num': result['payment_ref_num'],
                'ref_id': result['ref_id'],
            },
            stock_error_cls=ValueError,
            verified_evidence=VerifiedPaymentEvidence(
                provider='sep',
                provider_reference=str(result.get('payment_ref_num') or result.get('ref_id') or ref_num),
                amount_rial=verified_amount_rial,
            ),
        )
    except LateCouponReservationPayment as exc:
        logger.warning('Late coupon reservation payment: %s', exc)
        return _payment_failure_redirect(payment_session)
    except (FinalizationConflict, FinalizationEvidenceError) as exc:
        logger.warning('SEP finalization blocked for session %s: %s', payment_session.session_key, exc)
        return _payment_failure_redirect(payment_session)
    except IntegrityError:
        return _payment_failure_redirect(payment_session)
    except (DatabaseError, ValueError) as exc:
        logger.exception('Could not create order for session %s: %s', payment_session.session_key, exc)
        return _payment_failure_redirect(payment_session)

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
    """Terminal failure page. Users never see a pending/recheck state here."""
    session_key = (request.GET.get('session') or '').strip()
    if session_key:
        ps = PaymentSession.objects.select_related('order').filter(
            session_key=session_key,
        ).first()
        if ps is not None:
            can_view = _user_can_view_payment(request.user, ps.user_id)
            grant = (
                None
                if can_view
                else PaymentResultGrant.resolve(request, session=ps)
            )
            if (
                ps.status == PaymentSession.Status.COMPLETED
                and ps.order
                and (can_view or grant is not None)
            ):
                return redirect(
                    'orders:payment_result',
                    order_number=ps.order.order_number,
                )
            if not can_view and grant is not None:
                return render(request, 'orders/payment_result_limited.html', {
                    'limited_result': _limited_session_result(ps),
                })

    return render(request, 'orders/payment_result.html', {
        'order': None,
        'success': False,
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

            # Restore stock and coupon usage.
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

            # Delete the previous return image when a new one is submitted.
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

            # Remove the return image when the request is cancelled.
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

# ==============================================================================

# Direct payment (/pay).
def _check_snapppay_eligibility_response(request):
    """Parse amount query param and query SnappPay eligibility dynamically."""
    amount_raw = request.GET.get('amount', '')
    persian_arabic = {
        codepoint: str(digit)
        for start in (0x06F0, 0x0660)
        for digit, codepoint in enumerate(range(start, start + 10))
    }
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

            # SEP bank gateway.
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
    """Return ('completed'|'terminal'|'timeout'|'error', message, error_code)."""
    return verify_and_settle_snapppay_direct_payment_detailed(
        payment, service_cls=SnappPayService
    )


def verify_and_settle_snapppay_direct_payment(payment):
    """Thin view-layer wrapper around the shared DirectPayment service."""
    return verify_and_settle_snapppay_direct_payment_service(
        payment, service_cls=SnappPayService
    )


def _verify_and_settle_torobpay_direct_payment_detailed(payment):
    """Return ('completed'|'terminal'|'timeout'|'error', message)."""
    return verify_and_settle_torobpay_direct_payment_detailed(
        payment, service_cls=TorobPayService
    )


def verify_and_settle_direct_payment(payment):
    """Thin view-layer wrapper around the shared DirectPayment service."""
    return verify_and_settle_direct_payment_service(
        payment, service_cls=TorobPayService
    )


def reconcile_pending_direct_payment(
    payment,
    *,
    allow_pending_verify=True,
    expire_after_minutes=None,
):
    """Thin view-layer wrapper around the shared DirectPayment service."""
    return reconcile_pending_direct_payment_service(
        payment,
        allow_pending_verify=allow_pending_verify,
        expire_after_minutes=expire_after_minutes,
        snapppay_service_cls=SnappPayService,
        torobpay_service_cls=TorobPayService,
    )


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

    outcome, message, _ = _verify_direct_payment_with_callback_retries(
        lambda: _verify_and_settle_snapppay_direct_payment_detailed(payment)
    )
    if outcome != 'completed':
        logger.error(
            'SnappPay direct payment not completed for %s (%s): %s',
            payment.tracking_number,
            outcome,
            message,
        )
        if outcome == 'terminal':
            payment.status = DirectPayment.Status.FAILED
            payment.save(update_fields=['status', 'updated_at'])

    return redirect('pay_result', tracking_number=payment.tracking_number)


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

    # Handle payments that have already reached a terminal status.
    if payment.status in (
        DirectPayment.Status.COMPLETED,
        DirectPayment.Status.FAILED,
        DirectPayment.Status.CANCELLED,
    ):
        return redirect('pay_result', tracking_number=payment.tracking_number)

    # Return from the TorobPay gateway.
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

        outcome, message = _verify_direct_payment_with_callback_retries(
            lambda: _verify_and_settle_torobpay_direct_payment_detailed(payment)
        )
        if outcome != 'completed':
            logger.error(
                'TorobPay direct payment not completed for %s (%s): %s',
                payment.tracking_number,
                outcome,
                message,
            )
            if outcome == 'terminal':
                payment.status = DirectPayment.Status.FAILED
                payment.save(update_fields=['status', 'updated_at'])

        return redirect('pay_result', tracking_number=payment.tracking_number)

    # Return from the SEP gateway.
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

    # Reject a provider reference already attached to another payment or order.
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

    return render(request, 'orders/pay_result.html', {
        'payment': payment,
        'success': payment.status == DirectPayment.Status.COMPLETED,
    })
