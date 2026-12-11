"""مدل‌های دیتابیس مجله تخصصی عطر رایحا."""

from urllib.parse import unquote

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from .image_utils import read_image_dimensions
from .services import (
    estimate_reading_time,
    extract_perfume_ids_from_html,
    extract_plain_text,
    sanitize_magazine_html,
)

RESERVED_ARTICLE_SLUGS = frozenset({
    'category',
    'tag',
    'author',
    'search',
    'articles',
    'preview',
    'api',
    'bookmarks',
    'comments',
})


def _build_unique_slug(model_cls, instance, source_value, fallback='item', reserved=None):
    """ساخت اسلاگ یکتا با پشتیبانی از حروف فارسی و انگلیسی."""
    reserved = reserved or set()
    base_slug = slugify(unquote(source_value or ''), allow_unicode=True) or fallback
    candidate = base_slug
    counter = 1
    while (
        candidate in reserved
        or model_cls.objects.filter(slug=candidate).exclude(pk=instance.pk).exists()
    ):
        candidate = f'{base_slug}-{counter}'
        counter += 1
    return candidate


def _normalize_manual_slug(raw_slug):
    """نرمال‌سازی اسلاگ واردشده توسط کاربر بدون حذف اسلاگ فارسی."""
    return slugify(unquote(raw_slug or ''), allow_unicode=True)


