from django.db import migrations
from django.utils.text import slugify


INITIAL_CATEGORIES = [
    {
        'title': 'دنیای عطر و ادکلن',
        'slug': 'دنیای-عطر-و-ادکلن',
        'description': 'اخبار، داستان‌های برندهای لوکس، تاریخچه عطرسازی و فرهنگ رایحه‌ها در جهان.',
        'seo_title': 'دنیای عطر و ادکلن | مجله عطر رایحا',
        'meta_description': 'تازه‌ترین مطالب درباره تاریخچه برندهای لوکس، اخبار عطرسازی و دنیای عطر و ادکلن در مجله رایحا.',
        'order': 1,
    },
    {
        'title': 'راهنمای خرید عطر',
        'slug': 'راهنمای-خرید-عطر',
        'description': 'نکات تخصصی برای انتخاب هوشمندانه، تشخیص عطر اصل از تقلبی و خرید ادکلن متناسب با سلیقه شما.',
        'seo_title': 'راهنمای خرید عطر اصل | مجله عطر رایحا',
        'meta_description': 'راهنمای کامل انتخاب و خرید عطر و ادکلن اصل، تشخیص اصالت کالا و نکات کاربردی پیش از خرید.',
        'order': 2,
    },
    {
        'title': 'معرفی عطرهای مردانه',
        'slug': 'معرفی-عطرهای-مردانه',
        'description': 'معرفی و نقد تخصصی محبوب‌ترین عطرها و ادکلن‌های مردانه کلاسیک، رسمی و روزمره.',
        'seo_title': 'معرفی بهترین عطرهای مردانه | مجله عطر رایحا',
        'meta_description': 'آشنایی با برترین و پرفروش‌ترین عطرهای مردانه، ماندگارترین ادکلن‌ها و پیشنهادهای شیک برای آقایان.',
        'order': 3,
    },
    {
        'title': 'معرفی عطرهای زنانه',
        'slug': 'معرفی-عطرهای-زنانه',
        'description': 'بررسی تخصصی عطرهای زنانه لوکس، جذاب و ماندگار برای استایل‌های مختلف.',
        'seo_title': 'معرفی بهترین عطرهای زنانه | مجله عطر رایحا',
        'meta_description': 'معرفی محبوب‌ترین عطرهای زنانه با رایحه‌های گلی، شیرین، خنک و لوکس در مجله تخصصی عطر رایحا.',
        'order': 4,
    },
    {
        'title': 'نت‌های عطر و رایحه‌شناسی',
        'slug': 'نتهای-عطر-و-رایحهشناسی',
        'description': 'آشنایی با هرم بویایی، نت‌های آغازی، میانی و پایانی و گروه‌های بویایی عطرها.',
        'seo_title': 'نت‌های عطر و رایحه‌شناسی | مجله عطر رایحا',
        'meta_description': 'آموزش کامل رایحه‌شناسی، هرم بویایی و معرفی نت‌های پرکاربرد مانند عود، ترنج، عنبر، وانیل و مشک.',
        'order': 5,
    },
    {
        'title': 'آموزش و نگهداری عطر',
        'slug': 'آموزش-و-نگهداری-عطر',
        'description': 'روش‌های اصولی افزایش ماندگاری عطر و نگهداری صحیح شیشه ادکلن در برابر نور و دما.',
        'seo_title': 'آموزش زدن و نگهداری عطر | مجله عطر رایحا',
        'meta_description': 'بهترین نقاط بدن برای زدن عطر، ترفندهای افزایش ماندگاری و اصول نگهداری صحیح عطر و ادکلن.',
        'order': 6,
    },
    {
        'title': 'عطرهای مناسب فصل',
        'slug': 'عطرهای-مناسب-فصل',
        'description': 'انتخاب بهترین رایحه‌های خنک تابستانی، گرم زمستانی و عطرهای دلنشین بهار و پاییز.',
        'seo_title': 'عطرهای مناسب هر فصل | مجله عطر رایحا',
        'meta_description': 'معرفی بهترین عطرهای فصل بهار، تابستان، پاییز و زمستان متناسب با آب‌وهوا و موقعیت‌های مختلف.',
        'order': 7,
    },
    {
        'title': 'مقایسه و بررسی عطرها',
        'slug': 'مقایسه-و-بررسی-عطرها',
        'description': 'مقایسه دقیق عملکرد، پخش بو، ماندگاری و ارزش خرید عطرهای مطرح و پرفروش.',
        'seo_title': 'مقایسه و نقد تخصصی عطرها | مجله عطر رایحا',
        'meta_description': 'بررسی موشکافانه و مقایسه عطرهای معروف از نظر ماندگاری، خط بو، رایحه و ارزش خرید.',
        'order': 8,
    },
]


def seed_categories(apps, schema_editor):
    MagazineCategory = apps.get_model('magazine', 'MagazineCategory')
    for item in INITIAL_CATEGORIES:
        slug = slugify(item['slug'], allow_unicode=True)
        MagazineCategory.objects.get_or_create(
            slug=slug,
            defaults={
                'title': item['title'],
                'description': item['description'],
                'seo_title': item['seo_title'],
                'meta_description': item['meta_description'],
                'order': item['order'],
                'is_active': True,
            },
        )


def unseed_categories(apps, schema_editor):
    MagazineCategory = apps.get_model('magazine', 'MagazineCategory')
    slugs = [slugify(item['slug'], allow_unicode=True) for item in INITIAL_CATEGORIES]
    MagazineCategory.objects.filter(slug__in=slugs).delete()


class Migration(migrations.Migration):
    dependencies = [
        ('magazine', '0001_initial'),
    ]

    operations = [
        migrations.RunPython(seed_categories, reverse_code=unseed_categories),
    ]
