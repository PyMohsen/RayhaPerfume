import os
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from apps.products.models import PerfumeVariant

class AppendOnlyQuerySet(models.QuerySet):
    """QuerySet for ledger rows that may only be inserted, never changed."""

    def update(self, *args, **kwargs):
        raise ValidationError('این ردیف‌ها فقط قابل درج هستند و تغییر نمی‌کنند.')

    def delete(self, *args, **kwargs):
        raise ValidationError('این ردیف‌ها فقط قابل درج هستند و حذف نمی‌شوند.')

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValidationError('این ردیف‌ها فقط قابل درج هستند و تغییر نمی‌کنند.')

    def bulk_create(self, objs, *args, **kwargs):
        # The manager override is not enough: objects.get_queryset().bulk_create()
        # and objects.filter(...).bulk_create() reach the queryset directly.
        raise ValidationError('از مسیر append() برای درج تک‌ردیفی استفاده کنید.')


class AppendOnlyManager(models.Manager.from_queryset(AppendOnlyQuerySet)):
    """Manager that blocks bulk mutation as well as queryset mutation."""

    def bulk_create(self, *args, **kwargs):
        raise ValidationError('از مسیر append() برای درج تک‌ردیفی استفاده کنید.')


class ImmutableSnapshotQuerySet(models.QuerySet):
    """CheckoutSnapshot content is immutable; only supersession may update keys."""

    def update(self, *args, **kwargs):
        raise ValidationError('محتوای اسنپ‌شات تغییرناپذیر است؛ از سرویس جانشینی استفاده کنید.')

    def delete(self, *args, **kwargs):
        raise ValidationError('اسنپ‌شات‌ها حذف نمی‌شوند.')

    def bulk_update(self, objs, fields, *args, **kwargs):
        raise ValidationError('محتوای اسنپ‌شات تغییرناپذیر است؛ از سرویس جانشینی استفاده کنید.')

    def bulk_create(self, objs, *args, **kwargs):
        # bulk_create skips save(), clean(), and active_session_key normalization.
        raise ValidationError(
            'ایجاد انبوه اسنپ‌شات مجاز نیست؛ از مسیر ایجاد معتبر استفاده کنید.'
        )


class CheckoutSnapshotManager(models.Manager.from_queryset(ImmutableSnapshotQuerySet)):
    pass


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

    class InventoryRestorationStatus(models.TextChoices):
        NONE = 'none', 'None'
        PENDING = 'pending', 'Pending'
        PARTIAL = 'partial', 'Partial'
        RESTORED = 'restored', 'Restored'
        NOT_REQUIRED = 'not_required', 'Not required'

    class RefundStatus(models.TextChoices):
        NONE = 'none', 'None'
        REQUESTED = 'requested', 'Requested'
        PARTIAL = 'partial', 'Partial'
        FULL = 'full', 'Full'
        REJECTED = 'rejected', 'Rejected'
        CONFLICT = 'conflict', 'Conflict'

    class CancelFlow(models.TextChoices):
        NONE = 'none', 'None'
        REQUESTED = 'requested', 'Requested'
        PROVIDER_PENDING = 'provider_pending', 'Provider pending'
        PROVIDER_CONFIRMED = 'provider_confirmed', 'Provider confirmed'
        PROVIDER_FAILED = 'provider_failed', 'Provider failed'
        LOCAL_FINALIZED = 'local_finalized', 'Local finalized'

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

    # Recipient information.
    full_name = models.CharField(max_length=150, verbose_name='نام گیرنده')
    phone_number = models.CharField(max_length=11, verbose_name='شماره تماس')
    province = models.CharField(max_length=100, verbose_name='استان')
    city = models.CharField(max_length=100, verbose_name='شهر')
    address = models.TextField(verbose_name='آدرس')
    postal_code = models.CharField(max_length=10, verbose_name='کد پستی')

    # Amounts.
    total_price = models.PositiveIntegerField(verbose_name='مبلغ کل')
    discount_amount = models.PositiveIntegerField(default=0, verbose_name='مبلغ تخفیف')
    coupon_discount = models.PositiveIntegerField(default=0, verbose_name='تخفیف کد تخفیف')
    shipping_cost = models.PositiveIntegerField(default=0, verbose_name='هزینه ارسال')
    final_price = models.PositiveIntegerField(verbose_name='مبلغ نهایی')

    # Status.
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

    # Payment information.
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

    # Discount code.
    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='orders',
        verbose_name='کد تخفیف'
    )

    # Postal tracking code.
    tracking_code = models.CharField(
        max_length=50,
        blank=True,
        verbose_name='کد پیگیری پستی'
    )

    torob_clid = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        verbose_name='شناسه کلیک ترب',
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

    # Accounting/fulfillment state added by the coupon/payment accounting design.
    inventory_restoration_status = models.CharField(
        max_length=24,
        choices=InventoryRestorationStatus.choices,
        default=InventoryRestorationStatus.NONE,
        editable=False,
        verbose_name='وضعیت بازگردانی موجودی',
    )
    refund_status = models.CharField(
        max_length=24,
        choices=RefundStatus.choices,
        default=RefundStatus.NONE,
        editable=False,
        verbose_name='وضعیت بازپرداخت',
    )
    finalized_snapshot = models.ForeignKey(
        'CheckoutSnapshot',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='finalized_orders',
        editable=False,
        verbose_name='اسنپ‌شات نهایی‌سازی',
    )
    cancellation_flow_status = models.CharField(
        max_length=24,
        choices=CancelFlow.choices,
        default=CancelFlow.NONE,
        editable=False,
        verbose_name='وضعیت جریان لغو',
    )
    cancellation_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name='زمان درخواست لغو',
    )
    cancellation_resolved_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name='زمان پایان جریان لغو',
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ثبت')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    class Meta:
        verbose_name = 'سفارش'
        verbose_name_plural = 'سفارشات'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'created_at'], name='idx_order_status_created'),
        ]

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

    # Store purchase details to preserve order history.
    perfume_name = models.CharField(max_length=200, verbose_name='نام عطر')
    size = models.IntegerField(verbose_name='حجم (ml)')
    quantity = models.PositiveIntegerField(verbose_name='تعداد')
    price = models.PositiveIntegerField(verbose_name='قیمت واحد')
    discount_percent = models.PositiveIntegerField(
        default=0,
        verbose_name='درصد تخفیف'
    )
    inspected_quantity = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name='تعداد بازرسی‌شده',
    )
    restored_quantity = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name='تعداد بازگردانده‌شده',
    )

    class Meta:
        verbose_name = 'آیتم سفارش'
        verbose_name_plural = 'آیتم‌های سفارش'
        constraints = [
            models.UniqueConstraint(
                fields=[
                    'order',
                    'variant',
                    'perfume_name',
                    'size',
                    'price',
                    'discount_percent',
                ],
                name='uq_orderitem_snapshot_line',
            ),
            models.CheckConstraint(
                condition=models.Q(restored_quantity__lte=models.F('inspected_quantity')),
                name='ck_orderitem_restored_lte_inspected',
            ),
            models.CheckConstraint(
                condition=models.Q(inspected_quantity__lte=models.F('quantity')),
                name='ck_orderitem_inspected_lte_quantity',
            ),
        ]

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
    reserved_count = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name='تعداد رزرو فعال',
    )
    legacy_unattributed_count = models.PositiveIntegerField(
        default=0,
        editable=False,
        verbose_name='مصرف تاریخی بدون انتساب',
    )
    legacy_baseline_established_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        verbose_name='زمان تثبیت مبنای legacy',
    )
    legacy_baseline_source = models.CharField(
        max_length=32,
        blank=True,
        editable=False,
        choices=[
            ('migration', 'Migration'),
            ('backfill', 'Backfill command'),
            ('admin_case', 'Admin-resolved case'),
        ],
    )
    is_accounting_frozen = models.BooleanField(
        default=False,
        editable=False,
        verbose_name='قفل حسابداری تخفیف',
    )
    frozen_reason = models.CharField(
        max_length=40,
        blank=True,
        editable=False,
        choices=[
            ('zero_limit', 'سقف استفاده صفر'),
            ('legacy_over_limit', 'مصرف تاریخی بیش از سقف'),
            ('counter_mismatch', 'عدم تطابق شمارنده‌ها'),
            ('manual', 'قفل دستی مبتنی بر پرونده'),
        ],
    )
    frozen_at = models.DateTimeField(null=True, blank=True, editable=False)

    # Controlled over-limit approval. Only a resolved usage_limit_override case
    # with resolution_action='approve_over_limit' may populate these fields.
    over_limit_approved_at = models.DateTimeField(null=True, blank=True, editable=False)
    over_limit_approved_limit = models.PositiveIntegerField(null=True, blank=True, editable=False)
    over_limit_reason = models.TextField(blank=True, editable=False)
    over_limit_approved_by = models.CharField(max_length=150, blank=True, editable=False)
    over_limit_case = models.ForeignKey(
        'CouponAccountingCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='over_limit_coupons',
        editable=False,
    )

    is_active = models.BooleanField(default=True, verbose_name='فعال')
    valid_from = models.DateTimeField(verbose_name='معتبر از')
    valid_to = models.DateTimeField(verbose_name='معتبر تا')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')

    class Meta:
        verbose_name = 'کد تخفیف'
        verbose_name_plural = 'کدهای تخفیف'
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['is_accounting_frozen', 'usage_limit'],
                name='idx_coupon_frozen_limit',
            ),
        ]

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
        return self.calculate_discount_for_subtotal(total_amount)

    def calculate_discount_for_subtotal(self, total_amount):
        """Apply the coupon terms to a subtotal without checking availability."""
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
        REVIEW = 'review', 'نیازمند بررسی'
        REVERSED = 'reversed', 'برگشت کامل تاییدشده'
        VOIDED = 'voided', 'باطل شده بدون تسویه'

    class CancelIntent(models.TextChoices):
        NONE = 'none', 'None'
        REQUESTED = 'requested', 'Requested'
        PROVIDER_PENDING = 'provider_pending', 'Provider pending'
        PROVIDER_CONFIRMED = 'provider_confirmed', 'Provider confirmed'
        PROVIDER_FAILED = 'provider_failed', 'Provider failed'
        LOCAL_FINALIZED = 'local_finalized', 'Local finalized'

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
    torob_clid = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        verbose_name='شناسه کلیک ترب',
    )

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

    review_reason = models.CharField(max_length=64, blank=True, editable=False)
    provider_verified_amount_rial = models.BigIntegerField(
        null=True,
        blank=True,
        editable=False,
    )
    provider_verified_reference = models.CharField(
        max_length=128,
        blank=True,
        editable=False,
    )
    provider_status_observed_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
    )
    finalized_at = models.DateTimeField(null=True, blank=True, editable=False)
    reversed_at = models.DateTimeField(null=True, blank=True, editable=False)
    voided_at = models.DateTimeField(null=True, blank=True, editable=False)

    cancel_intent_status = models.CharField(
        max_length=24,
        choices=CancelIntent.choices,
        default=CancelIntent.NONE,
        editable=False,
    )
    cancel_requested_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancel_resolved_at = models.DateTimeField(null=True, blank=True, editable=False)
    cancel_idempotency_key = models.CharField(
        max_length=96,
        null=True,
        blank=True,
        editable=False,
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    class Meta:
        verbose_name = 'جلسه پرداخت'
        verbose_name_plural = 'جلسات پرداخت'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['cancel_idempotency_key'],
                name='uq_ps_cancel_idempotency',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'created_at'], name='idx_ps_status_created'),
            models.Index(fields=['payment_method', 'status'], name='idx_ps_method_status'),
        ]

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

    # SEP payment gateway information.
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

    # TorobPay gateway information.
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

    # SnappPay gateway information.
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


