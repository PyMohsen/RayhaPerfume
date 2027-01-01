import hashlib
import hmac
import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models, transaction
from django.utils import timezone

from .managers import CustomUserManager

class CustomUser(AbstractBaseUser, PermissionsMixin):
    """
    مدل کاربر سفارشی
    از شماره موبایل به عنوان شناسه اصلی استفاده می‌کند
    """
    phone_number = models.CharField(
        max_length=11,
        unique=True,
        verbose_name='شماره موبایل',
        help_text='شماره موبایل ۱۱ رقمی (مثال: 09123456789)'
    )
    full_name = models.CharField(
        max_length=150,
        blank=True,
        verbose_name='نام و نام خانوادگی'
    )
    email = models.EmailField(
        blank=True,
        null=True,
        verbose_name='ایمیل'
    )
    avatar = models.ImageField(
        upload_to='avatars/',
        blank=True,
        null=True,
        verbose_name='تصویر پروفایل'
    )

    # Profile address information.
    address = models.TextField(
        blank=True,
        verbose_name='آدرس'
    )
    postal_code = models.CharField(
        max_length=10,
        blank=True,
        verbose_name='کد پستی'
    )
    city = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='شهر'
    )
    province = models.CharField(
        max_length=100,
        blank=True,
        verbose_name='استان'
    )

    is_active = models.BooleanField(default=True, verbose_name='فعال')
    is_staff = models.BooleanField(default=False, verbose_name='دسترسی ادمین')
    date_joined = models.DateTimeField(auto_now_add=True, verbose_name='تاریخ عضویت')

    objects = CustomUserManager()

    USERNAME_FIELD = 'phone_number'
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = 'کاربر'
        verbose_name_plural = 'کاربران'
        ordering = ['-date_joined']

    def __str__(self):
        return self.full_name or self.phone_number

    def get_full_name(self):
        return self.full_name or self.phone_number

    def get_short_name(self):
        if self.full_name:
            return self.full_name.split(' ')[0]
        return self.phone_number


def mask_phone_number(phone_number):
    """Mask a phone number before it is written to logs or string representations."""
    value = str(phone_number or '')
    if len(value) <= 4:
        return '*' * len(value)
    return f'{"*" * (len(value) - 4)}{value[-4:]}'


