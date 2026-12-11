"""ابزارهای اعتبارسنجی، بهینه‌سازی و تبدیل تصاویر مجله به WebP."""

import os
from io import BytesIO
from uuid import uuid4

from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_IMAGE_EXTENSIONS = frozenset({'jpg', 'jpeg', 'png', 'webp', 'gif'})
MAX_IMAGE_UPLOAD_BYTES = 5 * 1024 * 1024  # ۵ مگابایت
MAX_CONTENT_IMAGE_WIDTH = 1600
MAX_FEATURED_IMAGE_WIDTH = 1600
MAX_AVATAR_IMAGE_WIDTH = 600


class ImageValidationError(ValueError):
    """خطای اعتبارسنجی فایل تصویر آپلودشده."""


def validate_uploaded_image(uploaded_file, max_bytes=MAX_IMAGE_UPLOAD_BYTES):
    """
    بررسی پسوند، حجم و اعتبار واقعی تصویر با Pillow برای جلوگیری از آپلود فایل مخرب یا اجرایی.
    """
    if not uploaded_file:
        raise ImageValidationError('هیچ فایلی انتخاب نشده است.')

    file_size = getattr(uploaded_file, 'size', None)
    if file_size is not None and file_size > max_bytes:
        max_mb = max_bytes // (1024 * 1024)
        raise ImageValidationError(f'حجم تصویر نباید بیشتر از {max_mb} مگابایت باشد.')

    filename = getattr(uploaded_file, 'name', '') or ''
    ext = os.path.splitext(filename)[1].lower().lstrip('.')
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        raise ImageValidationError('فرمت تصویر مجاز نیست. فرمت‌های مجاز: JPG، PNG، WebP و GIF.')

    try:
        uploaded_file.seek(0)
        with Image.open(uploaded_file) as img:
            img.verify()
        uploaded_file.seek(0)
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageValidationError('فایل انتخاب‌شده یک تصویر معتبر نیست.') from exc


def optimize_image_to_webp(
    uploaded_file,
    *,
    max_width=MAX_CONTENT_IMAGE_WIDTH,
    quality=84,
    max_bytes=MAX_IMAGE_UPLOAD_BYTES,
    base_name=None,
):
    """
    اعتبارسنجی، حذف فراداده EXIF، تغییر اندازه متناسب و تبدیل تصویر به فرمت بهینه WebP.
    خروجی: (ContentFile, width, height)
    """
    validate_uploaded_image(uploaded_file, max_bytes=max_bytes)

    uploaded_file.seek(0)
    with Image.open(uploaded_file) as img:
        is_animated_gif = img.format == 'GIF' and getattr(img, 'is_animated', False)
        if is_animated_gif:
            width, height = img.size
            uploaded_file.seek(0)
            raw_bytes = uploaded_file.read()
            filename = f'{base_name or uuid4().hex}.gif'
            return ContentFile(raw_bytes, name=filename), width, height

        # تصحیح چرخش تصویر و حذف خودکار EXIF
        transposed = ImageOps.exif_transpose(img)

        if transposed.mode in ('RGBA', 'LA') or (
            transposed.mode == 'P' and 'transparency' in transposed.info
        ):
            processed = transposed.convert('RGBA')
        else:
            processed = transposed.convert('RGB')

        if max_width and processed.width > max_width:
            ratio = max_width / float(processed.width)
            new_height = max(1, int(round(processed.height * ratio)))
            processed = processed.resize((max_width, new_height), Image.Resampling.LANCZOS)

        width, height = processed.size
        buffer = BytesIO()
        processed.save(buffer, format='WEBP', quality=quality, method=6)
        buffer.seek(0)

    filename = f'{base_name or uuid4().hex}.webp'
    return ContentFile(buffer.getvalue(), name=filename), width, height


def read_image_dimensions(image_field):
    """خواندن ایمن عرض و ارتفاع تصویر ذخیره‌شده بدون ایجاد خطا در صورت نبود فایل."""
    if not image_field:
        return None, None
    try:
        return image_field.width, image_field.height
    except Exception:
        return None, None