def _with_required_update_fields(kwargs, *fields):
    update_fields = kwargs.get('update_fields')
    if update_fields is None:
        return kwargs
    augmented = set(update_fields)
    augmented.update(fields)
    kwargs['update_fields'] = augmented
    return kwargs


class CheckoutSnapshot(models.Model):
    """Immutable, hash-addressed record of the exact checkout that was priced."""

    class Status(models.TextChoices):
        ACTIVE = 'active', 'Active'
        SUPERSEDED = 'superseded', 'Superseded'
        INVALID = 'invalid', 'Invalid'

    class Source(models.TextChoices):
        CHECKOUT = 'checkout', 'Checkout'
        BACKFILL = 'backfill', 'Backfill'
        AUDIT = 'audit', 'Audit correction'

    session = models.ForeignKey(
        'PaymentSession',
        on_delete=models.PROTECT,
        related_name='checkout_snapshots',
    )
    version = models.PositiveIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.ACTIVE)
    source = models.CharField(max_length=16, choices=Source.choices)

    # Real field. Format: "session:<session_pk>". Set only on the active row.
    active_session_key = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        editable=False,
    )
    supersedes = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='superseded_by',
    )

    expected_amount_rial = models.BigIntegerField()
    currency = models.CharField(max_length=3, default='IRR')
    content = models.JSONField()
    content_hash = models.CharField(max_length=64)
    hash_version = models.PositiveSmallIntegerField(default=1)
    invalid_reason = models.CharField(max_length=200, blank=True)
    captured_at = models.DateTimeField(auto_now_add=True)

    objects = CheckoutSnapshotManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['session', 'version'], name='uq_snapshot_session_version'),
            models.UniqueConstraint(fields=['active_session_key'], name='uq_snapshot_active_session'),
            models.UniqueConstraint(fields=['supersedes'], name='uq_snapshot_supersedes'),
        ]
        indexes = [
            models.Index(fields=['session', 'status'], name='idx_snapshot_session_status'),
            models.Index(fields=['content_hash'], name='idx_snapshot_content_hash'),
            models.Index(fields=['status', 'captured_at'], name='idx_snapshot_status_captured'),
        ]

    def __str__(self):
        return f'CheckoutSnapshot session={self.session_id} v{self.version} ({self.status})'

    def clean(self):
        errors = {}
        if self.expected_amount_rial is None or self.expected_amount_rial <= 0:
            errors['expected_amount_rial'] = 'مبلغ مورد انتظار باید مثبت باشد.'
        elif self.expected_amount_rial % 10 != 0:
            errors['expected_amount_rial'] = 'مبلغ ریالی باید بر ۱۰ بخش‌پذیر باشد.'
        if self.currency != 'IRR':
            errors['currency'] = 'واحد پول باید IRR باشد.'
        if self.hash_version != 1:
            errors['hash_version'] = 'نسخه هش پشتیبانی نمی‌شود.'
        if self.content_hash and len(self.content_hash) != 64:
            errors['content_hash'] = 'هش محتوا باید ۶۴ کاراکتر باشد.'

        if self.content:
            try:
                from apps.orders.snapshot import (
                    compute_snapshot_hash,
                    validate_canonical_snapshot_content,
                )
                normalized = validate_canonical_snapshot_content(self.content)
                if self.expected_amount_rial != normalized['final_price_toman'] * 10:
                    errors['expected_amount_rial'] = (
                        'مبلغ ریالی باید ده برابر final_price_toman باشد.'
                    )
                if self.hash_version == 1:
                    actual_hash = compute_snapshot_hash(normalized)
                    if self.content_hash and actual_hash != self.content_hash:
                        errors['content_hash'] = 'هش با محتوای snapshot مطابقت ندارد.'
            except ValidationError as exc:
                if hasattr(exc, 'message_dict'):
                    errors.update(exc.message_dict)
                else:
                    errors['content'] = exc.messages

        if self.supersedes_id and self.supersedes_id == self.pk:
            errors['supersedes'] = 'اسنپ‌شات نمی‌تواند جانشین خودش باشد.'
        elif self.supersedes_id and self.session_id and self.supersedes.session_id != self.session_id:
            errors['supersedes'] = 'جانشین باید به همان جلسه تعلق داشته باشد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self._state.adding:
            self.active_session_key = (
                f'session:{self.session_id}' if self.status == self.Status.ACTIVE else None
            )
        else:
            allowed = {'status', 'active_session_key', 'invalid_reason'}
            update_fields = set(kwargs.get('update_fields') or [])
            if not update_fields or not update_fields.issubset(allowed):
                raise ValidationError('محتوای اسنپ‌شات تغییرناپذیر است.')
            desired_key = (
                f'session:{self.session_id}' if self.status == self.Status.ACTIVE else None
            )
            if desired_key != self.active_session_key:
                self.active_session_key = desired_key
                kwargs = _with_required_update_fields(kwargs, 'active_session_key')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('اسنپ‌شات‌ها حذف نمی‌شوند.')


