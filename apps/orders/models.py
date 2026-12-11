import os
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.products.models import PerfumeVariant


def order_return_image_path(instance, filename):
    """
    مسیر ذخیره‌سازی امن تصویر مرجوعی با استفاده از شناسه سفارش و UUID یکتا.
    نام فایل ارسالی کاربر نادیده گرفته می‌شود تا از حملات نام فایل و Path Traversal جلوگیری شود.
    """
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ['.jpg', '.jpeg', '.png', '.webp']:
        ext = '.jpg'
    safe_name = f'{uuid.uuid4().hex}{ext}'
    order_num = getattr(instance, 'order_number', 'unknown') or 'unknown'
    return f'returns/{order_num}/{safe_name}'


class Order(models.Model):
    """مدل سفارش"""

    class PaymentMethod(models.TextChoices):
        SEP = 'sep', 'درگاه بانکی سپ'
        TOROBPAY = 'torobpay', 'ترب‌پی (پرداخت اعتباری)'
        SNAPPPAY = 'snapppay', 'اسنپ‌پی (پرداخت ۴ قسطه و اعتباری)'

    class Status(models.TextChoices):
        PROCESSING = 'processing', 'در حال پردازش'
        SHIPPED = 'shipped', 'ارسال شده'
        DELIVERED = 'delivered', 'تحویل داده شده'
        RETURN_REQUESTED = 'return_requested', 'درخواست مرجوع'
        CANCELLED = 'cancelled', 'لغو شده'
        REFUNDED = 'refunded', 'مرجوع شده'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='orders',
        verbose_name='کاربر'
    )
    order_number = models.CharField(
        max_length=20,
        unique=True,
        verbose_name='شماره سفارش'
    )

    # اطلاعات گیرنده
    full_name = models.CharField(max_length=150, verbose_name='نام گیرنده')
    phone_number = models.CharField(max_length=11, verbose_name='شماره تماس')
    province = models.CharField(max_length=100, verbose_name='استان')
    city = models.CharField(max_length=100, verbose_name='شهر')
    address = models.TextField(verbose_name='آدرس')
    postal_code = models.CharField(max_length=10, verbose_name='کد پستی')

    # مبالغ
    total_price = models.PositiveIntegerField(verbose_name='مبلغ کل')
    discount_amount = models.PositiveIntegerField(default=0, verbose_name='مبلغ تخفیف')
    coupon_discount = models.PositiveIntegerField(default=0, verbose_name='تخفیف کد تخفیف')
    shipping_cost = models.PositiveIntegerField(default=0, verbose_name='هزینه ارسال')
    final_price = models.PositiveIntegerField(verbose_name='مبلغ نهایی')

    # وضعیت
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PROCESSING,
        verbose_name='وضعیت'
    )

    payment_method = models.CharField(
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.SEP,
        verbose_name='روش پرداخت',
    )

    # اطلاعات پرداخت
    payment_token = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='توکن پرداخت سپ'
    )
    torob_payment_token = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='توکن پرداخت ترب‌پی',
    )
    torob_transaction_id = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='شناسه تراکنش ترب‌پی',
    )
    snapppay_payment_token = models.CharField(
        max_length=500,
        blank=True,
        verbose_name='توکن پرداخت اسنپ‌پی',
    )
    snapppay_transaction_id = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        unique=True,
        verbose_name='شناسه تراکنش اسنپ‌پی',
    )
    snapppay_cart_id = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='شناسه سبد اسنپ‌پی',
    )
    payment_ref_num = models.CharField(
        max_length=50,
        blank=True,
        null=True,
        unique=True,
        verbose_name='رسید دیجیتال SEP'
    )
    ref_id = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='شماره پیگیری'
    )
    paid_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='زمان پرداخت'
    )

    # کد تخفیف
    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='orders',
        verbose_name='کد تخفیف'
    )

    # کد پیگیری پستی
    tracking_code = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='کد پیگیری پستی'
    )

    note = models.TextField(blank=True, verbose_name='یادداشت مشتری')
    admin_note = models.TextField(blank=True, verbose_name='یادداشت ادمین')
    return_reason = models.TextField(blank=True, verbose_name='علت درخواست مرجوع')
    return_image = models.ImageField(
        upload_to=order_return_image_path,
        blank=True,
        null=True,
        verbose_name='تصویر مرجوعی'
    )
    return_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='زمان درخواست مرجوع'
    )
    pre_return_status = models.CharField(
        max_length=20,
        blank=True,
        verbose_name='وضعیت قبل از درخواست مرجوع'
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ثبت')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    class Meta:
        verbose_name = 'سفارش'
        verbose_name_plural = 'سفارشات'
        ordering = ['-created_at']

    def __str__(self):
        return f'سفارش {self.order_number}'

    def save(self, *args, **kwargs):
        if not self.order_number:
            self.order_number = self.generate_order_number()
        super().save(*args, **kwargs)

    @staticmethod
    def generate_order_number():
        """تولید شماره سفارش یکتا"""
        return f'RP-{uuid.uuid4().hex[:8].upper()}'

    @staticmethod
    def generate_snapppay_transaction_id():
        """تولید شناسه تراکنش یکتا مطابق الزامات اسنپ‌پی (۱۰ کاراکتر شامل حروف)"""
        return f'SP{uuid.uuid4().hex[:8].upper()}'

    @property
    def can_cancel(self):
        """آیا سفارش قابل لغو است (فقط قبل از ارسال)"""
        return self.status == self.Status.PROCESSING

    @property
    def can_return(self):
        """آیا سفارش قابل درخواست مرجوع است"""
        return self.status in [
            self.Status.PROCESSING,
            self.Status.SHIPPED,
            self.Status.DELIVERED,
        ]

    @property
    def can_cancel_return(self):
        """آیا کاربر می‌تواند درخواست مرجوعی را لغو کند"""
        return self.status == self.Status.RETURN_REQUESTED

    @property
    def status_display_class(self):
        """کلاس CSS مناسب وضعیت"""
        classes = {
            'processing': 'status-processing',
            'shipped': 'status-shipped',
            'delivered': 'status-delivered',
            'return_requested': 'status-return-requested',
            'cancelled': 'status-cancelled',
            'refunded': 'status-refunded',
        }
        return classes.get(self.status, '')


class OrderItem(models.Model):
    """آیتم‌های سفارش"""
    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='items',
        verbose_name='سفارش'
    )
    variant = models.ForeignKey(
        PerfumeVariant,
        on_delete=models.SET_NULL,
        null=True,
        verbose_name='واریانت'
    )
    # ذخیره اطلاعات در زمان خرید (برای حفظ تاریخچه)
    perfume_name = models.CharField(max_length=200, verbose_name='نام عطر')
    size = models.IntegerField(verbose_name='حجم (ml)')
    quantity = models.PositiveIntegerField(verbose_name='تعداد')
    price = models.PositiveIntegerField(verbose_name='قیمت واحد')
    discount_percent = models.PositiveIntegerField(
        default=0,
        verbose_name='درصد تخفیف'
    )

    class Meta:
        verbose_name = 'آیتم سفارش'
        verbose_name_plural = 'آیتم‌های سفارش'

    def __str__(self):
        return f'{self.perfume_name} ({self.size}ml) x{self.quantity}'

    @property
    def final_price(self):
        """قیمت نهایی آیتم"""
        if self.discount_percent > 0:
            discount = (self.price * self.discount_percent) // 100
            return (self.price - discount) * self.quantity
        return self.price * self.quantity

    @property
    def unit_final_price(self):
        """قیمت واحد نهایی"""
        if self.discount_percent > 0:
            discount = (self.price * self.discount_percent) // 100
            return self.price - discount
        return self.price


