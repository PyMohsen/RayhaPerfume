import re
from urllib.parse import unquote
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.urls import reverse
from django.utils.text import slugify
from django_ckeditor_5.fields import CKEditor5Field

class Gender(models.Model):
    """دسته‌بندی جنسیتی عطر: مردانه، زنانه، مشترک"""
    name = models.CharField(max_length=50, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    icon = models.ImageField(
        upload_to='categories/genders/',
        blank=True,
        null=True,
        verbose_name='آیکون'
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'جنسیت'
        verbose_name_plural = 'جنسیت‌ها'
        ordering = ['order']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return f"{reverse('products:list')}?gender={self.slug}"


class Season(models.Model):
    """فصل مناسب عطر: بهار، تابستان، پاییز، زمستان"""
    name = models.CharField(max_length=50, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    icon = models.ImageField(
        upload_to='categories/seasons/',
        blank=True,
        null=True,
        verbose_name='آیکون'
    )
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'فصل'
        verbose_name_plural = 'فصل‌ها'
        ordering = ['order']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)


class ScentFamily(models.Model):
    """
    گروه بویایی عطر
    مثال: شرقی، فوگره، گورمند، چوبی، گلی و...
    """
    name = models.CharField(max_length=100, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    color = models.CharField(
        max_length=7,
        default='#6B4C9A',
        verbose_name='رنگ نمایشی',
        help_text='کد رنگ HEX مثل #6B4C9A'
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')

    class Meta:
        verbose_name = 'گروه بویایی'
        verbose_name_plural = 'گروه‌های بویایی'
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)


class Nature(models.Model):
    """
    طبع عطر: گرم، خنک
    """
    name = models.CharField(max_length=50, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    icon = models.ImageField(
        upload_to='categories/natures/',
        blank=True,
        null=True,
        verbose_name='آیکون'
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'طبع'
        verbose_name_plural = 'طبع‌ها'
        ordering = ['order']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('products:by_nature', kwargs={'slug': self.slug})


class Taste(models.Model):
    """
    طعم عطر: شیرین، تلخ، تند
    """
    name = models.CharField(max_length=50, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    icon = models.ImageField(
        upload_to='categories/tastes/',
        blank=True,
        null=True,
        verbose_name='آیکون'
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'طعم'
        verbose_name_plural = 'طعم‌ها'
        ordering = ['order']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('products:by_taste', kwargs={'slug': self.slug})


class Scent(models.Model):
    """
    رایحه‌های عطر
    مثال: وانیلی، اسطوخودوس، آجیلی، بالزامیک و...
    """
    name = models.CharField(max_length=100, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    color = models.CharField(
        max_length=7,
        default='#D4A574',
        verbose_name='رنگ نمایشی',
        help_text='رنگ نوار نمایشی'
    )
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'رایحه'
        verbose_name_plural = 'رایحه‌ها'
        ordering = ['order']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)


class Note(models.Model):
    """
    نوت‌های عطر (مواد اولیه)
    مثال: وانیل، دارچین، لاوندر، فلفل صورتی و...
    """
    name = models.CharField(max_length=100, verbose_name='نام')
    slug = models.SlugField(unique=True, allow_unicode=True, blank=True, verbose_name='اسلاگ')
    image = models.ImageField(
        upload_to='notes/',
        blank=True,
        null=True,
        verbose_name='تصویر'
    )
    description = models.TextField(blank=True, verbose_name='توضیحات')

    class Meta:
        verbose_name = 'نوت'
        verbose_name_plural = 'نوت‌ها'
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        else:
            self.slug = slugify(unquote(self.slug), allow_unicode=True)
        super().save(*args, **kwargs)


class Perfume(models.Model):
    """مدل اصلی محصول عطر"""

    class Longevity(models.TextChoices):
        VERY_LOW = 'very_low', 'بسیار کم'
        LOW = 'low', 'کم'
        MODERATE = 'moderate', 'متوسط'
        HIGH = 'high', 'بالا'
        VERY_HIGH = 'very_high', 'بسیار بالا'

    class Sillage(models.TextChoices):
        INTIMATE = 'intimate', 'ملایم'
        MODERATE = 'moderate', 'متوسط'
        STRONG = 'strong', 'قوی'
        ENORMOUS = 'enormous', 'قوی و نافذ'

    name = models.CharField(max_length=200, verbose_name='نام عطر')
    name_en = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='نام انگلیسی عطر',
        help_text='نام انگلیسی عطر که برای اسلاگ لینک استفاده می‌شود'
    )
    slug = models.SlugField(
        max_length=250,
        unique=True,
        allow_unicode=True,
        blank=True,
        verbose_name='اسلاگ'
    )
    brand = models.CharField(max_length=200, verbose_name='برند')
    description = CKEditor5Field(verbose_name='توضیحات', config_name='extends')
    short_description = models.CharField(
        max_length=300,
        blank=True,
        verbose_name='توضیح کوتاه'
    )

    # Categories.
    gender = models.ForeignKey(
        Gender,
        on_delete=models.SET_NULL,
        null=True,
        related_name='perfumes',
        verbose_name='جنسیت'
    )
    seasons = models.ManyToManyField(
        Season,
        through='PerfumeSeasonScore',
        blank=True,
        related_name='perfumes',
        verbose_name='فصل‌ها'
    )
    scent_families = models.ManyToManyField(
        ScentFamily,
        blank=True,
        related_name='perfumes',
        verbose_name='گروه‌های بویایی'
    )
    nature = models.ForeignKey(
        Nature,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='perfumes',
        verbose_name='طبع'
    )
    natures = models.ManyToManyField(
        Nature,
        through='PerfumeNatureScore',
        blank=True,
        related_name='profile_perfumes',
        verbose_name='طبع‌ها',
    )
    tastes = models.ManyToManyField(
        Taste,
        through='PerfumeTasteScore',
        blank=True,
        related_name='perfumes',
        verbose_name='طعم‌ها'
    )
    scents = models.ManyToManyField(
        Scent,
        through='PerfumeScentScore',
        blank=True,
        related_name='perfumes',
        verbose_name='رایحه‌ها'
    )

    # Technical specifications.
    longevity = models.CharField(
        max_length=20,
        choices=Longevity.choices,
        default=Longevity.MODERATE,
        verbose_name='ماندگاری'
    )
    sillage = models.CharField(
        max_length=20,
        choices=Sillage.choices,
        default=Sillage.MODERATE,
        verbose_name='پراکندگی'
    )

    # Gender percentages.
    gender_male_percent = models.PositiveIntegerField(
        default=50,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        verbose_name='درصد مردانه',
        help_text='درصد مناسب بودن برای آقایان'
    )
    gender_female_percent = models.PositiveIntegerField(
        default=50,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        verbose_name='درصد زنانه',
        help_text='درصد مناسب بودن برای خانم‌ها'
    )

    # Fragrance notes.
    notes = models.ManyToManyField(
        Note,
        through='PerfumeNote',
        blank=True,
        verbose_name='نوت‌ها'
    )

    # Status.
    is_active = models.BooleanField(default=True, verbose_name='فعال')
    is_featured = models.BooleanField(default=False, verbose_name='محصول ویژه')
    views_count = models.PositiveIntegerField(default=0, verbose_name='تعداد بازدید')

    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ایجاد')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='تاریخ به‌روزرسانی')

    class Meta:
        verbose_name = 'عطر'
        verbose_name_plural = 'عطرها'
        ordering = ['-created_at']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            if self.name_en:
                self.slug = slugify(self.name_en)
            else:
                eng_words = re.findall(r'[a-zA-Z0-9]+', self.name)
                if eng_words:
                    self.slug = slugify(' '.join(eng_words))
                else:
                    self.slug = slugify(self.name, allow_unicode=True)
        else:
            unquoted_slug = unquote(self.slug)
            eng_words = re.findall(r'[a-zA-Z0-9]+', unquoted_slug)
            if eng_words:
                self.slug = slugify(' '.join(eng_words))
            else:
                self.slug = slugify(unquoted_slug, allow_unicode=True)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse('products:detail', kwargs={'slug': self.slug})

    @property
    def primary_image(self):
        """تصویر اصلی محصول"""
        if hasattr(self, '_prefetched_objects_cache') and 'images' in self._prefetched_objects_cache:
            for img in self.images.all():
                if img.is_primary:
                    return img
            images = list(self.images.all())
            return images[0] if images else None
        img = self.images.filter(is_primary=True).first()
        if not img:
            img = self.images.first()
        return img

    @property
    def secondary_image(self):
        """تصویر دوم محصول برای نمایش هنگام هاور روی کارت"""
        primary = self.primary_image
        if not primary:
            return None
        if hasattr(self, '_prefetched_objects_cache') and 'images' in self._prefetched_objects_cache:
            images = sorted(
                self.images.all(),
                key=lambda img: (not img.is_primary, img.order, img.pk or 0),
            )
            for img in images:
                if img.pk != primary.pk:
                    return img
            return None
        return self.images.exclude(pk=primary.pk).first()

    @property
    def min_price(self):
        """کمترین قیمت واریانت‌ها"""
        variant = self.variants.filter(stock__gt=0).order_by('price').first()
        return variant.price if variant else 0

    @property
    def max_price(self):
        """بیشترین قیمت واریانت‌ها"""
        variant = self.variants.order_by('-price').first()
        return variant.price if variant else 0

    @property
    def has_discount(self):
        """آیا تخفیف دارد؟"""
        return self.variants.filter(discount_percent__gt=0).exists()

    @property
    def max_discount(self):
        """بیشترین درصد تخفیف"""
        variant = self.variants.order_by('-discount_percent').first()
        return variant.discount_percent if variant else 0

    @property
    def variant_50(self):
        """واریانت ۵۰ میل محصول، یا در صورت عدم وجود، اولین واریانت"""
        variants = list(self.variants.all())
        for v in variants:
            if v.size == 50:
                return v
        return variants[0] if variants else None

    @property
    def default_variant(self):
        """
        واریانت پیش‌فرض برای نمایش در صفحه جزئیات:
        اگر ۵۰ میل موجود بود، ۵۰ میل
        در غیر این‌صورت اگر ۱۰۰ میل موجود بود، ۱۰۰ میل
        در غیر این‌صورت اولین واریانت موجود دیگر
        و در صورت عدم موجودی هیچ‌کدام، اولین واریانت
        """
        variants = list(self.variants.all())
        for v in variants:
            if v.size == 50 and v.is_available:
                return v
        for v in variants:
            if v.size == 100 and v.is_available:
                return v
        for v in variants:
            if v.is_available:
                return v
        return variants[0] if variants else None

    @property
    def display_variant(self):
        """
        واریانت نمایشی در کارت محصول و نتایج جستجو:
        اگر ۵۰ میل موجود بود، ۵۰ میل
        در غیر این‌صورت اگر ۱۰۰ میل موجود بود، ۱۰۰ میل
        در غیر این‌صورت هر واریانت موجود دیگر
        و اگر هیچ‌کدام موجود نبود، None
        """
        variants = list(self.variants.all())
        for v in variants:
            if v.size == 50 and v.is_available:
                return v
        for v in variants:
            if v.size == 100 and v.is_available:
                return v
        for v in variants:
            if v.is_available:
                return v
        return None

    @property
    def specs_volume(self):
        """
        حجم برای نمایش در جدول مشخصات:
        اگر ۵۰ میل موجود بود (یا هر دو حجم ۵۰ و ۱۰۰ میل موجود بود): 50 میلی لیتر
        در غیر این‌صورت اگر ۱۰۰ میل موجود بود: 100 میلی لیتر
        در غیر این‌صورت: ناموجود
        """
        variants = list(self.variants.all())
        if any(v.size == 50 and v.is_available for v in variants):
            return '50 میلی لیتر'
        if any(v.size == 100 and v.is_available for v in variants):
            return '100 میلی لیتر'
        return 'ناموجود'

    @property
    def volume_display(self):
        """نام مستعار برای specs_volume"""
        return self.specs_volume

    @property
    def is_available(self):
        """آیا موجود است؟"""
        if hasattr(self, '_prefetched_objects_cache') and 'variants' in self._prefetched_objects_cache:
            return any(v.stock > 0 for v in self.variants.all())
        return self.variants.filter(stock__gt=0).exists()

    @property
    def top_notes(self):
        """نوت‌های آغازی"""
        return self.perfume_notes.filter(category='top').select_related('note')

    @property
    def middle_notes(self):
        """نوت‌های میانی"""
        return self.perfume_notes.filter(category='middle').select_related('note')

    @property
    def base_notes(self):
        """نوت‌های پایانی"""
        return self.perfume_notes.filter(category='base').select_related('note')

    def increment_views(self):
        """افزایش تعداد بازدید"""
        self.views_count += 1
        self.save(update_fields=['views_count'])

    @property
    def seo_description(self):
        """توضیحات سئو و متای صفحه محصول (بین ۱۴۰ تا ۱۶۰ کاراکتر بدون تگ HTML)"""
        import re
        if self.short_description and self.short_description.strip():
            raw = self.short_description.strip()
        elif self.description and self.description.strip():
            clean_text = re.sub(r'<[^>]+>', ' ', str(self.description))
            raw = clean_text
        else:
            gender_txt = f" {self.gender.name}" if self.gender else ""
            brand_txt = f" از برند {self.brand}" if self.brand else ""
            raw = f"خرید آنلاین عطر{gender_txt} {self.name}{brand_txt} با ضمانت ۱۰۰٪ اصالت کالا، مشخصات کامل، نظرات کاربران و بهترین قیمت در فروشگاه عطر رایحا."

        clean = ' '.join(raw.split())
        if len(clean) > 155:
            clean = clean[:152].rstrip() + '...'
        return clean


class PerfumeAttributeScore(models.Model):
    percent = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        verbose_name='درصد',
        help_text='شدت این ویژگی از ۰ تا ۱۰۰. برای درصد نامشخص خالی بگذارید.',
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(percent__isnull=True) | models.Q(percent__gte=0, percent__lte=100),
                name='%(app_label)s_%(class)s_percent_range',
            ),
        ]


class PerfumeScentScore(PerfumeAttributeScore):
    perfume = models.ForeignKey(Perfume, on_delete=models.CASCADE, related_name='scent_scores')
    scent = models.ForeignKey(Scent, on_delete=models.CASCADE, related_name='+', verbose_name='رایحه')

    class Meta(PerfumeAttributeScore.Meta):
        abstract = False
        unique_together = ('perfume', 'scent')
        ordering = ('scent__order', 'scent__name')
        verbose_name = 'درصد رایحه'
        verbose_name_plural = 'درصد رایحه‌ها'


class PerfumeSeasonScore(PerfumeAttributeScore):
    perfume = models.ForeignKey(Perfume, on_delete=models.CASCADE, related_name='season_scores')
    season = models.ForeignKey(Season, on_delete=models.CASCADE, related_name='+', verbose_name='فصل')

    class Meta(PerfumeAttributeScore.Meta):
        abstract = False
        unique_together = ('perfume', 'season')
        ordering = ('season__order', 'season__name')
        verbose_name = 'درصد فصل'
        verbose_name_plural = 'درصد فصل‌ها'


class PerfumeTasteScore(PerfumeAttributeScore):
    perfume = models.ForeignKey(Perfume, on_delete=models.CASCADE, related_name='taste_scores')
    taste = models.ForeignKey(Taste, on_delete=models.CASCADE, related_name='+', verbose_name='طعم')

    class Meta(PerfumeAttributeScore.Meta):
        abstract = False
        unique_together = ('perfume', 'taste')
        ordering = ('taste__order', 'taste__name')
        verbose_name = 'درصد طعم'
        verbose_name_plural = 'درصد طعم‌ها'


class PerfumeNatureScore(PerfumeAttributeScore):
    perfume = models.ForeignKey(Perfume, on_delete=models.CASCADE, related_name='nature_scores')
    nature = models.ForeignKey(Nature, on_delete=models.CASCADE, related_name='+', verbose_name='طبع')

    class Meta(PerfumeAttributeScore.Meta):
        abstract = False
        unique_together = ('perfume', 'nature')
        ordering = ('nature__order', 'nature__name')
        verbose_name = 'درصد طبع'
        verbose_name_plural = 'درصد طبع‌ها'


class PerfumeNote(models.Model):
    """جدول واسط برای ارتباط عطر و نوت‌ها"""

    class NoteCategory(models.TextChoices):
        TOP = 'top', 'نوت آغازی'
        MIDDLE = 'middle', 'نوت میانی'
        BASE = 'base', 'نوت پایانی'

    perfume = models.ForeignKey(
        Perfume,
        on_delete=models.CASCADE,
        related_name='perfume_notes',
        verbose_name='عطر'
    )
    note = models.ForeignKey(
        Note,
        on_delete=models.CASCADE,
        related_name='perfume_notes',
        verbose_name='نوت'
    )
    category = models.CharField(
        max_length=10,
        choices=NoteCategory.choices,
        verbose_name='دسته‌بندی نوت'
    )
    order = models.PositiveIntegerField(default=0, verbose_name='ترتیب نمایش')

    class Meta:
        verbose_name = 'نوت عطر'
        verbose_name_plural = 'نوت‌های عطر'
        ordering = ['category', 'order']
        unique_together = ['perfume', 'note', 'category']

    def __str__(self):
        return f'{self.perfume.name} - {self.get_category_display()} - {self.note.name}'


class PerfumeVariant(models.Model):
    """واریانت‌های محصول (حجم‌های مختلف)"""

    SIZE_CHOICES = [
        (50, '۵۰ میلی‌لیتر'),
        (100, '۱۰۰ میلی‌لیتر'),
    ]

    perfume = models.ForeignKey(
        Perfume,
        on_delete=models.CASCADE,
        related_name='variants',
        verbose_name='عطر'
    )
    size = models.IntegerField(
        choices=SIZE_CHOICES,
        verbose_name='حجم (میلی‌لیتر)'
    )
    price = models.PositiveIntegerField(verbose_name='قیمت (تومان)')
    discount_percent = models.PositiveIntegerField(
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        verbose_name='درصد تخفیف',
        help_text='عدد بین ۰ تا ۱۰۰'
    )
    stock = models.PositiveIntegerField(
        default=0,
        verbose_name='موجودی'
    )
    sku = models.CharField(
        max_length=50,
        unique=True,
        verbose_name='کد محصول (SKU)'
    )

    class Meta:
        verbose_name = 'واریانت عطر'
        verbose_name_plural = 'واریانت‌های عطر'
        ordering = ['size']
        unique_together = ['perfume', 'size']
        constraints = [
            models.CheckConstraint(
                condition=models.Q(discount_percent__gte=0, discount_percent__lte=100),
                name='products_perfumevariant_discount_percent_range',
            ),
        ]

    def __str__(self):
        return f'{self.perfume.name} - {self.get_size_display()}'

    @property
    def final_price(self):
        """قیمت نهایی پس از تخفیف"""
        if self.discount_percent > 0:
            discount = (self.price * self.discount_percent) // 100
            return self.price - discount
        return self.price

    @property
    def discount_amount(self):
        """مبلغ تخفیف"""
        if self.discount_percent > 0:
            return (self.price * self.discount_percent) // 100
        return 0

    @property
    def is_available(self):
        """آیا موجود است؟"""
        return self.stock > 0


class PerfumeImage(models.Model):
    """تصاویر محصول"""
    perfume = models.ForeignKey(
        Perfume,
        on_delete=models.CASCADE,
        related_name='images',
        verbose_name='عطر'
    )
    image = models.ImageField(
        upload_to='perfumes/%Y/%m/',
        verbose_name='تصویر'
    )
    alt_text = models.CharField(
        max_length=200,
        blank=True,
        verbose_name='متن جایگزین'
    )
    is_primary = models.BooleanField(
        default=False,
        verbose_name='تصویر اصلی'
    )
    order = models.PositiveIntegerField(
        default=0,
        verbose_name='ترتیب نمایش'
    )

    class Meta:
        verbose_name = 'تصویر عطر'
        verbose_name_plural = 'تصاویر عطر'
        ordering = ['-is_primary', 'order']

    def __str__(self):
        return f'{self.perfume.name} - تصویر {self.order}'

    def save(self, *args, **kwargs):

        # Deactivate other primary images when one is selected.
        if self.is_primary:
            PerfumeImage.objects.filter(
                perfume=self.perfume,
                is_primary=True
            ).exclude(pk=self.pk).update(is_primary=False)
        super().save(*args, **kwargs)


class Wishlist(models.Model):
    """لیست علاقه‌مندی‌ها"""
    user = models.ForeignKey(
        'accounts.CustomUser',
        on_delete=models.CASCADE,
        related_name='wishlists',
        verbose_name='کاربر'
    )
    perfume = models.ForeignKey(
        Perfume,
        on_delete=models.CASCADE,
        related_name='wishlists',
        verbose_name='عطر'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ افزودن')

    class Meta:
        verbose_name = 'علاقه‌مندی'
        verbose_name_plural = 'علاقه‌مندی‌ها'
        unique_together = ['user', 'perfume']
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user} - {self.perfume.name}'


class Review(models.Model):
    """نظرات کاربران درباره عطرها"""
    user = models.ForeignKey(
        'accounts.CustomUser',
        on_delete=models.CASCADE,
        related_name='reviews',
        verbose_name='کاربر'
    )
    perfume = models.ForeignKey(
        Perfume,
        on_delete=models.CASCADE,
        related_name='reviews',
        verbose_name='عطر'
    )
    parent = models.ForeignKey(
        'self',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='replies',
        verbose_name='پاسخ به'
    )
    body = models.TextField(
        max_length=1000,
        verbose_name='متن نظر'
    )
    is_approved = models.BooleanField(
        default=False,
        verbose_name='تأیید شده'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ ثبت')
    updated_at = models.DateTimeField(auto_now=True, verbose_name='آخرین ویرایش')

    class Meta:
        verbose_name = 'نظر'
        verbose_name_plural = 'نظرات'
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.user} - {self.perfume.name} ({self.body[:30]}...)'

    @property
    def likes_count(self):
        """تعداد لایک‌ها"""
        return self.likes.count()


class ReviewLike(models.Model):
    """لایک نظرات"""
    user = models.ForeignKey(
        'accounts.CustomUser',
        on_delete=models.CASCADE,
        related_name='review_likes',
        verbose_name='کاربر'
    )
    review = models.ForeignKey(
        Review,
        on_delete=models.CASCADE,
        related_name='likes',
        verbose_name='نظر'
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ')

    class Meta:
        verbose_name = 'لایک نظر'
        verbose_name_plural = 'لایک‌های نظرات'
        unique_together = ['user', 'review']

    def __str__(self):
        return f'{self.user} ❤ {self.review}'