class CouponReservationQuerySet(models.QuerySet):
    """QuerySet guards for accounting fields that require instance validation."""

    # These fields must not be changed through update()/bulk_update(); use save()
    # so authority keys, scope, and expiry rules are revalidated.
    INSTANCE_ONLY_UPDATE_FIELDS = frozenset({
        'session',
        'session_id',
        'order',
        'order_id',
        'coupon',
        'coupon_id',
        'origin',
        'supersedes',
        'supersedes_id',
        'recovery_case',
        'recovery_case_id',
        'is_accounting_authority',
        'accounting_session_key',
        'accounting_order_key',
        'expires_at',
        'grace_until',
    })

    def update(self, **kwargs):
        blocked = self.INSTANCE_ONLY_UPDATE_FIELDS.intersection(kwargs)
        if blocked:
            raise ValidationError(
                'این فیلدهای رزرو فقط از مسیر save() و با اعتبارسنجی مدل قابل تغییر هستند.'
            )
        return super().update(**kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        blocked = self.INSTANCE_ONLY_UPDATE_FIELDS.intersection(fields)
        if blocked:
            raise ValidationError(
                'این فیلدهای رزرو فقط از مسیر save() و با اعتبارسنجی مدل قابل تغییر هستند.'
            )
        return super().bulk_update(objs, fields, *args, **kwargs)

    def bulk_create(self, objs, *args, **kwargs):
        # bulk_create does not call save(); normalize and validate the authority
        # invariants explicitly so the queryset path cannot create broken rows.
        objs = list(objs)
        for obj in objs:
            obj._apply_authority_keys()
            obj.clean()
        return super().bulk_create(objs, *args, **kwargs)


class CouponReservationManager(models.Manager.from_queryset(CouponReservationQuerySet)):
    pass


class CouponReservation(models.Model):
    """Durable capacity claim for exactly one coupon use."""

    class Status(models.TextChoices):
        RESERVED = 'reserved', 'Reserved'
        CONSUMED = 'consumed', 'Consumed'
        RELEASED = 'released', 'Released'
        EXPIRED = 'expired', 'Expired'

    class Origin(models.TextChoices):
        CHECKOUT = 'checkout', 'Checkout'
        BACKFILL_SESSION = 'backfill_session', 'Backfilled pending session'
        LEGACY_ORDER = 'legacy_order', 'Reconstructed legacy order'
        CORRECTION = 'correction', 'Accounting correction'

    class ReleaseReason(models.TextChoices):
        SESSION_FAILED = 'session_failed', 'Session failed'
        SESSION_EXPIRED = 'session_expired', 'Session expired'
        STOCK_UNAVAILABLE = 'stock_unavailable', 'Stock unavailable'
        PAYMENT_REVIEW = 'payment_review', 'Payment review'
        CANCELLED_PRE_SHIPMENT = 'cancelled_pre_shipment', 'Cancelled pre-shipment'
        REFUND_FULL = 'refund_full', 'Full refund'
        ADMIN_CORRECTION = 'admin_correction', 'Admin correction'
        SUPERSEDED = 'superseded', 'Superseded'
        LEGACY_CLEANUP = 'legacy_cleanup', 'Legacy cleanup'

    session = models.ForeignKey(
        'PaymentSession',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_reservations',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_reservations',
    )
    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.PROTECT,
        related_name='coupon_reservations',
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RESERVED)
    origin = models.CharField(max_length=20, choices=Origin.choices)

    supersedes = models.ForeignKey(
        'self',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='successor',
    )
    recovery_case = models.ForeignKey(
        'CouponAccountingCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='recovered_reservation',
    )

    # Active-authority uniqueness keys. NULL means this row does not hold authority.
    accounting_session_key = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        editable=False,
    )
    accounting_order_key = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        editable=False,
    )
    is_accounting_authority = models.BooleanField(default=False, editable=False)

    counted_in_used_count = models.BooleanField(default=False, editable=False)
    counted_at = models.DateTimeField(null=True, blank=True, editable=False)
    uncounted_at = models.DateTimeField(null=True, blank=True, editable=False)

    reserved_at = models.DateTimeField(default=timezone.now, editable=False)
    expires_at = models.DateTimeField(null=True, blank=True, editable=False)
    grace_until = models.DateTimeField(null=True, blank=True, editable=False)
    consumed_at = models.DateTimeField(null=True, blank=True, editable=False)
    released_at = models.DateTimeField(null=True, blank=True, editable=False)
    expired_at = models.DateTimeField(null=True, blank=True, editable=False)
    release_reason = models.CharField(max_length=32, blank=True, choices=ReleaseReason.choices)
    notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = CouponReservationManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['accounting_session_key'], name='uq_coupon_res_session_key'),
            models.UniqueConstraint(fields=['accounting_order_key'], name='uq_coupon_res_order_key'),
            models.UniqueConstraint(fields=['supersedes'], name='uq_coupon_res_supersedes'),
            models.UniqueConstraint(fields=['recovery_case'], name='uq_coupon_res_recovery_case'),
        ]
        indexes = [
            models.Index(fields=['coupon', 'status'], name='idx_coupon_res_coupon_status'),
            models.Index(fields=['session', 'status'], name='idx_coupon_res_session_status'),
            models.Index(fields=['order', 'status'], name='idx_coupon_res_order_status'),
            models.Index(fields=['status', 'expires_at'], name='idx_coupon_res_status_expires'),
            models.Index(fields=['status', 'grace_until'], name='idx_coupon_res_status_grace'),
            models.Index(fields=['is_accounting_authority', 'status'], name='idx_coupon_res_authority'),
        ]

    def __str__(self):
        return f'CouponReservation #{self.pk} ({self.status})'

    def _apply_authority_keys(self):
        """Derive the deterministic authority keys from the current scope."""
        expected_session = f'session:{self.session_id}' if self.session_id else None
        expected_order = f'order:{self.order_id}' if self.order_id else None
        if self.is_accounting_authority:
            self.accounting_session_key = expected_session
            self.accounting_order_key = expected_order
        else:
            self.accounting_session_key = None
            self.accounting_order_key = None

    def _validate_authority_scope(self):
        if self.is_accounting_authority and not (self.session_id or self.order_id):
            raise ValidationError({
                'is_accounting_authority': 'رزرو دارای اختیار حسابداری باید به نشست یا سفارش متصل باشد.',
            })

    def _expiry_correction_is_authorized(self):
        """Only the dedicated audited correction service may change expiry fields.

        The service must load an open admin_correction case scoped to this exact
        reservation, perform its locking/audit work, then set the transient
        ``_expiry_correction_case`` attribute before calling ``save()``.
        """
        case = getattr(self, '_expiry_correction_case', None)
        if case is None or case.pk is None:
            return False
        return (
            case.case_type == CouponAccountingCase.CaseType.ADMIN_CORRECTION
            and case.status == CouponAccountingCase.Status.OPEN
            and case.coupon_id == self.coupon_id
            and case.subject_reservation_id == self.pk
            and self.status == self.Status.RESERVED
            and self.consumed_at is None
        )

    def _previous_guard_state(self):
        if self._state.adding or self.pk is None:
            return None
        return type(self).objects.filter(pk=self.pk).values(
            'session_id',
            'order_id',
            'coupon_id',
            'origin',
            'supersedes_id',
            'recovery_case_id',
            'expires_at',
            'grace_until',
        ).first()

    def _validate_previous_state(self, previous):
        if previous is None:
            return

        immutable_scope = ('session_id', 'coupon_id', 'origin', 'supersedes_id', 'recovery_case_id')
        for field in immutable_scope:
            if previous[field] != getattr(self, field):
                raise ValidationError({
                    field: 'دامنه و منشأ رزرو پس از ایجاد قابل تغییر نیست.',
                })

        # An order may be attached at consumption (NULL -> order), but an
        # existing order binding must never be reassigned.
        if previous['order_id'] is not None and previous['order_id'] != self.order_id:
            raise ValidationError({
                'order': 'اتصال سفارش رزرو پس از ایجاد قابل تغییر نیست.',
            })

        expiry_changed = (
            previous['expires_at'] != self.expires_at
            or previous['grace_until'] != self.grace_until
        )
        if expiry_changed and not self._expiry_correction_is_authorized():
            raise ValidationError({
                'expires_at': 'زمان انقضا و مهلت تنها از مسیر سرویس اصلاح ممیزی‌شده قابل تغییر است.',
            })

    def clean(self):
        errors = {}
        if self.supersedes_id and self.supersedes_id == self.pk:
            errors['supersedes'] = 'رزرو نمی‌تواند جانشین خودش باشد.'
        if self.origin in (self.Origin.CHECKOUT, self.Origin.BACKFILL_SESSION) and not self.session_id:
            errors['session'] = 'این منشأ رزرو نیازمند نشست پرداخت است.'
        if self.origin == self.Origin.LEGACY_ORDER and self.order_id is None:
            errors['order'] = 'رزرو legacy باید به سفارش متصل باشد.'
        if self.origin == self.Origin.CORRECTION and not (self.session_id or self.order_id):
            errors['origin'] = 'رزرو اصلاحی باید به نشست یا سفارش متصل باشد.'
        if self.status == self.Status.CONSUMED and self.consumed_at is None:
            errors['consumed_at'] = 'رزرو مصرف‌شده باید زمان مصرف داشته باشد.'
        if self.status == self.Status.RELEASED and self.released_at is None:
            errors['released_at'] = 'رزرو آزادشده باید زمان آزادسازی داشته باشد.'
        if self.status == self.Status.EXPIRED and self.expired_at is None:
            errors['expired_at'] = 'رزرو منقضی باید زمان انقضا داشته باشد.'

        expected_session = f'session:{self.session_id}' if self.session_id else None
        expected_order = f'order:{self.order_id}' if self.order_id else None
        if self.is_accounting_authority:
            if not (self.session_id or self.order_id):
                errors['is_accounting_authority'] = (
                    'رزرو دارای اختیار حسابداری باید به نشست یا سفارش متصل باشد.'
                )
            if self.accounting_session_key != expected_session:
                errors['accounting_session_key'] = 'کلید نشست با دامنه رزرو مطابقت ندارد.'
            if self.accounting_order_key != expected_order:
                errors['accounting_order_key'] = 'کلید سفارش با دامنه رزرو مطابقت ندارد.'
        elif self.accounting_session_key or self.accounting_order_key:
            errors['accounting_session_key'] = 'رزرو بدون اختیار حسابداری نباید کلید اختیار داشته باشد.'

        if self.counted_in_used_count and self.status != self.Status.CONSUMED:
            errors['counted_in_used_count'] = 'فقط رزرو مصرف‌شده می‌تواند در used_count شمرده شود.'

        if self.supersedes_id and not self.recovery_case_id:
            errors['recovery_case'] = 'رزرو جانشین نیازمند پرونده بازیابی است.'
        if self.recovery_case_id and not self.supersedes_id:
            errors['supersedes'] = 'پرونده بازیابی فقط برای رزرو جانشین معنا دارد.'
        if self.supersedes_id and self.supersedes_id != self.pk:
            old = self.supersedes
            if old.coupon_id != self.coupon_id:
                errors['supersedes'] = 'رزرو جانشین باید به همان کد تخفیف تعلق داشته باشد.'
            if old.status not in (self.Status.RELEASED, self.Status.EXPIRED):
                errors['supersedes'] = 'رزرو جانشین فقط از رزرو پایانی‌شده ساخته می‌شود.'
            if old.session_id and self.session_id != old.session_id:
                errors['session'] = 'دامنه نشست جانشین باید با رزرو قبلی یکسان باشد.'
            if old.order_id and self.order_id != old.order_id:
                errors['order'] = 'دامنه سفارش جانشین باید با رزرو قبلی یکسان باشد.'

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        previous = self._previous_guard_state()
        self._apply_authority_keys()
        self._validate_authority_scope()
        self._validate_previous_state(previous)
        kwargs = _with_required_update_fields(
            kwargs,
            'accounting_session_key',
            'accounting_order_key',
        )
        return super().save(*args, **kwargs)