class CouponCode(models.Model):
    """کد تخفیف"""
    code = models.CharField(
        max_length=20,
        unique=True,
        verbose_name='کد تخفیف'
    )
    discount_percent = models.PositiveIntegerField(
        verbose_name='درصد تخفیف',
        help_text='عدد بین ۱ تا ۱۰۰'
    )
    max_discount = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='حداکثر مبلغ تخفیف (تومان)',
        help_text='حداکثر مبلغ تخفیف قابل اعمال. خالی = بدون محدودیت'
    )
    min_order_amount = models.PositiveIntegerField(
        default=0,
        verbose_name='حداقل مبلغ سفارش (تومان)'
    )
    usage_limit = models.PositiveIntegerField(
        default=1,
        verbose_name='محدودیت تعداد استفاده'
    )
    used_count = models.PositiveIntegerField(
        default=0,
        verbose_name='تعداد استفاده شده'
    )
    is_active = models.BooleanField(default=True, verbose_name='فعال')
    valid_from = models.DateTimeField(verbose_name='معتبر از')
    valid_to = models.DateTimeField(verbose_name='معتبر تا')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')

    class Meta:
        verbose_name = 'کد تخفیف'
        verbose_name_plural = 'کدهای تخفیف'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.code} ({self.discount_percent}%)'

    def save(self, *args, **kwargs):
        if self.code:
            self.code = self.code.upper()
        super().save(*args, **kwargs)

    @property
    def is_valid(self):
        """بررسی اعتبار کد"""
        now = timezone.now()
        return (
            self.is_active and
            self.valid_from <= now <= self.valid_to and
            self.used_count < self.usage_limit
        )

    def calculate_discount(self, total_amount):
        """محاسبه مبلغ تخفیف"""
        if not self.is_valid:
            return 0
        if total_amount < self.min_order_amount:
            return 0

        discount = (total_amount * self.discount_percent) // 100
        if self.max_discount:
            discount = min(discount, self.max_discount)
        return discount


