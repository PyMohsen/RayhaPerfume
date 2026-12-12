from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from django_ratelimit.decorators import ratelimit

from .backends import PhoneBackend
from .forms import (
    PhoneLoginForm,
    OTPVerifyForm,
    ProfileCompleteForm,
    ProfileUpdateForm,
    UserAddressForm,
    IRAN_PROVINCES_CITIES,
)
from .models import CustomUser, OTPCode, UserAddress
from apps.orders.eitaayar import notify_admin_new_user


def _safe_next_url(request, candidate):
    """Return a same-host redirect target or None for external/malformed values."""
    if not candidate or not isinstance(candidate, str):
        return None
    candidate = candidate.strip()
    if not candidate or '\x00' in candidate or '\r' in candidate or '\n' in candidate:
        return None
    # Browsers may interpret backslashes as path separators; reject them outright.
    if '\\' in candidate:
        return None
    if not url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return None
    return candidate


@ratelimit(key='ip', rate='10/m', method='POST', block=True)
def login_view(request):
    """صفحه ورود با شماره موبایل"""
    if request.user.is_authenticated:
        return redirect('core:home')

    if request.method == 'POST':
        form = PhoneLoginForm(request.POST)
        if form.is_valid():
            phone_number = form.cleaned_data['phone_number']

            # بررسی محدودیت ارسال OTP (حداقل ۶۰ ثانیه فاصله)
            recent_otp = OTPCode.objects.filter(
                phone_number=phone_number,
                is_used=False,
                created_at__gte=timezone.now() - timezone.timedelta(seconds=60)
            ).first()

            if recent_otp:
                messages.warning(request, 'لطفاً ۶۰ ثانیه صبر کنید و دوباره تلاش کنید.')
                return render(request, 'accounts/login.html', {'form': form})

            # ایجاد و ارسال OTP
            OTPCode.create_otp(phone_number)

            # ذخیره شماره در session
            request.session['otp_phone'] = phone_number

            # ذخیره آدرس بعدی در session (فقط مقصدهای امن و هم‌دامنه)
            next_param = request.GET.get('next')
            if next_param is not None:
                next_url = _safe_next_url(request, next_param)
                if next_url:
                    request.session['next'] = next_url
                else:
                    request.session.pop('next', None)
            # If the POST target does not carry ?next=, keep the value stored on GET.

            messages.success(request, f'کد تأیید به شماره {phone_number} ارسال شد.')
            return redirect('accounts:verify_otp')
    else:
        form = PhoneLoginForm()
        # در درخواست GET، اگر پارامتر next وجود داشت، در session ذخیره می‌کنیم
        next_url = _safe_next_url(request, request.GET.get('next'))
        if next_url:
            request.session['next'] = next_url
        else:
            # اگر پارامتر next وجود نداشت یا نامعتبر بود، next قبلی را پاک می‌کنیم
            request.session.pop('next', None)

    return render(request, 'accounts/login.html', {'form': form})


@ratelimit(key='ip', rate='5/m', method='POST', block=True)
def verify_otp_view(request):
    """صفحه تأیید کد OTP"""
    phone_number = request.session.get('otp_phone')
    if not phone_number:
        return redirect('accounts:login')

    if request.method == 'POST':
        form = OTPVerifyForm(request.POST)
        if form.is_valid():
            code = form.cleaned_data['code']

            # بررسی کد OTP
            otp = OTPCode.objects.filter(
                phone_number=phone_number,
                code=code,
                is_used=False,
            ).first()

            if otp and otp.is_valid:
                # علامت‌گذاری کد به عنوان استفاده شده
                otp.is_used = True
                otp.save()

                # بررسی وجود کاربر
                user, created = CustomUser.objects.get_or_create(
                    phone_number=phone_number
                )
                if created:
                    notify_admin_new_user(user.id)

                # ورود کاربر
                backend = PhoneBackend()
                user = backend.authenticate(request, phone_number=phone_number)
                if user:
                    login(request, user, backend='apps.accounts.backends.PhoneBackend')

                    # پاک کردن session
                    if 'otp_phone' in request.session:
                        del request.session['otp_phone']

                    if created or not user.full_name:
                        # کاربر جدید - تکمیل پروفایل
                        messages.success(request, 'خوش آمدید! لطفاً اطلاعات خود را تکمیل کنید.')
                        return redirect('accounts:complete_profile')
                    else:
                        messages.success(request, f'خوش آمدید {user.full_name}!')
                        # بازگشت به صفحه قبلی یا صفحه اصلی
                        next_url = _safe_next_url(request, request.session.pop('next', None))
                        return redirect(next_url or 'core:home')
            else:
                if otp and otp.is_expired:
                    messages.error(request, 'کد تأیید منقضی شده است. لطفاً دوباره تلاش کنید.')
                else:
                    messages.error(request, 'کد تأیید نامعتبر است.')
    else:
        form = OTPVerifyForm()

    return render(request, 'accounts/verify_otp.html', {
        'form': form,
        'phone_number': phone_number,
    })


@ratelimit(key='ip', rate='3/m', method='ALL', block=True)
def resend_otp_view(request):
    """ارسال مجدد کد OTP"""
    phone_number = request.session.get('otp_phone')
    if not phone_number:
        return redirect('accounts:login')

    # بررسی محدودیت زمانی
    recent_otp = OTPCode.objects.filter(
        phone_number=phone_number,
        is_used=False,
        created_at__gte=timezone.now() - timezone.timedelta(seconds=60)
    ).first()

    if recent_otp:
        messages.warning(request, 'لطفاً ۶۰ ثانیه صبر کنید.')
    else:
        OTPCode.create_otp(phone_number)
        messages.success(request, 'کد تأیید جدید ارسال شد.')

    return redirect('accounts:verify_otp')