class CouponAccountingCase(models.Model):
    """Exception case for coupon capacity, attribution, or recovery disputes."""

    class CaseType(models.TextChoices):
        LIMIT_CONFLICT = 'limit_conflict', 'Limit conflict'
        LEGACY_ZERO_LIMIT = 'legacy_zero_limit', 'Legacy zero limit'
        COUNTER_MISMATCH = 'counter_mismatch', 'Counter mismatch'
        SUCCESSOR_DISPUTE = 'successor_dispute', 'Successor dispute'
        RESERVATION_STATE_CONFLICT = 'reservation_state_conflict', 'Reservation state conflict'
        SNAPSHOT_COUPON_MISMATCH = 'snapshot_coupon_mismatch', 'Snapshot coupon mismatch'
        RELEASE_CONFLICT = 'release_conflict', 'Release conflict'
        REFUND_ACCOUNTING = 'refund_accounting', 'Refund accounting'
        ADMIN_CORRECTION = 'admin_correction', 'Admin correction'
        LEGACY_ORDER = 'legacy_order', 'Legacy order'
        USAGE_LIMIT_OVERRIDE = 'usage_limit_override', 'Usage limit override'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        RESOLVED = 'resolved', 'Resolved'

    class ResolutionAction(models.TextChoices):
        SUCCESSOR_CREATED = 'successor_created', 'Successor created'
        LIMIT_INCREASED = 'limit_increased', 'Limit increased'
        COUNTER_VERIFIED = 'counter_verified', 'Counter verified'
        LEGACY_FROZEN = 'legacy_frozen', 'Legacy coupon frozen'
        RESERVATION_RELEASED = 'reservation_released', 'Reservation released'
        APPROVE_OVER_LIMIT = 'approve_over_limit', 'Approve over limit'
        DOCUMENTED = 'documented', 'Documented only'
        ABANDONED = 'abandoned', 'Abandoned'

    session = models.ForeignKey(
        'PaymentSession',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_accounting_cases',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_accounting_cases',
    )
    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.PROTECT,
        related_name='coupon_accounting_cases',
    )
    subject_reservation = models.ForeignKey(
        'CouponReservation',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='accounting_cases',
    )

    case_type = models.CharField(max_length=40, choices=CaseType.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    # Unique only while open; NULL when resolved.
    open_case_key = models.CharField(max_length=128, null=True, blank=True)
    summary = models.CharField(max_length=255)
    details = models.JSONField(default=dict, blank=True)

    opened_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    opened_at = models.DateTimeField(auto_now_add=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolution_action = models.CharField(
        max_length=32,
        blank=True,
        choices=ResolutionAction.choices,
    )
    resolution_note = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['open_case_key'], name='uq_coupon_case_open_key'),
        ]
        indexes = [
            models.Index(fields=['coupon', 'status'], name='idx_coupon_case_coupon_status'),
            models.Index(fields=['session', 'status'], name='idx_coupon_case_session_status'),
            models.Index(fields=['order', 'status'], name='idx_coupon_case_order_status'),
            models.Index(fields=['case_type', 'status'], name='idx_coupon_case_type_status'),
        ]

    def __str__(self):
        return f'CouponAccountingCase #{self.pk} ({self.case_type}, {self.status})'

    def derive_open_case_key(self):
        coupon_id = self.coupon_id
        if not coupon_id:
            return None
        case_type = self.case_type
        if case_type == self.CaseType.LIMIT_CONFLICT and self.session_id:
            return f'coupon:{coupon_id}:session:{self.session_id}:limit_conflict'
        if case_type == self.CaseType.LEGACY_ZERO_LIMIT:
            return f'coupon:{coupon_id}:legacy_zero_limit'
        if case_type == self.CaseType.COUNTER_MISMATCH:
            return f'coupon:{coupon_id}:counter_mismatch'
        if case_type in {
            self.CaseType.SUCCESSOR_DISPUTE,
            self.CaseType.RESERVATION_STATE_CONFLICT,
            self.CaseType.RELEASE_CONFLICT,
        } and self.subject_reservation_id:
            return f'reservation:{self.subject_reservation_id}:{case_type}'
        if case_type == self.CaseType.SNAPSHOT_COUPON_MISMATCH and self.session_id:
            return f'coupon:{coupon_id}:session:{self.session_id}:snapshot_coupon_mismatch'
        if case_type == self.CaseType.REFUND_ACCOUNTING:
            if self.order_id:
                return f'order:{self.order_id}:refund_accounting'
            if self.session_id:
                return f'session:{self.session_id}:refund_accounting'
        if case_type == self.CaseType.ADMIN_CORRECTION:
            if self.subject_reservation_id:
                return f'coupon:{coupon_id}:reservation:{self.subject_reservation_id}:admin_correction'
            if self.order_id:
                return f'coupon:{coupon_id}:order:{self.order_id}:admin_correction'
            if self.session_id:
                return f'coupon:{coupon_id}:session:{self.session_id}:admin_correction'
        if case_type == self.CaseType.LEGACY_ORDER and self.order_id:
            return f'coupon:{coupon_id}:order:{self.order_id}:legacy_order'
        if case_type == self.CaseType.USAGE_LIMIT_OVERRIDE:
            return f'coupon:{coupon_id}:usage_limit_override'
        if case_type == self.CaseType.OTHER:
            scope_token = (self.details or {}).get('scope_token')
            if scope_token:
                return f'coupon:{coupon_id}:scope:{scope_token}:other'
        return None

    def clean(self):
        errors = {}
        if self.open_case_key and len(self.open_case_key) > 128:
            errors['open_case_key'] = 'کلید پرونده بیش از حد طولانی است.'
        if self.status == self.Status.OPEN:
            derived = self.derive_open_case_key()
            if derived is None:
                errors['open_case_key'] = 'کلید قطعی پرونده باز قابل محاسبه نیست.'
            elif self.open_case_key and self.open_case_key != derived:
                errors['open_case_key'] = 'کلید پرونده با دامنه آن مطابقت ندارد.'
        elif self.status == self.Status.RESOLVED and self.open_case_key:
            errors['open_case_key'] = 'پرونده حل‌شده نباید کلید باز داشته باشد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.status == self.Status.RESOLVED:
            self.open_case_key = None
        elif not self.open_case_key:
            derived = self.derive_open_case_key()
            if derived:
                self.open_case_key = derived
        kwargs = _with_required_update_fields(kwargs, 'open_case_key')
        return super().save(*args, **kwargs)


