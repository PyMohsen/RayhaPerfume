"""فرم‌های مدیریت و تعامل کاربری مجله عطر رایحا."""

from django import forms
from django.core.files.uploadedfile import UploadedFile
from django_ckeditor_5.widgets import CKEditor5Widget

from .image_utils import (
    MAX_AVATAR_IMAGE_WIDTH,
    MAX_FEATURED_IMAGE_WIDTH,
    ImageValidationError,
    optimize_image_to_webp,
)
from .models import Article, ArticleComment, Author, MagazineCategory
from .services import sanitize_magazine_html


def _clean_and_optimize_image(uploaded_file, *, max_width):
    """اعتبارسنجی و بهینه‌سازی تصویر آپلودی جدید به WebP در فرم‌های مدیریت."""
    if not uploaded_file or not isinstance(uploaded_file, UploadedFile):
        return uploaded_file
    try:
        optimized, _, _ = optimize_image_to_webp(
            uploaded_file,
            max_width=max_width,
        )
        return optimized
    except ImageValidationError as exc:
        raise forms.ValidationError(str(exc)) from exc


class AuthorAdminForm(forms.ModelForm):
    class Meta:
        model = Author
        fields = '__all__'

    def clean_avatar(self):
        return _clean_and_optimize_image(
            self.cleaned_data.get('avatar'),
            max_width=MAX_AVATAR_IMAGE_WIDTH,
        )


class MagazineCategoryAdminForm(forms.ModelForm):
    class Meta:
        model = MagazineCategory
        fields = '__all__'

    def clean_image(self):
        return _clean_and_optimize_image(
            self.cleaned_data.get('image'),
            max_width=1400,
        )


class ArticleAdminForm(forms.ModelForm):
    """فرم مدیریت مقالات با ویرایشگر حرفه‌ای CKEditor 5 و بهینه‌سازی تصویر شاخص."""

    content = forms.CharField(
        label='محتوای مقاله',
        widget=CKEditor5Widget(config_name='magazine'),
    )

    class Meta:
        model = Article
        fields = '__all__'

    class Media:
        css = {
            'all': ('css/magazine_admin.css',),
        }
        js = ('js/magazine_editor.js',)

    def clean_content(self):
        raw_html = self.cleaned_data.get('content', '')
        return sanitize_magazine_html(raw_html)

    def clean_featured_image(self):
        return _clean_and_optimize_image(
            self.cleaned_data.get('featured_image'),
            max_width=MAX_FEATURED_IMAGE_WIDTH,
        )

    def clean_og_image(self):
        return _clean_and_optimize_image(
            self.cleaned_data.get('og_image'),
            max_width=1200,
        )


class ArticleCommentForm(forms.ModelForm):
    """فرم ثبت دیدگاه کاربران روی مقالات مجله."""

    class Meta:
        model = ArticleComment
        fields = ('author_name', 'body')
        widgets = {
            'author_name': forms.TextInput(attrs={
                'class': 'form-input',
                'placeholder': 'نام و نام خانوادگی شما',
                'maxlength': '120',
            }),
            'body': forms.Textarea(attrs={
                'class': 'form-input magazine-comment-textarea',
                'rows': 4,
                'placeholder': 'دیدگاه یا پرسش خود درباره این مقاله را بنویسید...',
                'maxlength': '1500',
            }),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        if user and user.is_authenticated:
            self.fields['author_name'].required = False
        else:
            self.fields['author_name'].required = True

    def clean_author_name(self):
        name = (self.cleaned_data.get('author_name') or '').strip()
        if self.user and self.user.is_authenticated:
            return ''
        if not name:
            raise forms.ValidationError('لطفاً نام خود را وارد کنید.')
        if len(name) < 2:
            raise forms.ValidationError('نام واردشده بسیار کوتاه است.')
        return name

    def clean_body(self):
        body = (self.cleaned_data.get('body') or '').strip()
        if not body:
            raise forms.ValidationError('لطفاً متن دیدگاه را وارد کنید.')
        if len(body) > 1500:
            raise forms.ValidationError('متن دیدگاه نباید بیشتر از ۱۵۰۰ کاراکتر باشد.')
        return body