class PaymentSession(models.Model):
    """جلسه پرداخت قبل از ثبت قطعی سفارش"""

    class Status(models.TextChoices):
        PENDING = 'pending', 'در انتظار پرداخت'
        COMPLETED = 'completed', 'تکمیل شده'
        FAILED = 'failed', 'ناموفق'

    session_key = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
        verbose_name='شناسه یکتای پرداخت'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='payment_sessions',
        verbose_name='کاربر'
    )
    payment_method = models.CharField(
        max_length=20,
        choices=Order.PaymentMethod.choices,
        default=Order.PaymentMethod.SEP,
        verbose_name='روش پرداخت'
    )
    address_data = models.JSONField(verbose_name='اطلاعات آدرس')
    items_data = models.JSONField(verbose_name='اقلام سبد خرید')

    total_price = models.PositiveIntegerField(verbose_name='مبلغ کل')
    discount_amount = models.PositiveIntegerField(default=0, verbose_name='مبلغ تخفیف')
    coupon_discount = models.PositiveIntegerField(default=0, verbose_name='تخفیف کد تخفیف')
    shipping_cost = models.PositiveIntegerField(default=0, verbose_name='هزینه ارسال')
    final_price = models.PositiveIntegerField(verbose_name='مبلغ نهایی')

    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_sessions',
        verbose_name='کد تخفیف'
    )
    note = models.TextField(blank=True, verbose_name='یادداشت مشتری')

    payment_token = models.CharField(max_length=200, blank=True, verbose_name='توکن سپ')
    torob_payment_token = models.CharField(max_length=200, blank=True, verbose_name='توکن ترب‌پی')
    snapppay_payment_token = models.CharField(max_length=500, blank=True, verbose_name='توکن اسنپ‌پی')
    snapppay_transaction_id = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        unique=True,
        verbose_name='شناسه تراکنش اسنپ‌پی',
    )

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        verbose_name='وضعیت'
    )
    order = models.OneToOneField(
        'Order',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='payment_session',
        verbose_name='سفارش ثبت شده'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    class Meta:
        verbose_name = 'جلسه پرداخت'
        verbose_name_plural = 'جلسات پرداخت'
        ordering = ['-created_at']

    def __str__(self):
        return f'پرداخت {self.session_key} ({self.get_status_display()})'

    @property
    def order_number(self):
        return self.session_key

    @property
    def full_name(self):
        return self.address_data.get('full_name', '')

    @property
    def phone_number(self):
        return self.address_data.get('phone_number', '')

    @property
    def province(self):
        return self.address_data.get('province', '')

    @property
    def city(self):
        return self.address_data.get('city', '')

    @property
    def address(self):
        return self.address_data.get('address', '')

    @property
    def postal_code(self):
        return self.address_data.get('postal_code', '')


class DirectPayment(models.Model):
    """مدل پرداخت مستقیم / آزاد"""

    class Status(models.TextChoices):
        PENDING = 'pending', 'در انتظار پرداخت'
        COMPLETED = 'completed', 'موفق'
        FAILED = 'failed', 'ناموفق'
        CANCELLED = 'cancelled', 'لغو شده'

    tracking_number = models.CharField(
        max_length=50,
        unique=True,
        db_index=True,
        verbose_name='شناسه پرداخت'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='direct_payments',
        verbose_name='کاربر'
    )
    amount = models.PositiveBigIntegerField(
        verbose_name='مبلغ (تومان)'
    )
    payment_method = models.CharField(
        max_length=20,
        choices=Order.PaymentMethod.choices,
        default=Order.PaymentMethod.SEP,
        verbose_name='روش پرداخت'
    )
    description = models.TextField(
        blank=True,
        verbose_name='توضیحات'
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        verbose_name='وضعیت'
    )

    # اطلاعات درگاه سپ (SEP)
    payment_token = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='توکن سپ'
    )
    payment_ref_num = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        verbose_name='رسید دیجیتال SEP'
    )
    ref_id = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='شماره پیگیری / RRN'
    )
    card_number = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='شماره کارت'
    )

    # اطلاعات درگاه ترب‌پی (TorobPay)
    torob_payment_token = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='توکن ترب‌پی'
    )
    torob_transaction_id = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='شناسه تراکنش ترب‌پی'
    )

    # اطلاعات درگاه اسنپ‌پی (SnappPay)
    snapppay_payment_token = models.CharField(
        max_length=500,
        blank=True,
        verbose_name='توکن اسنپ‌پی'
    )
    snapppay_transaction_id = models.CharField(
        max_length=100,
        blank=True,
        null=True,
        unique=True,
        verbose_name='شناسه تراکنش اسنپ‌پی'
    )

    paid_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='زمان پرداخت'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ثبت')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    class Meta:
        verbose_name = 'پرداخت مستقیم'
        verbose_name_plural = 'پرداخت‌های مستقیم'
        ordering = ['-created_at']

    def __str__(self):
        return f'پرداخت {self.tracking_number} ({self.amount:,} تومان)'

    def save(self, *args, **kwargs):
        if not self.tracking_number:
            self.tracking_number = self.generate_tracking_number()
        super().save(*args, **kwargs)

    @staticmethod
    def generate_tracking_number():
        """تولید شناسه پرداخت یکتا"""
        return f'PAY-{uuid.uuid4().hex[:8].upper()}'

    @staticmethod
    def generate_snapppay_transaction_id():
        """تولید شناسه تراکنش یکتا مطابق الزامات اسنپ‌پی (۱۰ کاراکتر شامل حروف)"""
        return f'SD{uuid.uuid4().hex[:8].upper()}'

    @property
    def order_number(self):
        """جهت سازگاری با قالب انتقال به درگاه"""
        return self.tracking_number

    @property
    def final_price(self):
        """جهت سازگاری با قالب انتقال به درگاه"""
        return self.amount