class CouponAccountingAuditLog(models.Model):
    """Append-only audit trail for coupon accounting changes."""

    class Event(models.TextChoices):
        RESERVATION_CREATED = 'reservation_created', 'Reservation created'
        RESERVATION_CONSUMED = 'reservation_consumed', 'Reservation consumed'
        RESERVATION_RELEASED = 'reservation_released', 'Reservation released'
        RESERVATION_EXPIRED = 'reservation_expired', 'Reservation expired'
        SUCCESSOR_CREATED = 'successor_created', 'Successor created'
        AUTHORITY_MOVED = 'authority_moved', 'Authority moved'
        LIMIT_INCREASED = 'limit_increased', 'Limit increased'
        COUPON_FROZEN = 'coupon_frozen', 'Coupon frozen'
        COUPON_UNFROZEN = 'coupon_unfrozen', 'Coupon unfrozen'
        COUNTER_REPAIR_RECORDED = 'counter_repair_recorded', 'Counter repair recorded'
        CASE_OPENED = 'case_opened', 'Case opened'
        CASE_RESOLVED = 'case_resolved', 'Case resolved'
        BACKFILL_RECORDED = 'backfill_recorded', 'Backfill recorded'
        OVER_LIMIT_APPROVED = 'over_limit_approved', 'Over-limit approved'

    class ActorType(models.TextChoices):
        SYSTEM = 'system', 'System'
        USER = 'user', 'User'
        ADMIN = 'admin', 'Admin'
        MANAGEMENT_COMMAND = 'management_command', 'Management command'
        MIGRATION = 'migration', 'Migration'

    coupon = models.ForeignKey(
        'CouponCode',
        on_delete=models.PROTECT,
        related_name='accounting_audit_logs',
    )
    session = models.ForeignKey(
        'PaymentSession',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_audit_logs',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='coupon_audit_logs',
    )
    reservation = models.ForeignKey(
        'CouponReservation',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='audit_logs',
    )
    case = models.ForeignKey(
        'CouponAccountingCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='audit_logs',
    )

    event = models.CharField(max_length=40, choices=Event.choices)
    actor_type = models.CharField(max_length=24, choices=ActorType.choices)
    actor_id = models.CharField(max_length=64, null=True, blank=True, editable=False)
    actor_label = models.CharField(max_length=150, blank=True)

    before_reserved_count = models.PositiveIntegerField(null=True, blank=True)
    after_reserved_count = models.PositiveIntegerField(null=True, blank=True)
    before_used_count = models.PositiveIntegerField(null=True, blank=True)
    after_used_count = models.PositiveIntegerField(null=True, blank=True)
    before_legacy_unattributed_count = models.PositiveIntegerField(null=True, blank=True)
    after_legacy_unattributed_count = models.PositiveIntegerField(null=True, blank=True)
    before_usage_limit = models.PositiveIntegerField(null=True, blank=True)
    after_usage_limit = models.PositiveIntegerField(null=True, blank=True)
    before_is_frozen = models.BooleanField(null=True, blank=True)
    after_is_frozen = models.BooleanField(null=True, blank=True)
    before_frozen_reason = models.CharField(max_length=40, blank=True)
    after_frozen_reason = models.CharField(max_length=40, blank=True)
    before_legacy_baseline_established_at = models.DateTimeField(null=True, blank=True)
    after_legacy_baseline_established_at = models.DateTimeField(null=True, blank=True)
    before_legacy_baseline_source = models.CharField(max_length=32, blank=True)
    after_legacy_baseline_source = models.CharField(max_length=32, blank=True)

    reason = models.TextField(blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AppendOnlyManager()

    class Meta:
        indexes = [
            models.Index(fields=['coupon', 'created_at'], name='idx_coupon_audit_coupon_cr'),
            models.Index(fields=['reservation', 'created_at'], name='idx_coupon_audit_res_created'),
            models.Index(fields=['session', 'created_at'], name='idx_coupon_audit_session_cr'),
            models.Index(fields=['event', 'created_at'], name='idx_coupon_audit_event_created'),
        ]

    def __str__(self):
        return f'CouponAccountingAuditLog #{self.pk} ({self.event})'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('این ردیف‌ها فقط قابل درج هستند و تغییر نمی‌کنند.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('این ردیف‌ها فقط قابل درج هستند و حذف نمی‌شوند.')

    @classmethod
    def append(cls, **kwargs):
        return cls.objects.create(**kwargs)


class PaymentReconciliationCase(models.Model):
    """Payment exception requiring evidence-based reconciliation."""

    class CaseType(models.TextChoices):
        AMOUNT_MISMATCH = 'amount_mismatch', 'Amount mismatch'
        PROVIDER_REFERENCE_CONFLICT = 'provider_reference_conflict', 'Provider reference conflict'
        PROVIDER_STATUS_CONFLICT = 'provider_status_conflict', 'Provider status conflict'
        STOCK_FINALIZE_CONFLICT = 'stock_finalize_conflict', 'Stock finalize conflict'
        PROVIDER_AMOUNT_UNAVAILABLE = 'provider_amount_unavailable', 'Provider amount unavailable'
        SNAPSHOT_INVALID = 'snapshot_invalid', 'Snapshot invalid'
        SNAPSHOT_INTEGRITY = 'snapshot_integrity', 'Snapshot integrity'
        REFUND_AMOUNT_CONFLICT = 'refund_amount_conflict', 'Refund amount conflict'
        REFUND_REFERENCE_CONFLICT = 'refund_reference_conflict', 'Refund reference conflict'
        REFUND_CAPACITY_CONFLICT = 'refund_capacity_conflict', 'Refund capacity conflict'
        PARTIAL_REFUND = 'partial_refund', 'Partial refund'
        NO_SETTLEMENT_VOID = 'no_settlement_void', 'No settlement void'
        LEGACY_UNVERIFIED = 'legacy_unverified', 'Legacy unverified'
        COUPON_SUCCESSOR_BLOCKED = 'coupon_successor_blocked', 'Coupon successor blocked'
        LATE_PAYMENT_AFTER_TERMINAL_RESERVATION = (
            'late_payment_after_terminal_reservation',
            'Late payment after terminal reservation',
        )
        PROVIDER_STATUS_UNAVAILABLE = (
            'provider_status_unavailable',
            'Provider status unavailable',
        )
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        OPEN = 'open', 'Open'
        RESOLVED = 'resolved', 'Resolved'

    session = models.ForeignKey(
        'PaymentSession',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='reconciliation_cases',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='reconciliation_cases',
    )
    coupon_reservation = models.ForeignKey(
        'CouponReservation',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='reconciliation_cases',
    )
    coupon_accounting_case = models.ForeignKey(
        'CouponAccountingCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='reconciliation_cases',
    )
    case_type = models.CharField(max_length=48, choices=CaseType.choices)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    open_case_key = models.CharField(max_length=140, null=True, blank=True)
    summary = models.CharField(max_length=255)
    details = models.JSONField(default=dict, blank=True)
    opened_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    resolution_action = models.CharField(max_length=48, blank=True)
    resolution_note = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['open_case_key'], name='uq_payrec_open_key'),
        ]
        indexes = [
            models.Index(fields=['session', 'status'], name='idx_payrec_session_status'),
            models.Index(fields=['order', 'status'], name='idx_payrec_order_status'),
            models.Index(fields=['case_type', 'status'], name='idx_payrec_type_status'),
        ]

    def __str__(self):
        return f'PaymentReconciliationCase #{self.pk} ({self.case_type}, {self.status})'

    def derive_open_case_key(self):
        case_type = self.case_type
        if case_type == self.CaseType.OTHER:
            scope_token = (self.details or {}).get('scope_token')
            if not scope_token:
                return None
            if self.session_id and self.order_id:
                return (
                    f'session:{self.session_id}|order:{self.order_id}:'
                    f'scope:{scope_token}:other'
                )
            if self.session_id:
                return f'session:{self.session_id}:scope:{scope_token}:other'
            if self.order_id:
                return f'order:{self.order_id}:scope:{scope_token}:other'
            return None
        refund_id = (self.details or {}).get('refund_id')
        if refund_id:
            return f'refund:{refund_id}:{case_type}'
        if self.session_id:
            return f'session:{self.session_id}:{case_type}'
        if self.order_id:
            return f'order:{self.order_id}:{case_type}'
        return None

    def clean(self):
        errors = {}
        if self.open_case_key and len(self.open_case_key) > 140:
            errors['open_case_key'] = 'کلید پرونده بیش از حد طولانی است.'
        if self.status == self.Status.OPEN:
            derived = self.derive_open_case_key()
            if derived is None:
                errors['open_case_key'] = 'کلید قطعی پرونده باز قابل محاسبه نیست.'
            elif self.open_case_key and self.open_case_key != derived:
                errors['open_case_key'] = 'کلید پرونده با دامنه آن مطابقت ندارد.'
        elif self.status == self.Status.RESOLVED and self.open_case_key:
            errors['open_case_key'] = 'پرونده حل‌شده نباید کلید باز داشته باشد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.status == self.Status.RESOLVED:
            self.open_case_key = None
        elif not self.open_case_key:
            derived = self.derive_open_case_key()
            if derived:
                self.open_case_key = derived
        kwargs = _with_required_update_fields(kwargs, 'open_case_key')
        return super().save(*args, **kwargs)


