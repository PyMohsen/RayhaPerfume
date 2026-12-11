"""پنل مدیریت سیستم مجله عطر رایحا."""

from django.contrib import admin, messages
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html

from apps.orders.eitaayar import format_datetime_jalali

from .forms import (
    ArticleAdminForm,
    AuthorAdminForm,
    MagazineCategoryAdminForm,
)
from .models import (
    Article,
    ArticleBookmark,
    ArticleComment,
    ArticleLike,
    ArticleSource,
    Author,
    MagazineCategory,
    Tag,
)


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    form = AuthorAdminForm
    list_display = (
        'avatar_preview',
        'name',
        'role_title',
        'slug',
        'articles_count_display',
        'is_active',
    )
    list_display_links = ('avatar_preview', 'name')
    list_filter = ('is_active', 'created_at')
    search_fields = ('name', 'slug', 'role_title', 'bio')
    autocomplete_fields = ('user',)
    list_editable = ('is_active',)
    readonly_fields = ('avatar_preview', 'created_at', 'updated_at')

    fieldsets = (
        ('مشخصات نویسنده', {
            'fields': ('name', 'slug', 'role_title', 'user', 'is_active')
        }),
        ('تصویر و معرفی', {
            'fields': ('avatar', 'avatar_preview', 'bio', 'instagram')
        }),
        ('زمان‌بندی', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _articles_count=Count('articles', distinct=True)
        )

    @admin.display(description='تصویر')
    def avatar_preview(self, obj):
        if obj.avatar:
            return format_html(
                '<img src="{}" alt="{}" style="width:38px;height:38px;border-radius:50%;object-fit:cover;">',
                obj.avatar.url,
                obj.name,
            )
        return '—'

    @admin.display(description='تعداد مقالات', ordering='_articles_count')
    def articles_count_display(self, obj):
        return obj._articles_count


@admin.register(MagazineCategory)
class MagazineCategoryAdmin(admin.ModelAdmin):
    form = MagazineCategoryAdminForm
    list_display = (
        'title',
        'slug',
        'articles_count_display',
        'is_active',
        'order',
        'updated_at_jalali',
    )
    list_filter = ('is_active', 'created_at')
    search_fields = ('title', 'slug', 'description', 'seo_title', 'meta_description')
    list_editable = ('is_active', 'order')
    ordering = ('order', 'id')
    readonly_fields = ('image_preview', 'created_at', 'updated_at')
    actions = ('activate_categories', 'deactivate_categories')

    fieldsets = (
        ('اطلاعات دسته‌بندی', {
            'fields': ('title', 'slug', 'description', 'image', 'image_preview', 'image_alt')
        }),
        ('تنظیمات نمایش', {
            'fields': ('is_active', 'order')
        }),
        ('سئو (SEO)', {
            'fields': ('seo_title', 'meta_description'),
            'classes': ('collapse',),
        }),
        ('زمان‌بندی', {
            'fields': ('created_at', 'updated_at'),
            'classes': ('collapse',),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _articles_count=Count('articles', distinct=True)
        )

    @admin.display(description='تصویر')
    def image_preview(self, obj):
        if obj.image:
            return format_html(
                '<img src="{}" alt="{}" style="max-height:90px;border-radius:8px;">',
                obj.image.url,
                obj.image_alt or obj.title,
            )
        return '—'

    @admin.display(description='تعداد مقالات', ordering='_articles_count')
    def articles_count_display(self, obj):
        return obj._articles_count

    @admin.display(description='آخرین ویرایش', ordering='updated_at')
    def updated_at_jalali(self, obj):
        return format_datetime_jalali(obj.updated_at)

    @admin.action(description='فعال کردن دسته‌بندی‌های انتخاب‌شده')
    def activate_categories(self, request, queryset):
        updated = queryset.update(is_active=True)
        self.message_user(request, f'{updated} دسته‌بندی فعال شد.')

    @admin.action(description='غیرفعال کردن دسته‌بندی‌های انتخاب‌شده')
    def deactivate_categories(self, request, queryset):
        updated = queryset.update(is_active=False)
        self.message_user(request, f'{updated} دسته‌بندی غیرفعال شد.')


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'articles_count_display', 'created_at')
    search_fields = ('name', 'slug', 'description')
    readonly_fields = ('created_at',)
    fieldsets = (
        ('اطلاعات برچسب', {
            'fields': ('name', 'slug', 'description')
        }),
        ('سئو (SEO)', {
            'fields': ('seo_title', 'meta_description'),
            'classes': ('collapse',),
        }),
        ('زمان‌بندی', {
            'fields': ('created_at',),
            'classes': ('collapse',),
        }),
    )

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _articles_count=Count('articles', distinct=True)
        )

    @admin.display(description='تعداد مقالات', ordering='_articles_count')
    def articles_count_display(self, obj):
        return obj._articles_count


class ArticleSourceInline(admin.TabularInline):
    """مدیریت منابع و مراجع مقاله در صفحه ویرایش مقاله."""
    model = ArticleSource
    extra = 0
    fields = ('title', 'url', 'order')
    ordering = ('order', 'id')


@admin.register(Article)
class ArticleAdmin(admin.ModelAdmin):
    form = ArticleAdminForm
    change_form_template = 'admin/magazine/article/change_form.html'
    inlines = (ArticleSourceInline,)

    list_display = (
        'featured_thumb',
        'title',
        'category',
        'author',
        'status_badge',
        'is_featured',
        'is_recommended',
        'views_count',
        'reading_time_display',
        'published_at_jalali',
        'preview_link',
    )
    list_display_links = ('featured_thumb', 'title')
    list_filter = (
        'status',
        'is_featured',
        'is_recommended',
        'allow_index',
        'category',
        'author',
        'published_at',
        'created_at',
    )
    search_fields = (
        'title',
        'slug',
        'excerpt',
        'content',
        'focus_keyword',
        'category__title',
        'author__name',
    )
    list_editable = ('is_featured', 'is_recommended')
    list_select_related = ('category', 'author')
    autocomplete_fields = ('category', 'author', 'tags', 'related_perfumes')
    date_hierarchy = 'published_at'
    ordering = ('-created_at',)
    readonly_fields = (
        'featured_image_preview',
        'views_count',
        'estimated_reading_time',
        'featured_image_width',
        'featured_image_height',
        'created_at',
        'updated_at',
    )
    actions = (
        'publish_articles',
        'draft_articles',
        'archive_articles',
        'mark_featured',
        'unmark_featured',
    )

    fieldsets = (
        ('اطلاعات اصلی و محتوای مقاله', {
            'fields': (
                'title',
                'slug',
                'category',
                'author',
                'tags',
                'excerpt',
                'content',
            ),
        }),
        ('تصویر شاخص و محصولات مرتبط', {
            'fields': (
                'featured_image',
                'featured_image_preview',
                'featured_image_alt',
                'related_perfumes',
            ),
        }),
        ('وضعیت انتشار و تنظیمات نمایش', {
            'fields': (
                'status',
                'published_at',
                'is_featured',
                'is_recommended',
                'reading_time_override',
                'allow_comments',
            ),
        }),
        ('تنظیمات سئو و شبکه‌های اجتماعی (SEO & Open Graph)', {
            'fields': (
                'seo_title',
                'meta_description',
                'focus_keyword',
                'canonical_url',
                'allow_index',
                'og_title',
                'og_description',
                'og_image',
            ),
            'classes': ('collapse',),
        }),
        ('آمار و اطلاعات سیستمی', {
            'fields': (
                'views_count',
                'estimated_reading_time',
                'featured_image_width',
                'featured_image_height',
                'created_at',
                'updated_at',
            ),
            'classes': ('collapse',),
        }),
    )

    def save_model(self, request, obj, form, change):
        if '_save_draft' in request.POST:
            obj.status = Article.Status.DRAFT
        elif '_publish_now' in request.POST:
            obj.status = Article.Status.PUBLISHED
            if not obj.published_at:
                obj.published_at = timezone.now()
        super().save_model(request, obj, form, change)

    def response_add(self, request, obj, post_url_continue=None):
        if '_save_and_preview' in request.POST:
            return HttpResponseRedirect(reverse('magazine:article_preview', kwargs={'pk': obj.pk}))
        return super().response_add(request, obj, post_url_continue=post_url_continue)

    def response_change(self, request, obj):
        if '_save_and_preview' in request.POST:
            return HttpResponseRedirect(reverse('magazine:article_preview', kwargs={'pk': obj.pk}))
        return super().response_change(request, obj)

    def changeform_view(self, request, object_id=None, form_url='', extra_context=None):
        extra_context = extra_context or {}
        extra_context['perfume_search_api_url'] = reverse('magazine:admin_perfume_search')
        extra_context['image_upload_api_url'] = reverse('magazine:admin_upload_image')
        if object_id:
            extra_context['preview_url'] = reverse('magazine:article_preview', kwargs={'pk': object_id})
        return super().changeform_view(request, object_id, form_url, extra_context=extra_context)

    @admin.display(description='تصویر')
    def featured_thumb(self, obj):
        if obj.featured_image:
            return format_html(
                '<img src="{}" alt="{}" style="width:52px;height:36px;object-fit:cover;border-radius:6px;">',
                obj.featured_image.url,
                obj.effective_featured_alt,
            )
        return '—'

    @admin.display(description='پیش‌نمایش تصویر')
    def featured_image_preview(self, obj):
        if obj.featured_image:
            return format_html(
                '<img src="{}" alt="{}" style="max-height:140px;border-radius:10px;border:1px solid #e5e7eb;">',
                obj.featured_image.url,
                obj.effective_featured_alt,
            )
        return 'تصویری انتخاب نشده است.'

    @admin.display(description='وضعیت', ordering='status')
    def status_badge(self, obj):
        colors = {
            Article.Status.PUBLISHED: ('#065f46', '#d1fae5'),
            Article.Status.DRAFT: ('#374151', '#f3f4f6'),
            Article.Status.SCHEDULED: ('#92400e', '#fef3c7'),
            Article.Status.ARCHIVED: ('#991b1b', '#fee2e2'),
        }
        fg, bg = colors.get(obj.status, ('#374151', '#f3f4f6'))
        return format_html(
            '<span style="display:inline-block;padding:3px 10px;border-radius:999px;font-size:11px;font-weight:700;color:{};background:{};">{}</span>',
            fg,
            bg,
            obj.get_status_display(),
        )

    @admin.display(description='زمان مطالعه', ordering='estimated_reading_time')
    def reading_time_display(self, obj):
        return f'{obj.reading_time} دقیقه'

    @admin.display(description='تاریخ انتشار', ordering='published_at')
    def published_at_jalali(self, obj):
        return format_datetime_jalali(obj.published_at) if obj.published_at else '—'

    @admin.display(description='پیش‌نمایش')
    def preview_link(self, obj):
        url = reverse('magazine:article_preview', kwargs={'pk': obj.pk})
        return format_html(
            '<a href="{}" target="_blank" style="color:#4a2c5a;font-weight:700;">مشاهده</a>',
            url,
        )

    @admin.action(description='انتشار مقالات انتخاب‌شده')
    def publish_articles(self, request, queryset):
        now = timezone.now()
        updated_with_date = queryset.filter(published_at__isnull=False).update(
            status=Article.Status.PUBLISHED
        )
        updated_without_date = queryset.filter(published_at__isnull=True).update(
            status=Article.Status.PUBLISHED,
            published_at=now,
        )
        total = updated_with_date + updated_without_date
        self.message_user(request, f'{total} مقاله منتشر شد.', level=messages.SUCCESS)

    @admin.action(description='تبدیل مقالات انتخاب‌شده به پیش‌نویس (لغو انتشار)')
    def draft_articles(self, request, queryset):
        updated = queryset.update(status=Article.Status.DRAFT)
        self.message_user(request, f'{updated} مقاله به پیش‌نویس تغییر وضعیت داد.')

    @admin.action(description='آرشیو کردن مقالات انتخاب‌شده')
    def archive_articles(self, request, queryset):
        updated = queryset.update(status=Article.Status.ARCHIVED)
        self.message_user(request, f'{updated} مقاله آرشیو شد.')

    @admin.action(description='علامت‌گذاری به عنوان مقاله ویژه')
    def mark_featured(self, request, queryset):
        updated = queryset.update(is_featured=True)
        self.message_user(request, f'{updated} مقاله ویژه شد.')

    @admin.action(description='حذف از مقالات ویژه')
    def unmark_featured(self, request, queryset):
        updated = queryset.update(is_featured=False)
        self.message_user(request, f'{updated} مقاله از حالت ویژه خارج شد.')


@admin.register(ArticleComment)
class ArticleCommentAdmin(admin.ModelAdmin):
    list_display = (
        'display_name_col',
        'article',
        'short_body',
        'is_approved',
        'parent',
        'created_at_jalali',
    )
    list_filter = ('is_approved', 'created_at', 'article')
    search_fields = ('body', 'author_name', 'user__full_name', 'user__phone_number', 'article__title')
    list_editable = ('is_approved',)
    list_select_related = ('article', 'user', 'parent')
    raw_id_fields = ('article', 'user', 'parent')
    readonly_fields = ('created_at', 'updated_at')
    actions = ('approve_comments', 'reject_comments')

    @admin.display(description='نویسنده')
    def display_name_col(self, obj):
        return obj.display_name

    @admin.display(description='متن دیدگاه')
    def short_body(self, obj):
        return obj.body[:55] + '…' if len(obj.body) > 55 else obj.body

    @admin.display(description='تاریخ ثبت', ordering='created_at')
    def created_at_jalali(self, obj):
        return format_datetime_jalali(obj.created_at)

    @admin.action(description='تأیید دیدگاه‌های انتخاب‌شده')
    def approve_comments(self, request, queryset):
        updated = queryset.update(is_approved=True)
        self.message_user(request, f'{updated} دیدگاه تأیید شد.')

    @admin.action(description='رد (عدم نمایش) دیدگاه‌های انتخاب‌شده')
    def reject_comments(self, request, queryset):
        updated = queryset.update(is_approved=False)
        self.message_user(request, f'{updated} دیدگاه رد شد.')


@admin.register(ArticleBookmark)
class ArticleBookmarkAdmin(admin.ModelAdmin):
    list_display = ('user', 'article', 'created_at')
    raw_id_fields = ('user', 'article')


@admin.register(ArticleLike)
class ArticleLikeAdmin(admin.ModelAdmin):
    list_display = ('article', 'user', 'session_key', 'created_at')
    raw_id_fields = ('user', 'article')