@login_required
def complete_profile_view(request):
    """تکمیل پروفایل پس از ثبت‌نام"""
    if request.method == 'POST':
        form = ProfileCompleteForm(request.POST, instance=request.user)
        if form.is_valid():
            form.save()
            messages.success(request, 'اطلاعات شما با موفقیت ذخیره شد.')
            next_url = _safe_next_url(request, request.session.pop('next', None))
            return redirect(next_url or 'core:home')
    else:
        form = ProfileCompleteForm(instance=request.user)

    return render(request, 'accounts/complete_profile.html', {'form': form})


@login_required
def profile_view(request):
    """صفحه پروفایل کاربر"""
    return render(request, 'accounts/profile.html')


@login_required
def profile_update_view(request):
    """ویرایش پروفایل"""
    if request.method == 'POST':
        form = ProfileUpdateForm(
            request.POST,
            request.FILES,
            instance=request.user
        )
        if form.is_valid():
            form.save()
            messages.success(request, 'پروفایل شما به‌روزرسانی شد.')
            return redirect('accounts:profile')
    else:
        form = ProfileUpdateForm(instance=request.user)

    return render(request, 'accounts/profile_update.html', {'form': form})


@login_required
def address_list_view(request):
    """لیست آدرس‌های کاربر"""
    addresses = request.user.addresses.all()
    return render(request, 'accounts/address_list.html', {'addresses': addresses})


@login_required
def address_create_view(request):
    """افزودن آدرس جدید"""
    if request.method == 'POST':
        form = UserAddressForm(request.POST)
        if form.is_valid():
            address = form.save(commit=False)
            address.user = request.user
            address.save()
            messages.success(request, 'آدرس جدید اضافه شد.')
            return redirect('accounts:address_list')
    else:
        form = UserAddressForm()

    return render(request, 'accounts/address_form.html', {
        'form': form,
        'title': 'افزودن آدرس جدید',
        'address_cities': IRAN_PROVINCES_CITIES,
    })


@login_required
def address_update_view(request, pk):
    """ویرایش آدرس"""
    address = get_object_or_404(UserAddress, pk=pk, user=request.user)
    next_url = request.POST.get('next') if request.method == 'POST' else request.GET.get('next', '')

    if request.method == 'POST':
        form = UserAddressForm(request.POST, instance=address)
        if form.is_valid():
            form.save()
            messages.success(request, 'آدرس به‌روزرسانی شد.')
            if next_url and url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect('accounts:address_list')
    else:
        form = UserAddressForm(instance=address)

    return render(request, 'accounts/address_form.html', {
        'form': form,
        'title': 'ویرایش آدرس',
        'address_cities': IRAN_PROVINCES_CITIES,
        'next_url': next_url,
    })


@login_required
@require_POST
def address_delete_view(request, pk):
    """حذف آدرس"""
    address = get_object_or_404(UserAddress, pk=pk, user=request.user)
    address.delete()
    messages.success(request, 'آدرس حذف شد.')
    next_url = request.POST.get('next')
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect('accounts:address_list')


@login_required
def order_history_view(request):
    """تاریخچه سفارشات کاربر به همراه بررسی خودکار جلسات پرداخت معلق"""
    from datetime import timedelta
    from django.core.cache import cache
    from django.db.models import Q
    from django.utils import timezone
    from apps.orders.models import Order, PaymentSession
    from apps.orders.views import reconcile_pending_payment_session

    now = timezone.now()
    pending_candidates = list(
        PaymentSession.objects.filter(
            user=request.user,
            status=PaymentSession.Status.PENDING,
            created_at__gte=now - timedelta(hours=24),
        )
        .filter(
            Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
            | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
        )
        .order_by('-created_at')[:5]
    )

    recovered_orders = []
    for ps in pending_candidates:
        if ps.created_at <= now - timedelta(seconds=60):
            throttle_key = f'auto_status_chk:{ps.session_key}'
            if cache.add(throttle_key, '1', timeout=30):
                outcome, order, _ = reconcile_pending_payment_session(
                    ps,
                    allow_pending_verify=False,
                    expire_after_minutes=settings.PAYMENT_SESSION_EXPIRY_MINUTES,
                )
                if outcome == 'completed' and order:
                    recovered_orders.append(order.order_number)

    if recovered_orders:
        messages.success(
            request,
            f'پرداخت سفارش {", ".join(recovered_orders)} با موفقیت تأیید و ثبت شد.',
        )

    orders = request.user.orders.all().order_by('-created_at')
    pending_sessions = list(
        PaymentSession.objects.filter(
            user=request.user,
            status=PaymentSession.Status.PENDING,
            created_at__gte=now - timedelta(hours=24),
        )
        .filter(
            Q(payment_method=Order.PaymentMethod.SNAPPPAY, snapppay_payment_token__gt='')
            | Q(payment_method=Order.PaymentMethod.TOROBPAY, torob_payment_token__gt='')
        )
        .order_by('-created_at')[:5]
    )
    return render(request, 'accounts/order_history.html', {
        'orders': orders,
        'pending_sessions': pending_sessions,
    })


@require_POST
def logout_view(request):
    """خروج کاربر"""
    logout(request)
    messages.success(request, 'با موفقیت خارج شدید.')
    return redirect('core:home')