class OTPCode(models.Model):
    """
    مدل کد یکبار مصرف (OTP)
    برای احراز هویت با شماره موبایل
    کد تأیید فقط به صورت هش (HMAC-SHA256) در پایگاه داده ذخیره می‌شود
    """
    MAX_ATTEMPTS = 5

    phone_number = models.CharField(
        max_length=11,
        verbose_name='شماره موبایل'
    )
    code = models.CharField(
        max_length=128,
        verbose_name='هش کد تأیید'
    )
    attempts = models.PositiveSmallIntegerField(
        default=0,
        verbose_name='تعداد تلاش ناموفق'
    )
    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name='زمان ایجاد'
    )
    expires_at = models.DateTimeField(
        verbose_name='زمان انقضا'
    )
    is_used = models.BooleanField(
        default=False,
        verbose_name='استفاده شده'
    )

    class Meta:
        verbose_name = 'کد تأیید'
        verbose_name_plural = 'کدهای تأیید'
        ordering = ['-created_at']

    def __str__(self):
        return f'کد تأیید #{self.pk}'

    def save(self, *args, **kwargs):
        if not self.code:
            raw_code = self.generate_code()
            self.code = self.hash_code(self.phone_number, raw_code)
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(minutes=2)
        super().save(*args, **kwargs)

    @staticmethod
    def generate_code():
        """تولید کد ۵ رقمی تصادفی"""
        return str(secrets.randbelow(90000) + 10000)

    @staticmethod
    def hash_code(phone_number, raw_code):
        """تولید هش HMAC-SHA256 از کد OTP با کلید SECRET_KEY پروژه"""
        message = f'{phone_number}:{raw_code}'.encode('utf-8')
        key = settings.SECRET_KEY.encode('utf-8')
        return hmac.new(key, message, hashlib.sha256).hexdigest()

    def check_code(self, raw_code):
        """مقایسه امن (constant-time) کد ورودی با هش ذخیره‌شده"""
        expected_hash = self.hash_code(self.phone_number, raw_code)
        return hmac.compare_digest(self.code, expected_hash)

    @property
    def is_expired(self):
        """بررسی انقضای کد"""
        return timezone.now() > self.expires_at

    @property
    def is_valid(self):
        """بررسی معتبر بودن کد"""
        return (
            not self.is_used
            and not self.is_expired
            and self.attempts < self.MAX_ATTEMPTS
        )

    @classmethod
    def create_otp(cls, phone_number):
        """
        ایجاد و ارسال کد OTP جدید
        کدهای قبلی را غیرفعال می‌کند و (otp, sent) برمی‌گرداند
        """
        raw_code = cls.generate_code()
        code_hash = cls.hash_code(phone_number, raw_code)

        with transaction.atomic():
            cls.objects.filter(
                phone_number=phone_number,
                is_used=False
            ).update(is_used=True)

            otp = cls.objects.create(
                phone_number=phone_number,
                code=code_hash,
            )

        sent = bool(cls.send_otp(phone_number, raw_code))
        if not sent:
            cls.objects.filter(pk=otp.pk, is_used=False).update(is_used=True)
            otp.is_used = True

        return otp, sent

    @classmethod
    def verify_and_consume(cls, phone_number, raw_code):
        """
        اعتبارسنجی و مصرف اتمیک جدیدترین کد OTP فعال برای شماره موبایل
        خروجی: 'valid' | 'expired' | 'too_many_attempts' | 'invalid'
        """
        now = timezone.now()
        with transaction.atomic():
            otp = (
                cls.objects.select_for_update()
                .filter(phone_number=phone_number, is_used=False)
                .order_by('-created_at')
                .first()
            )
            if not otp:
                return 'invalid'

            if now > otp.expires_at:
                cls.objects.filter(pk=otp.pk, is_used=False).update(is_used=True)
                return 'expired'

            if otp.attempts >= cls.MAX_ATTEMPTS:
                cls.objects.filter(pk=otp.pk, is_used=False).update(is_used=True)
                return 'too_many_attempts'

            if otp.check_code(raw_code):
                updated = cls.objects.filter(
                    pk=otp.pk,
                    is_used=False,
                    expires_at__gte=now,
                ).update(is_used=True)
                return 'valid' if updated == 1 else 'invalid'

            new_attempts = otp.attempts + 1
            update_kwargs = {'attempts': new_attempts}
            if new_attempts >= cls.MAX_ATTEMPTS:
                update_kwargs['is_used'] = True
            cls.objects.filter(pk=otp.pk, is_used=False).update(**update_kwargs)
            if new_attempts >= cls.MAX_ATTEMPTS:
                return 'too_many_attempts'
            return 'invalid'

    @staticmethod
    def send_otp(phone_number, code):
        """
        ارسال کد OTP از طریق SMS
        """
        import requests
        import logging
        from django.conf import settings

        logger = logging.getLogger(__name__)
        masked_phone = mask_phone_number(phone_number)

        # Local development only. Never print OTP values in test or production.
        if getattr(settings, 'OTP_CONSOLE_DEBUG', False):
            print(f'\n{"="*40}')
            print(f'  OTP Code for {masked_phone}: {code}')
            print(f'{"="*40}\n')

        api_key = getattr(settings, 'SMS_API_KEY', '')
        template_id = getattr(settings, 'SMS_TEMPLATE_ID', '')

        if not api_key or not template_id or api_key == 'your-sms-api-key' or template_id == 'your-template-id':
            logger.warning("تنظیمات SMS.ir (SMS_API_KEY یا SMS_TEMPLATE_ID) به درستی در فایل .env تعریف نشده است. پیامک ارسال نشد.")
            return False

        url = "https://api.sms.ir/v1/send/verify"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "x-api-key": api_key,
        }
        payload = {
            "mobile": phone_number,
            "templateId": int(template_id),
            "parameters": [
                {
                    "name": "Code",
                    "value": str(code)
                }
            ]
        }

        try:
            response = requests.post(url, json=payload, headers=headers, timeout=10)
            response_json = response.json()

            if response.status_code == 200 and response_json.get('status') == 1:
                logger.info(f"کد تأیید با موفقیت به شماره {masked_phone} ارسال شد. شناسه پیام: {response_json.get('data')}")
                return True
            else:
                logger.error(
                    f"خطا در ارسال پیامک به شماره {masked_phone}. "
                    f"کد وضعیت: {response.status_code}، پاسخ سرور: {response_json}"
                )
                return False
        except requests.exceptions.RequestException as e:
            logger.error(f"خطای شبکه در ارسال پیامک به شماره {masked_phone}: {str(e)}")
            return False
        except Exception as e:
            logger.error(f"خطای غیرمنتظره در ارسال پیامک به شماره {masked_phone}: {str(e)}")
            return False


class UserAddress(models.Model):
    """
    مدل آدرس‌های کاربر
    هر کاربر می‌تواند چند آدرس داشته باشد
    """
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='addresses',
        verbose_name='کاربر'
    )
    title = models.CharField(
        max_length=100,
        verbose_name='عنوان آدرس',
        help_text='مثال: خانه، محل کار'
    )
    full_name = models.CharField(
        max_length=150,
        verbose_name='نام گیرنده'
    )
    phone_number = models.CharField(
        max_length=11,
        verbose_name='شماره تماس'
    )
    province = models.CharField(
        max_length=100,
        verbose_name='استان'
    )
    city = models.CharField(
        max_length=100,
        verbose_name='شهر'
    )
    address = models.TextField(
        verbose_name='آدرس کامل'
    )
    postal_code = models.CharField(
        max_length=10,
        verbose_name='کد پستی'
    )
    class Meta:
        verbose_name = 'آدرس'
        verbose_name_plural = 'آدرس‌ها'
        ordering = ['-id']

    def __str__(self):
        return f'{self.title} - {self.full_name}'