class FinancialEvidence(models.Model):
    """Immutable normalized evidence supplied by a provider or an operator."""

    class Kind(models.TextChoices):
        PROVIDER_STATUS = 'provider_status', 'Provider status'
        PROVIDER_VERIFY = 'provider_verify', 'Provider verification'
        PROVIDER_STATEMENT = 'provider_statement', 'Provider statement'
        REFUND_REQUEST = 'refund_request', 'Refund request'
        REFUND_CONFIRMATION = 'refund_confirmation', 'Refund confirmation'
        VOID_CONFIRMATION = 'void_confirmation', 'Void confirmation'
        ADMIN_NOTE = 'admin_note', 'Admin note'

    session = models.ForeignKey(
        'PaymentSession',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='financial_evidence',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='financial_evidence',
    )
    reconciliation_case = models.ForeignKey(
        'PaymentReconciliationCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='evidence',
    )
    kind = models.CharField(max_length=32, choices=Kind.choices)
    provider = models.CharField(max_length=20, blank=True)
    provider_reference = models.CharField(max_length=128, blank=True)
    amount_rial = models.BigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=3, default='IRR')
    payload_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)
    observed_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    actor_label = models.CharField(max_length=150, blank=True)

    objects = AppendOnlyManager()

    class Meta:
        indexes = [
            models.Index(fields=['session', 'kind', 'created_at'], name='idx_fe_session_kind'),
            models.Index(fields=['reconciliation_case', 'kind'], name='idx_fe_case_kind'),
            models.Index(fields=['payload_hash'], name='idx_fe_payload_hash'),
        ]

    def __str__(self):
        return f'FinancialEvidence #{self.pk} ({self.kind})'

    def clean(self):
        errors = {}
        if self.currency != 'IRR':
            errors['currency'] = 'واحد پول باید IRR باشد.'
        if self.amount_rial is not None and self.amount_rial <= 0:
            errors['amount_rial'] = 'مبلغ شاهد باید مثبت باشد.'
        if len(self.payload_hash or '') != 64:
            errors['payload_hash'] = 'هش شاهد باید ۶۴ کاراکتر باشد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('شواهد مالی فقط قابل درج هستند و تغییر نمی‌کنند.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('شواهد مالی فقط قابل درج هستند و حذف نمی‌شوند.')

    @classmethod
    def append(cls, **kwargs):
        return cls.objects.create(**kwargs)