def payment_result_grant_expiry():
    minutes = getattr(settings, 'PAYMENT_RESULT_GRANT_TTL_MINUTES', 60)
    return timezone.now() + timedelta(minutes=minutes)


def generate_payment_result_grant_token():
    return secrets.token_urlsafe(32)


class PaymentResultGrant(models.Model):
    """
    A short-lived, single-target capability that allows an anonymous visitor to
    view a minimal payment result page.

    A grant is never an authentication credential: it cannot log a user in and
    it exposes only the payment status, reference, amount, method, and paid time.
    """

    token = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        default=generate_payment_result_grant_token,
        verbose_name='توکن دسترسی',
    )
    session = models.ForeignKey(
        'PaymentSession',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='result_grants',
        verbose_name='جلسه پرداخت',
    )
    direct_payment = models.ForeignKey(
        'DirectPayment',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='result_grants',
        verbose_name='پرداخت مستقیم',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    expires_at = models.DateTimeField(
        default=payment_result_grant_expiry,
        db_index=True,
        verbose_name='تاریخ انقضا',
    )
    revoked_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name='زمان ابطال',
    )

    class Meta:
        verbose_name = 'مجوز نمایش نتیجه پرداخت'
        verbose_name_plural = 'مجوزهای نمایش نتیجه پرداخت'
        ordering = ['-created_at']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(session__isnull=False, direct_payment__isnull=True)
                    | models.Q(session__isnull=True, direct_payment__isnull=False)
                ),
                name='prg_one_target',
            ),
        ]
        indexes = [
            models.Index(fields=['session', 'expires_at'], name='prg_session_exp_idx'),
            models.Index(fields=['direct_payment', 'expires_at'], name='prg_direct_exp_idx'),
        ]

    def __str__(self):
        return f'PaymentResultGrant #{self.pk}'

    @property
    def is_active(self):
        return self.revoked_at is None and self.expires_at > timezone.now()

    def revoke(self):
        if self.revoked_at is None:
            self.revoked_at = timezone.now()
            self.save(update_fields=['revoked_at'])

    @classmethod
    def issue_for_session(cls, session):
        return cls.objects.create(session=session)

    @classmethod
    def issue_for_direct_payment(cls, direct_payment):
        return cls.objects.create(direct_payment=direct_payment)

    @classmethod
    def resolve(cls, request, *, session=None, direct_payment=None):
        """
        Return an active grant matching exactly one target and one of the tokens
        held in the visitor's session.

        Grants are resolved exclusively from the server-side session. Query
        string tokens are intentionally not accepted: result URLs are never
        generated with a grant token, so accepting ``?grant=`` would only add a
        URL-based token leakage surface (browser history, logs, referrers).
        """
        if not getattr(settings, 'PAYMENT_RESULT_GRANT_ENABLED', True):
            return None
        if (session is None) == (direct_payment is None):
            return None

        tokens = request.session.get('payment_result_grants') or []
        if isinstance(tokens, str):
            tokens = [tokens]
        candidates = {str(token) for token in tokens if token}
        if not candidates:
            return None

        grants = cls.objects.filter(
            token__in=candidates,
            expires_at__gt=timezone.now(),
            revoked_at__isnull=True,
        )
        if session is not None:
            grants = grants.filter(session=session)
        else:
            grants = grants.filter(direct_payment=direct_payment)
        return grants.first()