class Author(models.Model):
    """نویسندگان مجله عطر رایحا."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='magazine_author',
        verbose_name='حساب کاربری مرتبط',
    )
    name = models.CharField(max_length=150, verbose_name='نام نویسنده')
    slug = models.SlugField(
        max_length=180,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='اسلاگ',
    )
    role_title = models.CharField(
        max_length=120,
        blank=True,
        verbose_name='عنوان تخصصی',
        help_text='مثال: کارشناس رایحه و سردبیر مجله',
    )
    avatar = models.ImageField(
        upload_to='magazine/authors/',
        blank=True,
        null=True,
        verbose_name='تصویر پروفایل',
    )
    bio = models.TextField(blank=True, verbose_name='بیوگرافی')
    instagram = models.URLField(blank=True, verbose_name='لینک اینستاگرام')
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='فعال')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین ویرایش')

    class Meta:
        verbose_name = 'نویسنده مجله'
        verbose_name_plural = 'نویسندگان مجله'
        ordering = ['name', 'id']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if not self.slug and self.name:
            self.slug = _build_unique_slug(Author, self, self.name, fallback='author')
        elif self.slug:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(Author, self, self.name, fallback='author')

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _build_unique_slug(Author, self, self.name, fallback='author')
        else:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(Author, self, self.name, fallback='author')
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('magazine:author_detail', kwargs={'slug': self.slug})


class MagazineCategory(models.Model):
    """دسته‌بندی تخصصی مقالات مجله عطر."""

    title = models.CharField(max_length=150, verbose_name='عنوان دسته‌بندی')
    slug = models.SlugField(
        max_length=180,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='اسلاگ',
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')
    image = models.ImageField(
        upload_to='magazine/categories/',
        blank=True,
        null=True,
        verbose_name='تصویر دسته‌بندی',
    )
    image_alt = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='متن جایگزین تصویر',
    )
    seo_title = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='عنوان سئو (SEO Title)',
    )
    meta_description = models.TextField(
        max_length=320,
        blank=True,
        verbose_name='توضیحات متا (Meta Description)',
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='فعال')
    order = models.PositiveIntegerField(default=0, db_index=True, verbose_name='ترتیب نمایش')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین ویرایش')

    class Meta:
        verbose_name = 'دسته‌بندی مجله'
        verbose_name_plural = 'دسته‌بندی‌های مجله'
        ordering = ['order', 'id']

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if not self.slug and self.title:
            self.slug = _build_unique_slug(MagazineCategory, self, self.title, fallback='category')
        elif self.slug:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(
                MagazineCategory, self, self.title, fallback='category'
            )

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _build_unique_slug(MagazineCategory, self, self.title, fallback='category')
        else:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(
                MagazineCategory, self, self.title, fallback='category'
            )
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('magazine:category_detail', kwargs={'slug': self.slug})

    @property
    def effective_seo_title(self):
        return (self.seo_title or '').strip() or f'{self.title} | مجله عطر رایحا'

    @property
    def effective_meta_description(self):
        if self.meta_description and self.meta_description.strip():
            return self.meta_description.strip()
        if self.description and self.description.strip():
            txt = ' '.join(self.description.split())
            return txt[:152].rstrip() + '...' if len(txt) > 155 else txt
        return f'مجموعه مقالات تخصصی {self.title} در مجله عطر رایحا؛ راهنما، بررسی و آموزش‌های دنیای عطر و ادکلن.'


class Tag(models.Model):
    """برچسب‌های مقالات مجله."""

    name = models.CharField(max_length=100, unique=True, verbose_name='نام برچسب')
    slug = models.SlugField(
        max_length=140,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='اسلاگ',
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')
    seo_title = models.CharField(max_length=200, blank=True, verbose_name='عنوان سئو')
    meta_description = models.TextField(max_length=320, blank=True, verbose_name='توضیحات متا')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')

    class Meta:
        verbose_name = 'برچسب مقاله'
        verbose_name_plural = 'برچسب‌های مجله'
        ordering = ['name']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if not self.slug and self.name:
            self.slug = _build_unique_slug(Tag, self, self.name, fallback='tag')
        elif self.slug:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(Tag, self, self.name, fallback='tag')

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = _build_unique_slug(Tag, self, self.name, fallback='tag')
        else:
            normalized = _normalize_manual_slug(self.slug)
            self.slug = normalized or _build_unique_slug(Tag, self, self.name, fallback='tag')
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('magazine:tag_detail', kwargs={'slug': self.slug})

    @property
    def effective_seo_title(self):
        return (self.seo_title or '').strip() or f'مقالات با برچسب {self.name} | مجله عطر رایحا'

    @property
    def effective_meta_description(self):
        if self.meta_description and self.meta_description.strip():
            return self.meta_description.strip()
        if self.description and self.description.strip():
            txt = ' '.join(self.description.split())
            return txt[:152].rstrip() + '...' if len(txt) > 155 else txt
        return f'مطالعه مقالات مرتبط با {self.name} در مجله تخصصی عطر و ادکلن رایحا.'


class ArticleQuerySet(models.QuerySet):
    """کوئری‌ست اختصاصی مقالات جهت فیلتر دقیق انتشار و زمان‌بندی."""

    def published(self):
        now = timezone.now()
        return self.filter(
            Q(status=Article.Status.PUBLISHED, published_at__isnull=True)
            | Q(status=Article.Status.PUBLISHED, published_at__lte=now)
            | Q(status=Article.Status.SCHEDULED, published_at__lte=now)
        )

    def indexable(self):
        return self.published().filter(allow_index=True)


class ArticleManager(models.Manager):
    """منیجر اختصاصی مقالات مجله."""

    def get_queryset(self):
        return ArticleQuerySet(self.model, using=self._db)

    def published(self):
        return self.get_queryset().published()

    def indexable(self):
        return self.get_queryset().indexable()


class Article(models.Model):
    """مدل اصلی مقاله مجله عطر رایحا."""

    class Status(models.TextChoices):
        DRAFT = 'draft', 'پیش‌نویس'
        PUBLISHED = 'published', 'منتشر شده'
        SCHEDULED = 'scheduled', 'زمان‌بندی شده'
        ARCHIVED = 'archived', 'آرشیو شده'

    title = models.CharField(max_length=250, verbose_name='عنوان مقاله')
    slug = models.SlugField(
        max_length=280,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='اسلاگ URL',
        help_text='در صورت خالی ماندن، به‌صورت خودکار از عنوان ساخته می‌شود (فارسی یا انگلیسی).',
    )
    excerpt = models.TextField(
        max_length=500,
        blank=True,
        verbose_name='خلاصه مقاله',
        help_text='توضیح کوتاه برای کارت مقاله و ابتدای صفحه.',
    )
    content = models.TextField(verbose_name='محتوای مقاله')

    featured_image = models.ImageField(
        upload_to='magazine/articles/%Y/%m/',
        blank=True,
        null=True,
        verbose_name='تصویر شاخص',
    )
    featured_image_alt = models.CharField(
        max_length=220,
        blank=True,
        verbose_name='متن جایگزین تصویر شاخص (Alt Text)',
    )
    featured_image_width = models.PositiveIntegerField(null=True, blank=True, editable=False)
    featured_image_height = models.PositiveIntegerField(null=True, blank=True, editable=False)

    category = models.ForeignKey(
        MagazineCategory,
        on_delete=models.SET_NULL,
        null=True,
        related_name='articles',
        verbose_name='دسته‌بندی',
    )
    tags = models.ManyToManyField(
        Tag,
        blank=True,
        related_name='articles',
        verbose_name='برچسب‌ها',
    )
    author = models.ForeignKey(
        Author,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='articles',
        verbose_name='نویسنده',
    )
    related_perfumes = models.ManyToManyField(
        'products.Perfume',
        blank=True,
        related_name='magazine_articles',
        verbose_name='عطرهای مرتبط تکمیلی',
        help_text='علاوه بر کارت‌های عطر داخل متن، می‌توانید محصولات مرتبط دیگری هم انتخاب کنید.',
    )

    # تنظیمات انتشار و نمایش
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
        verbose_name='وضعیت انتشار',
    )
    published_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name='تاریخ و زمان انتشار',
    )
    is_featured = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name='مقاله ویژه (منتخب)',
    )
    is_recommended = models.BooleanField(
        default=False,
        db_index=True,
        verbose_name='مقاله پیشنهادی',
    )
    reading_time_override = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name='زمان مطالعه دستی (دقیقه)',
        help_text='در صورت خالی بودن، زمان مطالعه به‌صورت خودکار از متن محاسبه می‌شود.',
    )
    estimated_reading_time = models.PositiveIntegerField(
        default=1,
        editable=False,
        verbose_name='زمان مطالعه (دقیقه)',
    )
    views_count = models.PositiveIntegerField(
        default=0,
        db_index=True,
        verbose_name='تعداد بازدید',
    )
    allow_comments = models.BooleanField(
        default=True,
        verbose_name='امکان ثبت دیدگاه',
    )

    # فیلدهای مستقل سئو (SEO)
    seo_title = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='عنوان سئو (SEO Title)',
    )
    meta_description = models.TextField(
        max_length=320,
        blank=True,
        verbose_name='توضیحات متا (Meta Description)',
    )
    focus_keyword = models.CharField(
        max_length=120,
        blank=True,
        verbose_name='کلمه کلیدی کانونی (Focus Keyword)',
    )
    canonical_url = models.URLField(
        blank=True,
        verbose_name='آدرس کانونیکال (Canonical URL)',
        help_text='در صورت خالی بودن، به‌صورت خودکار نشانی اصلی مقاله ثبت می‌شود.',
    )
    og_title = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='عنوان Open Graph',
    )
    og_description = models.TextField(
        max_length=320,
        blank=True,
        verbose_name='توضیحات Open Graph',
    )
    og_image = models.ImageField(
        upload_to='magazine/og/%Y/%m/',
        blank=True,
        null=True,
        verbose_name='تصویر Open Graph',
    )
    allow_index = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name='اجازه ایندکس (Index)',
        help_text='در صورت غیرفعال بودن، برچسب noindex روی صفحه اعمال می‌شود.',
    )

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین به‌روزرسانی')

    objects = ArticleManager()

    class Meta:
        verbose_name = 'مقاله'
        verbose_name_plural = 'مقالات'
        ordering = ['-published_at', '-created_at']
        indexes = [
            models.Index(fields=['status', 'published_at'], name='mag_art_status_pub_idx'),
            models.Index(fields=['is_featured', 'status'], name='mag_art_feat_status_idx'),
            models.Index(fields=['is_recommended', 'status'], name='mag_art_rec_status_idx'),
        ]

    def __str__(self):
        return self.title

    def clean(self):
        super().clean()
        if not self.slug and self.title:
            self.slug = _build_unique_slug(
                Article, self, self.title, fallback='article', reserved=RESERVED_ARTICLE_SLUGS
            )
        elif self.slug:
            normalized = _normalize_manual_slug(self.slug)
            if not normalized:
                self.slug = _build_unique_slug(
                    Article, self, self.title, fallback='article', reserved=RESERVED_ARTICLE_SLUGS
                )
            else:
                if normalized in RESERVED_ARTICLE_SLUGS:
                    raise ValidationError({
                        'slug': 'این اسلاگ جزو مسیرهای رزروشده سیستم است. لطفاً اسلاگ دیگری انتخاب کنید.'
                    })
                self.slug = normalized

        if self.status == self.Status.SCHEDULED and not self.published_at:
            raise ValidationError({
                'published_at': 'برای انتشار زمان‌بندی‌شده، تعیین تاریخ و زمان انتشار الزامی است.'
            })

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        # برای عملیات سبک مانند افزایش views_count فقط فیلدهای مورد نظر آپدیت شوند
        if update_fields and set(update_fields) <= {'views_count'}:
            super().save(*args, **kwargs)
            return

        if not self.slug:
            self.slug = _build_unique_slug(
                Article, self, self.title, fallback='article', reserved=RESERVED_ARTICLE_SLUGS
            )
        else:
            normalized = _normalize_manual_slug(self.slug)
            if not normalized or normalized in RESERVED_ARTICLE_SLUGS:
                self.slug = _build_unique_slug(
                    Article, self, self.title, fallback='article', reserved=RESERVED_ARTICLE_SLUGS
                )
            else:
                self.slug = normalized

        if self.status == self.Status.PUBLISHED and not self.published_at:
            self.published_at = timezone.now()

        # پاک‌سازی HTML برای جلوگیری از XSS و محاسبه خودکار زمان مطالعه
        self.content = sanitize_magazine_html(self.content)
        if self.reading_time_override:
            self.estimated_reading_time = max(1, int(self.reading_time_override))
        else:
            self.estimated_reading_time = estimate_reading_time(self.content)

        # ذخیره ابعاد تصویر شاخص برای جلوگیری از CLS
        if self.featured_image:
            w, h = read_image_dimensions(self.featured_image)
            self.featured_image_width = w
            self.featured_image_height = h
        else:
            self.featured_image_width = None
            self.featured_image_height = None

        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('magazine:article_detail', kwargs={'slug': self.slug})

    @property
    def is_visible_to_public(self):
        now = timezone.now()
        if self.status == self.Status.PUBLISHED:
            return self.published_at is None or self.published_at <= now
        if self.status == self.Status.SCHEDULED:
            return self.published_at is not None and self.published_at <= now
        return False

    @property
    def reading_time(self):
        return self.reading_time_override or self.estimated_reading_time or 1

    @property
    def effective_seo_title(self):
        return (self.seo_title or '').strip() or self.title

    @property
    def effective_meta_description(self):
        if self.meta_description and self.meta_description.strip():
            return self.meta_description.strip()
        if self.excerpt and self.excerpt.strip():
            txt = ' '.join(self.excerpt.split())
        else:
            txt = extract_plain_text(self.content)
        if not txt:
            return f'{self.title} در مجله تخصصی عطر رایحا.'
        return txt[:152].rstrip() + '...' if len(txt) > 155 else txt

    @property
    def effective_og_title(self):
        return (self.og_title or '').strip() or self.effective_seo_title

    @property
    def effective_og_description(self):
        return (self.og_description or '').strip() or self.effective_meta_description

    @property
    def effective_og_image(self):
        if self.og_image:
            return self.og_image
        return self.featured_image

    @property
    def effective_featured_alt(self):
        return (self.featured_image_alt or '').strip() or self.title

    @property
    def robots_content(self):
        return 'index, follow' if self.allow_index else 'noindex, follow'

    def get_canonical_url(self):
        if self.canonical_url and self.canonical_url.strip():
            return self.canonical_url.strip()
        domain = getattr(settings, 'SITE_DOMAIN', 'rayhaperfume.ir')
        return f'https://{domain}{self.get_absolute_url()}'

    def get_embedded_perfume_ids(self):
        return extract_perfume_ids_from_html(self.content)


class ArticleSource(models.Model):
    """منابع و مراجع تخصصی مقاله."""

    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        related_name='sources',
        verbose_name='مقاله',
    )
    title = models.CharField(max_length=250, verbose_name='عنوان منبع')
    url = models.URLField(blank=True, verbose_name='لینک منبع (اختیاری)')
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'منبع مقاله'
        verbose_name_plural = 'منابع و مراجع مقاله'
        ordering = ['order', 'id']

    def __str__(self):
        return self.title


class ArticleComment(models.Model):
    """دیدگاه‌های کاربران در مقالات مجله."""

    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        related_name='comments',
        verbose_name='مقاله',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='magazine_comments',
        verbose_name='کاربر',
    )
    author_name = models.CharField(
        max_length=120,
        blank=True,
        verbose_name='نام نمایشی نویسنده دیدگاه',
    )
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='replies',
        verbose_name='پاسخ به',
    )
    body = models.TextField(max_length=1500, verbose_name='متن دیدگاه')
    is_approved = models.BooleanField(default=False, db_index=True, verbose_name='تأیید شده')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ثبت')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین ویرایش')

    class Meta:
        verbose_name = 'دیدگاه مقاله'
        verbose_name_plural = 'دیدگاه‌های مقالات'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.display_name} - {self.article.title[:35]}'

    def clean(self):
        super().clean()
        if not self.user_id and not (self.author_name or '').strip():
            raise ValidationError('نام نویسنده دیدگاه الزامی است.')

    @property
    def display_name(self):
        if self.user:
            return self.user.get_full_name()
        return self.author_name.strip() or 'کاربر مهمان'


class ArticleLike(models.Model):
    """لایک / پسندیدن مقاله توسط کاربران."""

    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        related_name='likes',
        verbose_name='مقاله',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='magazine_likes',
        verbose_name='کاربر',
    )
    session_key = models.CharField(
        max_length=64,
        blank=True,
        verbose_name='کلید نشست',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ')

    class Meta:
        verbose_name = 'لایک مقاله'
        verbose_name_plural = 'لایک‌های مقالات'
        constraints = [
            models.UniqueConstraint(
                fields=['article', 'user'],
                condition=Q(user__isnull=False),
                name='unique_article_like_per_user',
            ),
            models.UniqueConstraint(
                fields=['article', 'session_key'],
                condition=Q(user__isnull=True) & ~Q(session_key=''),
                name='unique_article_like_per_session',
            ),
        ]

    def __str__(self):
        who = self.user or self.session_key
        return f'{who} ♥ {self.article.title}'


class ArticleBookmark(models.Model):
    """ذخیره مقاله در لیست مطالعه کاربر."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='magazine_bookmarks',
        verbose_name='کاربر',
    )
    article = models.ForeignKey(
        Article,
        on_delete=models.CASCADE,
        related_name='bookmarks',
        verbose_name='مقاله',
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ذخیره')

    class Meta:
        verbose_name = 'مقاله ذخیره‌شده'
        verbose_name_plural = 'مقالات ذخیره‌شده'
        unique_together = ['user', 'article']
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user} - {self.article.title}'