class PaymentRefund(models.Model):
    """Idempotent, capacity-bounded refund request and confirmation ledger."""

    class Status(models.TextChoices):
        REQUESTED = 'requested', 'Requested'
        CONFIRMED = 'confirmed', 'Confirmed'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'
        CONFLICT = 'conflict', 'Conflict'

    TERMINAL_STATUSES = frozenset({Status.CONFIRMED, Status.REJECTED, Status.CANCELLED})

    session = models.ForeignKey(
        'PaymentSession',
        on_delete=models.PROTECT,
        related_name='refunds',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='refunds',
    )
    resolution_case = models.ForeignKey(
        'PaymentReconciliationCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='refunds',
    )
    related_case = models.ForeignKey(
        'PaymentReconciliationCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='related_refunds',
    )

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REQUESTED)
    requested_amount_rial = models.BigIntegerField()
    confirmed_amount_rial = models.BigIntegerField(null=True, blank=True)
    currency = models.CharField(max_length=3, default='IRR')

    provider = models.CharField(max_length=20)
    provider_request_reference = models.CharField(max_length=128)
    provider_confirmation_reference = models.CharField(
        max_length=128,
        null=True,
        blank=True,
    )

    semantic_request_identity_hash = models.CharField(max_length=64, editable=False)
    semantic_request_identity_payload = models.JSONField(default=dict, editable=False)
    caller_idempotency_key = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        editable=False,
    )

    # Active uniqueness keys. NULL means the row no longer blocks a new request.
    active_refund_key = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        editable=False,
    )
    active_caller_key = models.CharField(
        max_length=128,
        null=True,
        blank=True,
        editable=False,
    )

    aggregate_applied_at = models.DateTimeField(null=True, blank=True, editable=False)
    aggregate_applied_amount_rial = models.BigIntegerField(
        null=True,
        blank=True,
        editable=False,
    )

    evidence = models.OneToOneField(
        'FinancialEvidence',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='refund_record',
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(order__isnull=False, resolution_case__isnull=True)
                    | models.Q(order__isnull=True, resolution_case__isnull=False)
                ),
                name='ck_refund_one_owner',
            ),
            models.CheckConstraint(
                condition=models.Q(requested_amount_rial__gt=0),
                name='ck_refund_requested_positive',
            ),
            models.UniqueConstraint(
                fields=['session', 'active_refund_key'],
                name='uq_refund_active_identity',
            ),
            models.UniqueConstraint(
                fields=['session', 'active_caller_key'],
                name='uq_refund_active_caller',
            ),
            models.UniqueConstraint(
                fields=['provider', 'provider_request_reference'],
                name='uq_refund_provider_request',
            ),
            models.UniqueConstraint(
                fields=['provider', 'provider_confirmation_reference'],
                name='uq_refund_provider_confirm',
            ),
        ]
        indexes = [
            models.Index(fields=['session', 'status'], name='idx_refund_session_status'),
            models.Index(fields=['order', 'status'], name='idx_refund_order_status'),
            models.Index(fields=['resolution_case', 'status'], name='idx_refund_case_status'),
        ]

    def __str__(self):
        return f'PaymentRefund #{self.pk} ({self.status})'

    def clean(self):
        errors = {}
        if (self.order_id is None) == (self.resolution_case_id is None):
            errors['order'] = 'بازپرداخت باید دقیقاً یک مالک داشته باشد.'
        if self.requested_amount_rial is None or self.requested_amount_rial <= 0:
            errors['requested_amount_rial'] = 'مبلغ درخواستی باید مثبت باشد.'
        if self.currency != 'IRR':
            errors['currency'] = 'واحد پول باید IRR باشد.'
        if self.order_id and self.session_id:
            linked_session = getattr(self.order, 'payment_session', None)
            if linked_session is None or linked_session.pk != self.session_id:
                errors['order'] = 'سفارش به این جلسه پرداخت تعلق ندارد.'
        if (
            self.resolution_case_id
            and self.session_id
            and self.resolution_case.session_id != self.session_id
        ):
            errors['resolution_case'] = 'پرونده به این جلسه پرداخت تعلق ندارد.'
        if self.session_id and self.provider and self.provider != self.session.payment_method:
            errors['provider'] = 'درگاه با جلسه پرداخت مطابقت ندارد.'
        if self.status in self.TERMINAL_STATUSES:
            if self.active_refund_key or self.active_caller_key:
                errors['active_refund_key'] = 'کلیدهای فعال باید در وضعیت نهایی پاک شوند.'
        elif not self.active_refund_key:
            errors['active_refund_key'] = 'درخواست فعال باید کلید شناسه داشته باشد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.provider_confirmation_reference:
            self.provider_confirmation_reference = None
        if self.status in self.TERMINAL_STATUSES:
            self.active_refund_key = None
            self.active_caller_key = None
        else:
            if not self.active_refund_key and self.semantic_request_identity_hash:
                self.active_refund_key = self.semantic_request_identity_hash
            if self.caller_idempotency_key:
                self.active_caller_key = self.caller_idempotency_key
            else:
                self.active_caller_key = None
        kwargs = _with_required_update_fields(
            kwargs,
            'provider_confirmation_reference',
            'active_refund_key',
            'active_caller_key',
        )
        return super().save(*args, **kwargs)


