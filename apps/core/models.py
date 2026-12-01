from urllib.parse import unquote

from django.db import models
from django.urls import reverse
from django.utils.text import slugify
from django_ckeditor_5.fields import CKEditor5Field


class SiteSettings(models.Model):
    """تنظیمات کلی سایت (Singleton)"""
    site_name = models.CharField(
        max_length=200,
        default='عطر رایحا',
        verbose_name='نام سایت'
    )
    logo = models.ImageField(
        upload_to='site/',
        blank=True,
        null=True,
        verbose_name='لوگو'
    )
    favicon = models.ImageField(
        upload_to='site/',
        blank=True,
        null=True,
        verbose_name='فاویکون'
    )
    phone = models.CharField(
        max_length=20,
        blank=True,
        verbose_name='شماره تماس'
    )
    email = models.EmailField(
        blank=True,
        verbose_name='ایمیل'
    )
    address = models.TextField(
        blank=True,
        verbose_name='آدرس'
    )
    instagram = models.URLField(
        blank=True,
        verbose_name='اینستاگرام'
    )
    telegram = models.URLField(
        blank=True,
        verbose_name='تلگرام'
    )
    whatsapp = models.CharField(
        max_length=20,
        blank=True,
        verbose_name='واتساپ'
    )
    about_text = CKEditor5Field(
        blank=True,
        config_name='extends',
        verbose_name='متن درباره ما'
    )
    shipping_info = models.TextField(
        blank=True,
        verbose_name='اطلاعات ارسال'
    )
    return_policy = CKEditor5Field(
        blank=True,
        config_name='extends',
        verbose_name='شرایط مرجوعی کالا'
    )

    # متا تگ‌ها
    meta_title = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='عنوان متا'
    )
    meta_description = models.TextField(
        blank=True,
        verbose_name='توضیحات متا'
    )

    class Meta:
        verbose_name = 'تنظیمات سایت'
        verbose_name_plural = 'تنظیمات سایت'

    def __str__(self):
        return self.site_name

    def save(self, *args, **kwargs):
        # فقط یک نمونه مجاز است (Singleton)
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class Slider(models.Model):
    """اسلایدر صفحه اصلی"""
    title = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='عنوان'
    )
    subtitle = models.CharField(
        max_length=300,
        blank=True,
        verbose_name='زیرعنوان'
    )
    image = models.ImageField(
        upload_to='sliders/',
        verbose_name='تصویر'
    )
    link = models.URLField(
        blank=True,
        verbose_name='لینک'
    )
    button_text = models.CharField(
        max_length=50,
        blank=True,
        default='مشاهده',
        verbose_name='متن دکمه'
    )
    is_active = models.BooleanField(default=True, verbose_name='فعال')
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب')

    class Meta:
        verbose_name = 'اسلایدر'
        verbose_name_plural = 'اسلایدرها'
        ordering = ['order']

    def __str__(self):
        return f"{self.pk} - {self.title}"


class FAQCategory(models.Model):
    """دسته‌بندی سؤالات متداول"""

    ICON_CHOICES = [
        ('sparkles', 'ستاره و درخشش'),
        ('truck', 'ارسال و تحویل'),
        ('shield-check', 'ضمانت و اصالت'),
        ('credit-card', 'پرداخت و مالی'),
        ('shopping-bag', 'سفارش و خرید'),
        ('refresh-cw', 'بازگشت و مرجوعی'),
        ('package', 'بسته‌بندی و مرسوله'),
        ('droplet', 'رایحه و نگهداری'),
        ('gift', 'هدیه و تخفیف'),
        ('headphones', 'پشتیبانی و مشاوره'),
        ('user', 'حساب کاربری'),
        ('help-circle', 'راهنما و عمومی'),
    ]

    title = models.CharField(max_length=200, verbose_name='عنوان دسته‌بندی')
    slug = models.SlugField(
        max_length=220,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='شناسه URL',
    )
    description = models.TextField(blank=True, verbose_name='توضیح اختیاری')
    icon = models.CharField(
        max_length=100,
        blank=True,
        default='sparkles',
        verbose_name='آیکون دسته‌بندی',
        help_text='نام آیکون پیش‌فرض یا ایموجی دلخواه',
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='فعال')
    order = models.PositiveIntegerField(default=0, db_index=True, verbose_name='اولویت نمایش')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='تاریخ ویرایش')

    class Meta:
        verbose_name = 'دسته‌بندی سؤالات متداول'
        verbose_name_plural = 'دسته‌بندی‌های سؤالات متداول'
        ordering = ['order', 'id']

    def __str__(self):
        return self.title

    def _build_unique_slug(self, source_value):
        base_slug = slugify(unquote(source_value or ''), allow_unicode=True) or 'faq-category'
        slug = base_slug
        counter = 1
        while FAQCategory.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug = f'{base_slug}-{counter}'
            counter += 1
        return slug

    def clean(self):
        super().clean()
        if not self.slug and self.title:
            self.slug = self._build_unique_slug(self.title)
        elif self.slug:
            normalized = slugify(unquote(self.slug), allow_unicode=True)
            if not normalized and self.title:
                self.slug = self._build_unique_slug(self.title)
            else:
                self.slug = normalized

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self._build_unique_slug(self.title)
        else:
            normalized = slugify(unquote(self.slug), allow_unicode=True)
            self.slug = normalized or self._build_unique_slug(self.title)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return f"{reverse('core:faq')}#category-{self.slug}"


class FAQ(models.Model):
    """سؤالات متداول"""
    category = models.ForeignKey(
        FAQCategory,
        on_delete=models.CASCADE,
        related_name='faqs',
        verbose_name='دسته‌بندی',
    )
    question = models.CharField(max_length=500, verbose_name='متن سؤال')
    answer = CKEditor5Field(config_name='default', verbose_name='متن پاسخ')
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='وضعیت انتشار')
    order = models.PositiveIntegerField(default=0, db_index=True, verbose_name='اولویت نمایش')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='تاریخ ویرایش')

    class Meta:
        verbose_name = 'سؤال متداول'
        verbose_name_plural = 'سؤالات متداول'
        ordering = ['order', 'id']

    def __str__(self):
        return self.question


class ContactMessage(models.Model):
    """پیام‌های تماس با ما"""
    name = models.CharField(max_length=150, verbose_name='نام')
    phone = models.CharField(max_length=11, verbose_name='شماره تماس')
    email = models.EmailField(blank=True, verbose_name='ایمیل')
    subject = models.CharField(max_length=200, verbose_name='موضوع')
    message = models.TextField(verbose_name='پیام')
    is_read = models.BooleanField(default=False, verbose_name='خوانده شده')
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ارسال')

    class Meta:
        verbose_name = 'پیام تماس'
        verbose_name_plural = 'پیام‌های تماس'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.name} - {self.subject}'
