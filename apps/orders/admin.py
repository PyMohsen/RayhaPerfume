from django.contrib import admin, messages
from django.contrib.admin.utils import unquote
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.html import format_html

from .models import Order, OrderItem, CouponCode, PaymentSession, DirectPayment
from .snapppay import SnappPayError, SnappPayService
from .torobpay import TorobPayError, TorobPayService
from .views import (
    reconcile_pending_direct_payment,
    reconcile_pending_payment_session,
    restore_order_inventory_and_coupon,
)
from .eitaayar import (
    notify_admin_new_order,
    notify_admin_order_cancelled,
    notify_admin_tracking_code_updated,
    notify_admin_order_status_changed,
)

class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = ('perfume_name', 'size', 'quantity', 'price', 'discount_percent')


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        'order_number', 'user', 'full_name', 'final_price',
        'status', 'return_reason_preview', 'payment_method', 'ref_id', 'created_at'
    )
    list_filter = ('status', 'payment_method', 'created_at', 'province')
    search_fields = (
        'order_number', 'full_name', 'phone_number', 'ref_id',
        'torob_transaction_id', 'torob_clid', 'snapppay_transaction_id', 'return_reason',
    )
    readonly_fields = (
        'order_number', 'user', 'total_price', 'discount_amount',
        'coupon_discount', 'final_price', 'payment_token', 'payment_ref_num',
        'ref_id', 'torob_payment_token', 'torob_transaction_id', 'torob_clid',
        'snapppay_payment_token', 'snapppay_transaction_id', 'snapppay_cart_id',
        'snapppay_admin_actions',
        'paid_at', 'return_image_preview', 'return_requested_at', 'pre_return_status', 'created_at', 'updated_at'
    )
    raw_id_fields = ('user', 'coupon')
    inlines = [OrderItemInline]

    fieldsets = (
        ('اطلاعات سفارش', {
            'fields': ('order_number', 'user', 'status', 'payment_method', 'torob_clid', 'note', 'admin_note')
        }),
        ('اطلاعات مرجوعی', {
            'fields': ('return_reason', 'return_image', 'return_image_preview', 'return_requested_at', 'pre_return_status'),
        }),
        ('اطلاعات گیرنده', {
            'fields': ('full_name', 'phone_number', 'province', 'city', 'address', 'postal_code')
        }),
        ('مبالغ', {
            'fields': (
                'total_price', 'discount_amount', 'coupon_discount',
                'shipping_cost', 'final_price', 'coupon'
            )
        }),
        ('پرداخت', {
            'fields': (
                'payment_token', 'payment_ref_num', 'torob_payment_token',
                'torob_transaction_id', 'snapppay_payment_token',
                'snapppay_transaction_id', 'snapppay_cart_id',
                'snapppay_admin_actions', 'ref_id', 'paid_at'
            )
        }),
        ('ارسال', {
            'fields': ('tracking_code',)
        }),
        ('تاریخ‌ها', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    @admin.display(description='علت مرجوعی')
    def return_reason_preview(self, obj):
        if not obj.return_reason:
            return '-'
        return (obj.return_reason[:35] + '...') if len(obj.return_reason) > 35 else obj.return_reason

    @admin.display(description='پیش‌نمایش تصویر مرجوعی')
    def return_image_preview(self, obj):
        if obj.return_image:
            return format_html(
                '<a href="{0}" target="_blank" rel="noopener noreferrer">'
                '<img src="{0}" style="max-height: 120px; max-width: 180px; border-radius: 8px; border: 1px solid #ccc; object-fit: cover;" />'
                '</a>',
                obj.return_image.url
            )
        return 'تصویری ثبت نشده است'

    actions = ['send_order_to_eitaa', 'snapppay_cancel_action', 'snapppay_update_action']

    @admin.display(description='عملیات درگاه اسنپ‌پی')
    def snapppay_admin_actions(self, obj):
        if (
            not obj
            or not obj.pk
            or obj.payment_method != Order.PaymentMethod.SNAPPPAY
            or not obj.snapppay_payment_token
        ):
            return '-'
        status_url = reverse('admin:orders_order_snapppay_status', args=[obj.pk])
        if obj.status in (Order.Status.CANCELLED, Order.Status.REFUNDED):
            return format_html(
                '<div style="display:flex; gap:10px; flex-wrap:wrap; align-items:center;">'
                '<span>سفارش لغو یا مرجوع شده است.</span>'
                '<a class="button" href="{}">استعلام وضعیت در اسنپ‌پی (Get Status)</a>'
                '</div>',
                status_url,
            )
        update_url = reverse('admin:orders_order_snapppay_update', args=[obj.pk])
        cancel_url = reverse('admin:orders_order_snapppay_cancel', args=[obj.pk])
        return format_html(
            '<div style="display:flex; gap:10px; flex-wrap:wrap;">'
            '<a class="button" href="{}">استعلام وضعیت در اسنپ‌پی (Get Status)</a>'
            '<a class="button" href="{}">ویرایش مبلغ / اقلام در اسنپ‌پی (Update)</a>'
            '<a class="button" style="background:#dc2626; color:#fff;" href="{}">لغو تراکنش در اسنپ‌پی (Cancel)</a>'
            '</div>',
            status_url,
            update_url,
            cancel_url,
        )

    def get_urls(self):
        custom_urls = [
            path(
                '<path:object_id>/snapppay-status/',
                self.admin_site.admin_view(self.snapppay_status_view),
                name='orders_order_snapppay_status',
            ),
            path(
                '<path:object_id>/snapppay-cancel/',
                self.admin_site.admin_view(self.snapppay_cancel_view),
                name='orders_order_snapppay_cancel',
            ),
            path(
                '<path:object_id>/snapppay-update/',
                self.admin_site.admin_view(self.snapppay_update_view),
                name='orders_order_snapppay_update',
            ),
        ]
        return custom_urls + super().get_urls()

    def snapppay_status_view(self, request, object_id):
        order, err_redirect = self._get_snapppay_order_or_redirect(request, object_id)
        if err_redirect:
            return err_redirect
        change_url = reverse('admin:orders_order_change', args=[order.pk])
        try:
            status_data = SnappPayService().get_status(order.snapppay_payment_token)
            state = status_data.get('status', '-')
            amount_rial = status_data.get('amount')
            tx_id = status_data.get('transactionId', '-')
            amount_text = f'{int(amount_rial) // 10:,} تومان' if amount_rial is not None else '-'
            self.message_user(
                request,
                f'وضعیت اسنپ‌پی سفارش {order.order_number}: {state} | مبلغ: {amount_text} | شناسه: {tx_id}',
                level=messages.INFO,
            )
        except (SnappPayError, TypeError, ValueError) as exc:
            self.message_user(
                request,
                f'خطا در استعلام وضعیت اسنپ‌پی: {exc}',
                level=messages.ERROR,
            )
        return redirect(change_url)

    def _get_snapppay_order_or_redirect(self, request, object_id):
        order = self.get_object(request, unquote(object_id))
        if order is None:
            raise Http404('سفارش یافت نشد.')
        if not self.has_change_permission(request, order):
            raise PermissionDenied
        if order.payment_method != Order.PaymentMethod.SNAPPPAY or not order.snapppay_payment_token:
            self.message_user(request, 'این سفارش با درگاه اسنپ‌پی ثبت نشده است.', level=messages.ERROR)
            return order, redirect('admin:orders_order_change', order.pk)
        return order, None

    def snapppay_cancel_view(self, request, object_id):
        order, err_redirect = self._get_snapppay_order_or_redirect(request, object_id)
        if err_redirect:
            return err_redirect
        change_url = reverse('admin:orders_order_change', args=[order.pk])

        if order.status in (Order.Status.CANCELLED, Order.Status.REFUNDED):
            self.message_user(request, 'این سفارش قبلاً لغو یا مرجوع شده است.', level=messages.WARNING)
            return redirect(change_url)

        if request.method == 'POST':
            if request.POST.get('confirm_irreversible') != 'on':
                self.message_user(request, 'تیک تأیید عملیات برگشت‌ناپذیر الزامی است.', level=messages.ERROR)
                return redirect(request.path)

            try:
                SnappPayService().cancel_transaction(order.snapppay_payment_token)
            except SnappPayError as cancel_err:
                self.message_user(
                    request,
                    f'لغو تراکنش در اسنپ‌پی تأیید نشد: {cancel_err}',
                    level=messages.ERROR,
                )
                return redirect(change_url)

            try:
                with transaction.atomic():
                    locked_order = Order.objects.select_for_update().get(pk=order.pk)
                    if locked_order.status not in (Order.Status.CANCELLED, Order.Status.REFUNDED):
                        restore_order_inventory_and_coupon(locked_order)
                        locked_order.status = Order.Status.CANCELLED
                        locked_order.save(update_fields=['status', 'updated_at'])
                        transaction.on_commit(lambda o_id=locked_order.id: notify_admin_order_cancelled(o_id))
            except DatabaseError as db_err:
                self.message_user(
                    request,
                    f'تراکنش در اسنپ‌پی لغو شد اما ذخیره وضعیت در دیتابیس با خطا مواجه شد: {db_err}',
                    level=messages.ERROR,
                )
                return redirect(change_url)

            self.message_user(
                request,
                f'سفارش {order.order_number} با موفقیت در اسنپ‌پی و فروشگاه لغو شد.',
                level=messages.SUCCESS,
            )
            return redirect(change_url)

        context = {
            **self.admin_site.each_context(request),
            'title': f'لغو اسنپ‌پی سفارش {order.order_number}',
            'target_label': 'سفارش',
            'target_identifier': order.order_number,
            'target_amount': order.final_price,
            'snapppay_transaction_id': order.snapppay_transaction_id,
            'target_status': order.get_status_display(),
            'back_url': change_url,
            'opts': self.model._meta,
        }
        return render(request, 'admin/orders/snapppay_cancel_confirm.html', context)

    def snapppay_update_view(self, request, object_id):
        order, err_redirect = self._get_snapppay_order_or_redirect(request, object_id)
        if err_redirect:
            return err_redirect
        change_url = reverse('admin:orders_order_change', args=[order.pk])

        if order.status in (Order.Status.CANCELLED, Order.Status.REFUNDED):
            self.message_user(request, 'سفارش لغو یا مرجوع‌شده قابل ویرایش نیست.', level=messages.WARNING)
            return redirect(change_url)

        items = list(order.items.select_related('variant').order_by('id'))
        coupon = order.coupon if order.coupon_id else None

        def calculate_coupon_discount(subtotal):
            if coupon is not None:
                # The coupon was already used for this order, so its availability
                # for new purchases does not affect the recalculation.
                return coupon.calculate_discount_for_subtotal(subtotal)
            return min(order.coupon_discount, max(0, subtotal))

        error_message = ''
        shipping_cost = order.shipping_cost
        coupon_discount = calculate_coupon_discount(sum(item.final_price for item in items))
        coupon_discount_mode = 'auto'
        submitted_quantities = {item.pk: item.quantity for item in items}

        if request.method == 'POST':
            try:
                shipping_cost = int(request.POST.get('shipping_cost', order.shipping_cost))
                if shipping_cost < 0:
                    raise ValueError('مقادیر مالی نمی‌توانند منفی باشند.')

                requested_mode = request.POST.get('coupon_discount_mode', 'auto')
                coupon_discount_mode = 'manual' if requested_mode == 'manual' else 'auto'
                if coupon_discount_mode == 'manual':
                    coupon_discount = int(request.POST.get('coupon_discount', coupon_discount))
                    if coupon_discount < 0:
                        raise ValueError('مقادیر مالی نمی‌توانند منفی باشند.')

                updated_items_payload = []
                new_total_price = 0
                new_item_discount = 0
                kept_count = 0

                for item in items:
                    qty = int(request.POST.get(f'qty_{item.pk}', item.quantity))
                    submitted_quantities[item.pk] = qty
                    if qty < 0 or qty > item.quantity:
                        raise ValueError(f'تعداد برای {item.perfume_name} باید بین ۰ تا {item.quantity} باشد.')
                    if qty == 0:
                        continue
                    kept_count += 1
                    new_total_price += item.price * qty
                    if item.discount_percent > 0:
                        new_item_discount += ((item.price * item.discount_percent) // 100) * qty
                    updated_items_payload.append({
                        'id': int(item.variant_id or item.pk),
                        'name': f'{item.perfume_name} ({item.size}ml)',
                        'quantity': qty,
                        'price': item.unit_final_price,
                    })

                if kept_count == 0:
                    raise ValueError('حداقل یک قلم باید در سفارش باقی بماند؛ برای حذف کامل سفارش از Cancel استفاده کنید.')

                new_subtotal = new_total_price - new_item_discount
                if coupon_discount_mode == 'auto':
                    coupon_discount = calculate_coupon_discount(new_subtotal)
                elif coupon_discount > new_subtotal:
                    raise ValueError('تخفیف کد تخفیف نمی‌تواند از جمع اقلام بیشتر باشد.')

                new_final_price = new_subtotal - coupon_discount + shipping_cost
                if new_final_price <= 0:
                    raise ValueError('مبلغ نهایی جدید باید بزرگ‌تر از صفر باشد.')
                if new_final_price >= order.final_price:
                    raise ValueError('طبق مستندات اسنپ‌پی، مبلغ جدید Update باید کمتر از مبلغ فعلی سفارش باشد.')
                if request.POST.get('confirm_irreversible') != 'on':
                    raise ValueError('تیک تأیید عملیات برگشت‌ناپذیر الزامی است.')

                cart_id = (
                    order.snapppay_cart_id
                    or (order.payment_session.pk if getattr(order, 'payment_session', None) else order.pk)
                )
                customer_mobile = (
                    getattr(order.user, 'phone_number', '')
                    or order.phone_number
                )
                SnappPayService().update(
                    payment_token=order.snapppay_payment_token,
                    amount_toman=new_final_price,
                    # Product discounts are included in each item's amount;
                    # discountAmount must contain only the coupon discount.
                    discount_amount_toman=coupon_discount,
                    cart_id=cart_id,
                    items=updated_items_payload,
                    shipping_cost_toman=shipping_cost,
                    mobile=customer_mobile,
                )

                try:
                    with transaction.atomic():
                        locked_order = Order.objects.select_for_update().get(pk=order.pk)
                        for item in locked_order.items.select_related('variant').all():
                            new_qty = submitted_quantities.get(item.pk, item.quantity)
                            delta = item.quantity - new_qty
                            if delta > 0 and item.variant_id:
                                variant = item.variant.__class__.objects.select_for_update().get(pk=item.variant_id)
                                variant.stock += delta
                                variant.save(update_fields=['stock'])
                            if new_qty == 0:
                                item.delete()
                            elif new_qty != item.quantity:
                                item.quantity = new_qty
                                item.save(update_fields=['quantity'])

                        locked_order.total_price = new_total_price
                        locked_order.discount_amount = new_item_discount
                        locked_order.coupon_discount = coupon_discount
                        locked_order.shipping_cost = shipping_cost
                        locked_order.final_price = new_final_price
                        locked_order.save(update_fields=[
                            'total_price',
                            'discount_amount',
                            'coupon_discount',
                            'shipping_cost',
                            'final_price',
                            'updated_at',
                        ])
                except DatabaseError as db_err:
                    self.message_user(
                        request,
                        f'ویرایش در اسنپ‌پی انجام شد اما ذخیره تغییرات در دیتابیس با خطا مواجه شد: {db_err}',
                        level=messages.ERROR,
                    )
                    return redirect(change_url)

                self.message_user(
                    request,
                    f'سفارش {order.order_number} با مبلغ جدید {new_final_price:,} تومان در اسنپ‌پی به‌روزرسانی شد.',
                    level=messages.SUCCESS,
                )
                return redirect(change_url)
            except (ValueError, SnappPayError) as exc:
                error_message = str(exc)

        item_rows = [
            {'item': item, 'submitted_qty': submitted_quantities.get(item.pk, item.quantity)}
            for item in items
        ]
        context = {
            **self.admin_site.each_context(request),
            'title': f'ویرایش اسنپ‌پی سفارش {order.order_number}',
            'order': order,
            'item_rows': item_rows,
            'shipping_cost': shipping_cost,
            'coupon_discount': coupon_discount,
            'coupon_discount_mode': coupon_discount_mode,
            'coupon': coupon,
            'error_message': error_message,
            'back_url': change_url,
            'opts': self.model._meta,
        }
        return render(request, 'admin/orders/order/snapppay_update_form.html', context)

    @admin.action(description='لغو تراکنش در اسنپ‌پی (Cancel با تأیید)')
    def snapppay_cancel_action(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, 'لطفاً دقیقاً یک سفارش اسنپ‌پی را انتخاب کنید.', level=messages.WARNING)
            return None
        order = queryset.first()
        if order.payment_method != Order.PaymentMethod.SNAPPPAY or not order.snapppay_payment_token:
            self.message_user(request, 'سفارش انتخاب‌شده مربوط به اسنپ‌پی نیست.', level=messages.ERROR)
            return None
        return redirect('admin:orders_order_snapppay_cancel', object_id=order.pk)

    @admin.action(description='ویرایش مبلغ / اقلام در اسنپ‌پی (Update با تأیید)')
    def snapppay_update_action(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, 'لطفاً دقیقاً یک سفارش اسنپ‌پی را انتخاب کنید.', level=messages.WARNING)
            return None
        order = queryset.first()
        if order.payment_method != Order.PaymentMethod.SNAPPPAY or not order.snapppay_payment_token:
            self.message_user(request, 'سفارش انتخاب‌شده مربوط به اسنپ‌پی نیست.', level=messages.ERROR)
            return None
        return redirect('admin:orders_order_snapppay_update', object_id=order.pk)

    @admin.action(description='ارسال اعلان اطلاعات سفارش به گروه ایتا')
    def send_order_to_eitaa(self, request, queryset):
        count = 0
        for order in queryset:
            notify_admin_new_order(order)
            count += 1
        self.message_user(request, f'اعلان {count} سفارش با موفقیت به صف ارسال ایتا فرستاده شد.', level='success')

    def save_model(self, request, obj, form, change):
        old_tracking = None
        old_status = None
        if change and obj.pk:
            old_order = Order.objects.filter(pk=obj.pk).values('tracking_code', 'status').first()
            if old_order:
                old_tracking = old_order.get('tracking_code')
                old_status = old_order.get('status')

        terminal_statuses = (Order.Status.CANCELLED, Order.Status.REFUNDED)
        transitioning_to_cancelled_or_refunded = bool(
            change
            and 'status' in form.changed_data
            and old_status is not None
            and old_status not in terminal_statuses
            and obj.status in terminal_statuses
        )
        gateway_cancelled = False

        if transitioning_to_cancelled_or_refunded:
            if obj.payment_method == Order.PaymentMethod.SNAPPPAY and obj.snapppay_payment_token:
                try:
                    SnappPayService().cancel_transaction(obj.snapppay_payment_token)
                    gateway_cancelled = True
                except SnappPayError as exc:
                    obj.status = old_status
                    transitioning_to_cancelled_or_refunded = False
                    self.message_user(
                        request,
                        f'لغو تراکنش در اسنپ‌پی تأیید نشد؛ وضعیت سفارش تغییر نکرد: {exc}',
                        level=messages.ERROR,
                    )
            elif obj.payment_method == Order.PaymentMethod.TOROBPAY and obj.torob_payment_token:
                try:
                    TorobPayService().cancel_transaction(obj.torob_payment_token)
                    gateway_cancelled = True
                except TorobPayError as exc:
                    obj.status = old_status
                    transitioning_to_cancelled_or_refunded = False
                    self.message_user(
                        request,
                        f'لغو تراکنش در ترب‌پی تأیید نشد؛ وضعیت سفارش تغییر نکرد: {exc}',
                        level=messages.ERROR,
                    )

        if transitioning_to_cancelled_or_refunded:
            with transaction.atomic():
                super().save_model(request, obj, form, change)
                locked_order = Order.objects.select_for_update().get(pk=obj.pk)
                restore_order_inventory_and_coupon(locked_order)
            if gateway_cancelled:
                self.message_user(
                    request,
                    f'تراکنش سفارش {obj.order_number} در درگاه لغو و موجودی اقلام بازگردانده شد.',
                    level=messages.SUCCESS,
                )
            else:
                self.message_user(
                    request,
                    f'وضعیت سفارش {obj.order_number} ثبت شد و موجودی اقلام به انبار بازگشت.',
                    level=messages.INFO,
                )
        else:
            super().save_model(request, obj, form, change)

        if change:

            # Handle newly added or edited postal tracking codes.
            if 'tracking_code' in form.changed_data and obj.tracking_code and obj.tracking_code != old_tracking:
                notify_admin_tracking_code_updated(obj.id)

            # Handle order status changes made by an administrator.
            elif 'status' in form.changed_data and obj.status != old_status:
                if obj.status == Order.Status.CANCELLED:
                    transaction.on_commit(lambda o_id=obj.id: notify_admin_order_cancelled(o_id))
                else:
                    transaction.on_commit(
                        lambda o_id=obj.id, old_s=old_status or '', new_s=obj.status: notify_admin_order_status_changed(o_id, old_s, new_s)
                    )


@admin.register(CouponCode)
class CouponCodeAdmin(admin.ModelAdmin):
    list_display = (
        'code', 'discount_percent', 'max_discount',
        'usage_limit', 'used_count', 'is_active',
        'valid_from', 'valid_to'
    )
    list_filter = ('is_active', 'valid_from', 'valid_to')
    search_fields = ('code',)


@admin.register(PaymentSession)
class PaymentSessionAdmin(admin.ModelAdmin):
    list_display = (
        'session_key', 'user', 'payment_method', 'final_price',
        'status', 'order', 'created_at'
    )
    list_filter = ('status', 'payment_method', 'created_at')
    search_fields = ('session_key', 'user__phone_number', 'payment_token', 'torob_payment_token', 'torob_clid', 'snapppay_transaction_id')
    readonly_fields = (
        'session_key', 'user', 'payment_method', 'address_data', 'items_data',
        'total_price', 'discount_amount', 'coupon_discount', 'shipping_cost',
        'final_price', 'coupon', 'note', 'torob_clid', 'payment_token', 'torob_payment_token',
        'snapppay_payment_token', 'snapppay_transaction_id',
        'status', 'order', 'gateway_admin_actions', 'created_at', 'updated_at'
    )
    actions = ['recheck_gateway_status']

    @admin.display(description='عملیات استعلام وضعیت درگاه')
    def gateway_admin_actions(self, obj):
        if not obj or not obj.pk:
            return '-'
        if obj.status != PaymentSession.Status.PENDING:
            return 'این جلسه پرداخت در وضعیت در انتظار نیست.'
        has_token = (
            (obj.payment_method == Order.PaymentMethod.SNAPPPAY and obj.snapppay_payment_token)
            or (obj.payment_method == Order.PaymentMethod.TOROBPAY and obj.torob_payment_token)
        )
        if not has_token:
            return 'توکن قابل استعلام برای این روش پرداخت ثبت نشده است.'
        recheck_url = reverse('admin:orders_paymentsession_recheck', args=[obj.pk])
        return format_html(
            '<a class="button" href="{}">استعلام وضعیت و تکمیل خودکار از درگاه (Get Status)</a>',
            recheck_url,
        )

    def get_urls(self):
        custom_urls = [
            path(
                '<path:object_id>/recheck-status/',
                self.admin_site.admin_view(self.recheck_status_view),
                name='orders_paymentsession_recheck',
            ),
        ]
        return custom_urls + super().get_urls()

    def recheck_status_view(self, request, object_id):
        ps = self.get_object(request, unquote(object_id))
        if ps is None:
            raise Http404('جلسه پرداخت یافت نشد.')
        if not self.has_change_permission(request, ps):
            raise PermissionDenied
        change_url = reverse('admin:orders_paymentsession_change', args=[ps.pk])
        if ps.status != PaymentSession.Status.PENDING:
            self.message_user(request, 'این جلسه پرداخت در وضعیت در انتظار نیست.', level=messages.INFO)
            return redirect(change_url)

        outcome, order, msg = reconcile_pending_payment_session(
            ps,
            allow_pending_verify=True,
            expire_after_minutes=None,
        )
        if outcome == 'completed' and order:
            self.message_user(
                request,
                f'پرداخت تأیید و سفارش {order.order_number} با موفقیت ثبت شد.',
                level=messages.SUCCESS,
            )
        elif outcome == 'failed':
            self.message_user(request, f'تراکنش ناموفق/لغوشده تشخیص داده شد: {msg}', level=messages.WARNING)
        else:
            self.message_user(request, f'وضعیت همچنان در انتظار است: {msg}', level=messages.INFO)
        return redirect(change_url)

    @admin.action(description='استعلام و بررسی مجدد وضعیت از درگاه (اسنپ‌پی / ترب‌پی)')
    def recheck_gateway_status(self, request, queryset):
        completed_count = 0
        pending_count = 0
        failed_count = 0
        for ps in queryset:
            if ps.status != PaymentSession.Status.PENDING:
                continue
            has_token = (
                (ps.payment_method == Order.PaymentMethod.SNAPPPAY and ps.snapppay_payment_token)
                or (ps.payment_method == Order.PaymentMethod.TOROBPAY and ps.torob_payment_token)
            )
            if not has_token:
                continue
            outcome, order, msg = reconcile_pending_payment_session(
                ps,
                allow_pending_verify=True,
                expire_after_minutes=None,
            )
            if outcome == 'completed' and order:
                completed_count += 1
            elif outcome == 'failed':
                failed_count += 1
                self.message_user(request, f'{ps.session_key}: {msg}', level=messages.WARNING)
            else:
                pending_count += 1
                self.message_user(request, f'{ps.session_key}: {msg}', level=messages.INFO)

        if completed_count:
            self.message_user(request, f'{completed_count} سفارش با موفقیت تأیید و ثبت شد.', level=messages.SUCCESS)
        elif not (failed_count or pending_count):
            self.message_user(request, 'جلسه پرداخت در انتظار قابل استعلامی در موارد انتخابی یافت نشد.', level=messages.INFO)

    def has_add_permission(self, request):
        return False


@admin.register(DirectPayment)
class DirectPaymentAdmin(admin.ModelAdmin):
    list_display = (
        'tracking_number', 'user', 'amount_display', 'payment_method_display',
        'status_badge', 'ref_id', 'created_at', 'paid_at'
    )
    list_filter = ('status', 'payment_method', 'created_at')
    search_fields = (
        'tracking_number', 'user__phone_number', 'user__full_name',
        'ref_id', 'payment_ref_num', 'torob_transaction_id', 'snapppay_transaction_id', 'description'
    )
    readonly_fields = (
        'tracking_number', 'user', 'amount', 'payment_method',
        'description', 'status', 'payment_token', 'payment_ref_num',
        'ref_id', 'card_number', 'torob_payment_token', 'torob_transaction_id',
        'snapppay_payment_token', 'snapppay_transaction_id', 'snapppay_direct_actions',
        'paid_at', 'created_at', 'updated_at'
    )
    raw_id_fields = ('user',)
    actions = ['recheck_torobpay_status', 'recheck_snapppay_status', 'cancel_snapppay_direct_payment']
    fieldsets = (
        ('اطلاعات پرداخت', {
            'fields': ('tracking_number', 'user', 'amount', 'payment_method', 'status', 'description')
        }),
        ('اطلاعات تراکنش درگاه بانکی سپ (SEP)', {
            'fields': ('payment_token', 'payment_ref_num', 'ref_id', 'card_number'),
            'classes': ('collapse',),
        }),
        ('اطلاعات تراکنش ترب‌پی', {
            'fields': ('torob_payment_token', 'torob_transaction_id'),
            'classes': ('collapse',),
        }),
        ('اطلاعات تراکنش اسنپ‌پی', {
            'fields': ('snapppay_payment_token', 'snapppay_transaction_id', 'snapppay_direct_actions'),
            'classes': ('collapse',),
        }),
        ('زمان‌ها', {
            'fields': ('paid_at', 'created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    @admin.display(description='مبلغ (تومان)', ordering='amount')
    def amount_display(self, obj):
        return f'{obj.amount:,} تومان'

    @admin.display(description='روش پرداخت')
    def payment_method_display(self, obj):
        return obj.get_payment_method_display()

    @admin.display(description='وضعیت')
    def status_badge(self, obj):
        colors = {
            'pending': ('#b45309', '#fef3c7'),
            'completed': ('#065f46', '#d1fae5'),
            'failed': ('#991b1b', '#fee2e2'),
            'cancelled': ('#374151', '#f3f4f6'),
        }
        color, bg = colors.get(obj.status, ('#374151', '#f3f4f6'))
        return format_html(
            '<span style="background:{}; color:{}; padding:3px 8px; border-radius:10px; font-weight:600; font-size:12px;">{}</span>',
            bg, color, obj.get_status_display()
        )

    @admin.action(description='استعلام و بررسی مجدد وضعیت از ترب‌پی')
    def recheck_torobpay_status(self, request, queryset):
        from .views import verify_and_settle_direct_payment
        success_count = 0
        failed_count = 0
        for payment in queryset:
            if payment.payment_method == 'torobpay' and payment.torob_payment_token:
                if payment.status in (DirectPayment.Status.COMPLETED, DirectPayment.Status.CANCELLED):
                    continue
                if payment.status == DirectPayment.Status.PENDING:
                    outcome, _, msg = reconcile_pending_direct_payment(
                        payment,
                        allow_pending_verify=True,
                        expire_after_minutes=None,
                    )
                    success = outcome == 'completed'
                else:
                    success, msg = verify_and_settle_direct_payment(payment)
                if success:
                    success_count += 1
                else:
                    failed_count += 1
                    self.message_user(request, f'پرداخت {payment.tracking_number}: {msg}', level='warning')
        if success_count:
            self.message_user(request, f'{success_count} پرداخت ترب‌پی با موفقیت استعلام و تأیید شد.', level='success')
        elif not failed_count:
            self.message_user(request, 'تراکنش ترب‌پی قابل استعلام در موارد انتخابی یافت نشد.', level='info')

    @admin.display(description='عملیات اسنپ‌پی')
    def snapppay_direct_actions(self, obj):
        if (
            not obj
            or not obj.pk
            or obj.payment_method != Order.PaymentMethod.SNAPPPAY
            or not obj.snapppay_payment_token
            or obj.status != DirectPayment.Status.COMPLETED
        ):
            return '-'
        cancel_url = reverse('admin:orders_directpayment_snapppay_cancel', args=[obj.pk])
        return format_html(
            '<a class="button" style="background:#dc2626; color:#fff;" href="{}">لغو تراکنش در اسنپ‌پی (Cancel)</a>',
            cancel_url,
        )

    def get_urls(self):
        custom_urls = [
            path(
                '<path:object_id>/snapppay-cancel/',
                self.admin_site.admin_view(self.snapppay_cancel_view),
                name='orders_directpayment_snapppay_cancel',
            ),
        ]
        return custom_urls + super().get_urls()

    def snapppay_cancel_view(self, request, object_id):
        payment = self.get_object(request, unquote(object_id))
        if payment is None:
            raise Http404('پرداخت یافت نشد.')
        if not self.has_change_permission(request, payment):
            raise PermissionDenied
        change_url = reverse('admin:orders_directpayment_change', args=[payment.pk])
        if payment.payment_method != Order.PaymentMethod.SNAPPPAY or not payment.snapppay_payment_token:
            self.message_user(request, 'این پرداخت مربوط به اسنپ‌پی نیست.', level=messages.ERROR)
            return redirect(change_url)
        if payment.status == DirectPayment.Status.CANCELLED:
            self.message_user(request, 'این پرداخت قبلاً لغو شده است.', level=messages.WARNING)
            return redirect(change_url)

        if request.method == 'POST':
            if request.POST.get('confirm_irreversible') != 'on':
                self.message_user(request, 'تیک تأیید عملیات برگشت‌ناپذیر الزامی است.', level=messages.ERROR)
                return redirect(request.path)

            try:
                SnappPayService().cancel_transaction(payment.snapppay_payment_token)
            except SnappPayError as cancel_err:
                self.message_user(request, f'لغو در اسنپ‌پی تأیید نشد: {cancel_err}', level=messages.ERROR)
                return redirect(change_url)

            payment.status = DirectPayment.Status.CANCELLED
            payment.save(update_fields=['status', 'updated_at'])
            self.message_user(request, f'پرداخت مستقیم {payment.tracking_number} در اسنپ‌پی لغو شد.', level=messages.SUCCESS)
            return redirect(change_url)

        context = {
            **self.admin_site.each_context(request),
            'title': f'لغو اسنپ‌پی پرداخت {payment.tracking_number}',
            'target_label': 'پرداخت مستقیم',
            'target_identifier': payment.tracking_number,
            'target_amount': payment.amount,
            'snapppay_transaction_id': payment.snapppay_transaction_id,
            'target_status': payment.get_status_display(),
            'back_url': change_url,
            'opts': self.model._meta,
        }
        return render(request, 'admin/orders/snapppay_cancel_confirm.html', context)

    @admin.action(description='استعلام و بررسی مجدد وضعیت از اسنپ‌پی')
    def recheck_snapppay_status(self, request, queryset):
        success_count = 0
        failed_count = 0
        for payment in queryset:
            if payment.payment_method == Order.PaymentMethod.SNAPPPAY and payment.snapppay_payment_token:
                if payment.status != DirectPayment.Status.PENDING:
                    continue
                outcome, _, msg = reconcile_pending_direct_payment(
                    payment,
                    allow_pending_verify=True,
                    expire_after_minutes=None,
                )
                if outcome == 'completed':
                    success_count += 1
                else:
                    failed_count += 1
                    self.message_user(request, f'پرداخت {payment.tracking_number}: {msg}', level='warning')
        if success_count:
            self.message_user(request, f'{success_count} پرداخت اسنپ‌پی با موفقیت استعلام و تأیید شد.', level='success')
        elif not failed_count:
            self.message_user(request, 'تراکنش اسنپ‌پی قابل استعلام در موارد انتخابی یافت نشد.', level='info')

    @admin.action(description='لغو تراکنش در اسنپ‌پی (Cancel با تأیید)')
    def cancel_snapppay_direct_payment(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(request, 'لطفاً دقیقاً یک پرداخت اسنپ‌پی را انتخاب کنید.', level=messages.WARNING)
            return None
        payment = queryset.first()
        if payment.payment_method != Order.PaymentMethod.SNAPPPAY or not payment.snapppay_payment_token:
            self.message_user(request, 'پرداخت انتخاب‌شده مربوط به اسنپ‌پی نیست.', level=messages.ERROR)
            return None
        return redirect('admin:orders_directpayment_snapppay_cancel', object_id=payment.pk)