class PaymentVoid(models.Model):
    """Evidence-backed confirmation that a payment never settled."""

    class Status(models.TextChoices):
        REQUESTED = 'requested', 'Requested'
        CONFIRMED = 'confirmed', 'Confirmed'
        REJECTED = 'rejected', 'Rejected'

    session = models.OneToOneField(
        'PaymentSession',
        on_delete=models.PROTECT,
        related_name='void_record',
    )
    order = models.ForeignKey(
        'Order',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='void_records',
        editable=False,
    )
    case = models.ForeignKey(
        'PaymentReconciliationCase',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='voids',
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REQUESTED)
    provider = models.CharField(max_length=20)
    provider_void_reference = models.CharField(max_length=128)
    evidence = models.OneToOneField(
        'FinancialEvidence',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='void_record',
    )
    requested_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['provider', 'provider_void_reference'],
                name='uq_void_provider_ref',
            ),
            models.CheckConstraint(
                condition=models.Q(order__isnull=True),
                name='ck_void_order_null',
            ),
        ]

    def __str__(self):
        return f'PaymentVoid #{self.pk} ({self.status})'

    def clean(self):
        errors = {}
        if self.order_id is not None:
            errors['order'] = 'باطل‌سازی نباید به سفارش متصل باشد.'
        if self.case_id and self.session_id and self.case.session_id != self.session_id:
            errors['case'] = 'پرونده به این جلسه پرداخت تعلق ندارد.'
        if self.session_id and self.provider and self.provider != self.session.payment_method:
            errors['provider'] = 'درگاه با جلسه پرداخت مطابقت ندارد.'
        if errors:
            raise ValidationError(errors)


class ReturnInspection(models.Model):
    """Post-return inspection decision for an order."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        PARTIAL = 'partial', 'Partial'

    order = models.OneToOneField(
        'Order',
        on_delete=models.PROTECT,
        related_name='return_inspection',
    )
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    inspected_at = models.DateTimeField(null=True, blank=True)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )
    notes = models.TextField(blank=True)

    def __str__(self):
        return f'ReturnInspection order={self.order_id} ({self.status})'


class ReturnInspectionEvidence(models.Model):
    """Append-only evidence attached to a return inspection."""

    inspection = models.ForeignKey(
        'ReturnInspection',
        on_delete=models.PROTECT,
        related_name='evidence_rows',
    )
    kind = models.CharField(max_length=32)
    payload_hash = models.CharField(max_length=64)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='+',
    )

    objects = AppendOnlyManager()

    class Meta:
        indexes = [
            models.Index(fields=['inspection', 'created_at'], name='idx_rie_inspection'),
        ]

    def __str__(self):
        return f'ReturnInspectionEvidence #{self.pk} ({self.kind})'

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('شواهد بازرسی فقط قابل درج هستند و تغییر نمی‌کنند.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('شواهد بازرسی فقط قابل درج هستند و حذف نمی‌شوند.')

    @classmethod
    def append(cls, **kwargs):
        return cls.objects.create(**kwargs)


class InventoryRestorationRecord(models.Model):
    """Idempotent ledger of inventory restoration movements."""

    class Action(models.TextChoices):
        RESTORE = 'restore', 'Restore'
        REVERSE = 'reverse', 'Reverse'

    order = models.ForeignKey(
        'Order',
        on_delete=models.PROTECT,
        related_name='inventory_restorations',
    )
    order_item = models.ForeignKey(
        'OrderItem',
        on_delete=models.PROTECT,
        related_name='inventory_restorations',
    )
    variant = models.ForeignKey(
        'products.PerfumeVariant',
        on_delete=models.PROTECT,
        related_name='inventory_restorations',
    )
    inspection = models.ForeignKey(
        'ReturnInspection',
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name='restorations',
    )
    action = models.CharField(max_length=16, choices=Action.choices)
    quantity = models.PositiveIntegerField()
    idempotency_key = models.CharField(max_length=96, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    actor_label = models.CharField(max_length=150, blank=True)

    objects = AppendOnlyManager()

    class Meta:
        indexes = [
            models.Index(fields=['order', 'created_at'], name='idx_ir_order_created'),
        ]

    def __str__(self):
        return f'InventoryRestorationRecord #{self.pk} ({self.action} {self.quantity})'

    def clean(self):
        errors = {}
        if self.quantity is None or self.quantity <= 0:
            errors['quantity'] = 'تعداد باید مثبت باشد.'
        if self.order_item_id and self.order_id:
            if self.order_item.order_id != self.order_id:
                errors['order_item'] = 'آیتم به این سفارش تعلق ندارد.'
        if self.order_item_id and self.variant_id:
            if self.order_item.variant_id != self.variant_id:
                errors['variant'] = 'واریانت با آیتم سفارش مطابقت ندارد.'
        if self.inspection_id and self.order_id:
            if self.inspection.order_id != self.order_id:
                errors['inspection'] = 'بازرسی به این سفارش تعلق ندارد.'
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('رکورد بازگردانی موجودی فقط قابل درج است.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError('رکورد بازگردانی موجودی حذف نمی‌شود.')

    @classmethod
    def append(cls, **kwargs):
        return cls.objects.create(**kwargs)

