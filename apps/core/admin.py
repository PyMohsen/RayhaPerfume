from django import forms
from django.contrib import admin
from django.db.models import Count, Q
from django.utils.html import strip_tags

from .models import SiteSettings, Slider, FAQCategory, FAQ, ContactMessage
from apps.orders.eitaayar import notify_admin_contact_message

@admin.register(SiteSettings)
class SiteSettingsAdmin(admin.ModelAdmin):
    """تنظیمات سایت - فقط یک نمونه مجاز"""
    fieldsets = (
        ('اطلاعات سایت', {
            'fields': ('site_name', 'logo', 'favicon')
        }),
        ('اطلاعات تماس', {
            'fields': ('phone', 'email', 'address')
        }),
        ('شبکه‌های اجتماعی', {
            'fields': ('instagram', 'telegram', 'whatsapp'),
            'classes': ('collapse',),
        }),
        ('محتوا', {
            'fields': ('about_text', 'shipping_info', 'return_policy'),
            'classes': ('collapse',),
        }),
        ('سئو', {
            'fields': ('meta_title', 'meta_description'),
            'classes': ('collapse',),
        }),
    )

    def has_add_permission(self, request):

        # Allow only one instance.
        return not SiteSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Slider)
class SliderAdmin(admin.ModelAdmin):
    list_display = ('title', 'is_active', 'order')
    list_filter = ('is_active',)
    list_editable = ('is_active', 'order')


class FAQCategoryAdminForm(forms.ModelForm):
    """فرم مدیریت دسته‌بندی سؤالات متداول با انتخابگر آیکون"""

    class Meta:
        model = FAQCategory
        fields = '__all__'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        choices = list(FAQCategory.ICON_CHOICES)
        current_icon = self.instance.icon if self.instance and self.instance.pk else None
        if current_icon and all(key != current_icon for key, _ in choices):
            choices.append((current_icon, f'{current_icon} (سفارشی)'))
        self.fields['icon'].widget = forms.Select(choices=[('', '— پیش‌فرض —')] + choices)


class FAQInline(admin.StackedInline):
    """مدیریت سریع سؤالات هر دسته‌بندی از داخل صفحه دسته‌بندی"""
    model = FAQ
    extra = 0
    fields = ('question', 'answer', 'is_active', 'order')
    ordering = ('order', 'id')


@admin.register(FAQCategory)
class FAQCategoryAdmin(admin.ModelAdmin):
    form = FAQCategoryAdminForm
    list_display = (
        'title',
        'icon_label',
        'slug',
        'active_faq_count_display',
        'total_faq_count_display',
        'is_active',
        'order',
        'updated_at',
    )
    list_filter = ('is_active', 'created_at')
    search_fields = ('title', 'slug', 'description')
    prepopulated_fields = {'slug': ('title',)}
    list_editable = ('is_active', 'order')
    ordering = ('order', 'id')
    readonly_fields = ('created_at', 'updated_at')
    actions = ('activate_categories', 'deactivate_categories')
    inlines = (FAQInline,)
    fieldsets = (
        ('اطلاعات دسته‌بندی', {
            'fields': ('title', 'slug', 'description', 'icon')
        }),
        ('تنظیمات نمایش', {
            'fields': ('is_active', 'order')
        }),
        ('زمان‌بندی', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _total_faq_count=Count('faqs', distinct=True),
            _active_faq_count=Count('faqs', filter=Q(faqs__is_active=True), distinct=True),
        )

    @admin.display(description='آیکون')
    def icon_label(self, obj):
        icon_map = dict(FAQCategory.ICON_CHOICES)
        return icon_map.get(obj.icon, obj.icon or '—')

    @admin.display(description='سؤالات فعال', ordering='_active_faq_count')
    def active_faq_count_display(self, obj):
        return obj._active_faq_count

    @admin.display(description='کل سؤالات', ordering='_total_faq_count')
    def total_faq_count_display(self, obj):
        return obj._total_faq_count

    @admin.action(description='فعال کردن دسته‌بندی‌های انتخاب‌شده')
    def activate_categories(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} دسته‌بندی فعال شد.')

    @admin.action(description='غیرفعال کردن دسته‌بندی‌های انتخاب‌شده')
    def deactivate_categories(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} دسته‌بندی غیرفعال شد.')


@admin.register(FAQ)
class FAQAdmin(admin.ModelAdmin):
    list_display = ('question_preview', 'category', 'answer_preview', 'is_active', 'order', 'updated_at')
    list_display_links = ('question_preview',)
    list_filter = ('is_active', 'category', 'created_at')
    search_fields = ('question', 'answer', 'category__title')
    list_editable = ('is_active', 'order')
    list_select_related = ('category',)
    autocomplete_fields = ('category',)
    ordering = ('category__order', 'order', 'id')
    readonly_fields = ('created_at', 'updated_at')
    actions = ('activate_faqs', 'deactivate_faqs')
    fieldsets = (
        ('اطلاعات سؤال و پاسخ', {
            'fields': ('category', 'question', 'answer')
        }),
        ('تنظیمات انتشار و نمایش', {
            'fields': ('is_active', 'order')
        }),
        ('زمان‌بندی', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    @admin.display(description='متن سؤال', ordering='question')
    def question_preview(self, obj):
        return obj.question[:70] + '…' if len(obj.question) > 70 else obj.question

    @admin.display(description='خلاصه پاسخ')
    def answer_preview(self, obj):
        plain = ' '.join(strip_tags(obj.answer or '').split())
        return plain[:65] + '…' if len(plain) > 65 else (plain or '—')

    @admin.action(description='انتشار (فعال کردن) سؤالات انتخاب‌شده')
    def activate_faqs(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} سؤال منتشر شد.')

    @admin.action(description='غیرفعال کردن سؤالات انتخاب‌شده')
    def deactivate_faqs(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} سؤال غیرفعال شد.')


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ('name', 'phone', 'subject', 'is_read', 'created_at')
    list_filter = ('is_read', 'created_at')
    search_fields = ('name', 'phone', 'subject', 'message')
    readonly_fields = ('name', 'phone', 'email', 'subject', 'message', 'created_at')
    list_editable = ('is_read',)
    actions = ['send_to_eitaa']

    @admin.action(description='ارسال مجدد پیام تماس به گروه ایتا')
    def send_to_eitaa(self, request, queryset):
        for msg in queryset:
            notify_admin_contact_message(msg)
        self.message_user(request, f'{queryset.count()} پیام تماس با موفقیت به ایتا ارسال شد.', level='success')

    def has_add_permission(self, request):
        return False
