"""سرویس‌های پردازش محتوای مجله: پاک‌سازی امن HTML، فهرست مطالب، بهینه‌سازی ویدئو و کارت عطر."""

import html
import math
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.template.loader import render_to_string
from django.utils.safestring import mark_safe

from apps.products.models import Perfume

_VOID_TAGS = frozenset({'br', 'hr', 'img', 'source', 'col'})
_SKIP_TAGS = frozenset({
    'script', 'style', 'iframe', 'object', 'embed', 'applet',
    'svg', 'math', 'noscript', 'template', 'form', 'input',
    'textarea', 'button', 'select', 'option', 'meta', 'link', 'base',
})
# توجه: iframe تنها از طریق تبدیل امن به ویدئو یا آدرس‌های مجاز ویدئویی مجاز است
_ALLOWED_VIDEO_HOSTS = frozenset({
    'aparat.com', 'www.aparat.com',
    'youtube.com', 'www.youtube.com', 'youtu.be', 'www.youtube-nocookie.com',
    'player.vimeo.com', 'vimeo.com',
})

_TAG_ALIASES = {
    'h1': 'h2',
    'h5': 'h4',
    'h6': 'h4',
}

_ALLOWED_TAGS = frozenset({
    'h2', 'h3', 'h4', 'p', 'br', 'hr',
    'strong', 'b', 'em', 'i', 'u', 's', 'del', 'mark', 'sub', 'sup',
    'ul', 'ol', 'li', 'blockquote', 'code', 'pre',
    'a', 'img', 'figure', 'figcaption',
    'div', 'aside', 'section', 'span',
    'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col',
    'video', 'source', 'iframe', 'oembed',
})

_HEADING_TAGS = frozenset({'h2', 'h3', 'h4'})
_ALLOWED_HREF_SCHEMES = frozenset({'', 'http', 'https', 'mailto', 'tel'})
_ALLOWED_MEDIA_SCHEMES = frozenset({'', 'http', 'https'})
_ALLOWED_STYLE_PROPERTIES = frozenset({
    'width', 'max-width', 'min-width', 'height', 'text-align',
    'color', 'background-color', 'border', 'border-color',
    'border-style', 'border-width', 'padding', 'margin', 'aspect-ratio',
})
_UNSAFE_CSS_RE = re.compile(
    r'(?:url\s*\(|expression\s*\(|javascript:|vbscript:|behavior\s*:|-moz-binding|@import|[\\<>])',
    re.IGNORECASE,
)
_SAFE_CLASS_TOKEN_RE = re.compile(r'^[a-zA-Z0-9_-]{1,64}$')
_ALLOWED_DATA_ATTRS = frozenset({
    'data-perfume-id',
    'data-custom-note',
    'data-callout',
    'data-layout',
    'data-cta-style',
    'data-video-provider',
    'data-video-url',
    'data-caption',
    'data-align',
})
_WORDS_PER_MINUTE_FA = 185


def is_safe_href(raw_href):
    """بررسی امن بودن آدرس لینک و مسدودسازی اسکیماهای خطرناک."""
    if not raw_href:
        return ''
    cleaned = re.sub(r'[\x00-\x20\x7f]+', '', str(raw_href)).strip()
    if not cleaned or cleaned.startswith('//'):
        return ''
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_HREF_SCHEMES:
        return ''
    return str(raw_href).strip()


def is_safe_media_src(raw_src):
    """بررسی امن بودن آدرس تصویر یا ویدئو (فقط http/https یا مسیر محلی /media و /static)."""
    if not raw_src:
        return ''
    cleaned = re.sub(r'[\x00-\x20\x7f]+', '', str(raw_src)).strip()
    if not cleaned or cleaned.startswith('//'):
        return ''
    parsed = urlsplit(cleaned)
    if parsed.scheme:
        if parsed.scheme.lower() not in _ALLOWED_MEDIA_SCHEMES or not parsed.netloc:
            return ''
        return str(raw_src).strip()
    if cleaned.startswith('/'):
        return str(raw_src).strip()
    return ''


def build_safe_video_embed(raw_url):
    """
    تبدیل آدرس ویدئوی آپارات، یوتیوب، ویمئو یا فایل ویدئوی مستقیم به ساختار امن و ریسپانسیو.
    خروجی: (kind, safe_url) که kind می‌تواند 'iframe'، 'video' یا None باشد.
    """
    if not raw_url:
        return None, ''
    cleaned = str(raw_url).strip()
    parsed = urlsplit(cleaned)

    # فایل ویدئوی مستقیم MP4 / WebM
    path_lower = parsed.path.lower()
    if path_lower.endswith(('.mp4', '.webm', '.ogg')):
        safe_src = is_safe_media_src(cleaned)
        if safe_src:
            return 'video', safe_src
        return None, ''

    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return None, ''

    host = parsed.netloc.lower().split(':')[0]
    if host not in _ALLOWED_VIDEO_HOSTS:
        return None, ''

    # آپارات
    if 'aparat.com' in host:
        match = re.search(r'/v/([a-zA-Z0-9_-]+)', parsed.path)
        if not match:
            match = re.search(r'/embed/videohash/([a-zA-Z0-9_-]+)', parsed.path)
        if match:
            vid = match.group(1)
            return 'iframe', f'https://www.aparat.com/video/video/embed/videohash/{vid}/vt/frame'
        if '/video/video/embed/' in parsed.path:
            return 'iframe', f'https://www.aparat.com{parsed.path}'
        return None, ''

    # یوتیوب
    if host in ('youtu.be',):
        vid = parsed.path.strip('/').split('/')[0]
        if re.match(r'^[a-zA-Z0-9_-]{6,20}$', vid):
            return 'iframe', f'https://www.youtube-nocookie.com/embed/{vid}'
        return None, ''

    if 'youtube.com' in host or 'youtube-nocookie.com' in host:
        vid = ''
        if parsed.path.startswith('/embed/'):
            vid = parsed.path.split('/embed/', 1)[1].split('/')[0]
        elif parsed.path.startswith('/shorts/'):
            vid = parsed.path.split('/shorts/', 1)[1].split('/')[0]
        else:
            qs = parse_qs(parsed.query)
            vid = (qs.get('v') or [''])[0]
        if re.match(r'^[a-zA-Z0-9_-]{6,20}$', vid):
            return 'iframe', f'https://www.youtube-nocookie.com/embed/{vid}'
        return None, ''

    # ویمئو
    if 'vimeo.com' in host:
        match = re.search(r'/(?:video/)?(\d+)', parsed.path)
        if match:
            return 'iframe', f'https://player.vimeo.com/video/{match.group(1)}'
        return None, ''

    return None, ''


def _sanitize_style(raw_style):
    """فیلتر کردن ویژگی‌های CSS ناامن و نگهداری استایل‌های بی‌خطر ویرایشگر."""
    if not raw_style or _UNSAFE_CSS_RE.search(raw_style):
        return ''
    safe_declarations = []
    for part in str(raw_style).split(';'):
        if ':' not in part:
            continue
        prop, val = part.split(':', 1)
        prop_clean = prop.strip().lower()
        val_clean = val.strip()
        if prop_clean not in _ALLOWED_STYLE_PROPERTIES or not val_clean:
            continue
        if _UNSAFE_CSS_RE.search(val_clean):
            continue
        if len(val_clean) > 80:
            continue
        safe_declarations.append(f'{prop_clean}: {val_clean}')
    return '; '.join(safe_declarations)


def _sanitize_classes(raw_class):
    """فیلتر کلاس‌های HTML به نام‌های استاندارد و مجاز."""
    if not raw_class:
        return ''
    tokens = []
    for token in str(raw_class).split():
        if _SAFE_CLASS_TOKEN_RE.match(token) and token not in tokens:
            tokens.append(token)
    return ' '.join(tokens)


def _is_external_href(href):
    """تشخیص لینک خارجی نسبت به دامنه سایت."""
    parsed = urlsplit(href)
    if parsed.scheme.lower() not in ('http', 'https') or not parsed.netloc:
        return False
    site_domain = getattr(settings, 'SITE_DOMAIN', 'rayhaperfume.ir').lower().split(':')[0]
    host = parsed.netloc.lower().split(':')[0]
    return host != site_domain and not host.endswith(f'.{site_domain}')


class _MagazineHTMLProcessor(HTMLParser):
    """
    پاک‌ساز و پردازشگر جامع HTML محتوای مجله:
    - جلوگیری کامل از XSS
    - نرمال‌سازی تیترها (H1 -> H2) و ساخت خودکار لنگرهای فهرست مطالب (TOC)
    - استخراج شناسه کارت‌های عطر جهت جایگذاری زنده از دیتابیس
    - تبدیل امن oembed/ویدئو و ریسپانسیو کردن جدول‌ها
    """

    def __init__(self, *, inject_toc=True, wrap_tables=True, perfume_placeholders=True):
        super().__init__(convert_charrefs=True)
        self.inject_toc = inject_toc
        self.wrap_tables = wrap_tables
        self.perfume_placeholders = perfume_placeholders

        self.parts = []
        self.open_stack = []
        self._skip_stack = []

        self.toc_items = []
        self._toc_counter = 0
        self._current_heading = None

        self.perfume_embeds = []  # list of dicts: {'token', 'perfume_id', 'custom_note'}
        self._perfume_embed_depth = 0
        self._oembed_depth = 0
        self._video_figure_depth = 0
        self._iframe_depth_to_drop = 0

    def _emit(self, chunk):
        if self._perfume_embed_depth > 0 or self._oembed_depth > 0 or self._video_figure_depth > 0:
            return
        self.parts.append(chunk)

    def _build_safe_attrs(self, tag, attrs_dict):
        attrs_out = []
        classes = _sanitize_classes(attrs_dict.get('class', ''))
        if classes:
            attrs_out.append(f'class="{html.escape(classes, quote=True)}"')

        style = _sanitize_style(attrs_dict.get('style', ''))
        if style:
            attrs_out.append(f'style="{html.escape(style, quote=True)}"')

        dir_val = (attrs_dict.get('dir') or '').strip().lower()
        if dir_val in ('rtl', 'ltr', 'auto'):
            attrs_out.append(f'dir="{dir_val}"')

        for key in sorted(_ALLOWED_DATA_ATTRS):
            if key in attrs_dict and attrs_dict[key] is not None:
                val = str(attrs_dict[key]).strip()
                if val:
                    attrs_out.append(f'{key}="{html.escape(val, quote=True)}"')

        if tag == 'a':
            safe_href = is_safe_href(attrs_dict.get('href', ''))
            if not safe_href:
                return None
            attrs_out.append(f'href="{html.escape(safe_href, quote=True)}"')
            title = (attrs_dict.get('title') or '').strip()
            if title:
                attrs_out.append(f'title="{html.escape(title, quote=True)}"')
            if _is_external_href(safe_href) or (attrs_dict.get('target') == '_blank'):
                attrs_out.append('target="_blank"')
                attrs_out.append('rel="noopener noreferrer"')

        elif tag == 'img':
            safe_src = is_safe_media_src(attrs_dict.get('src', ''))
            if not safe_src:
                return None
            attrs_out.append(f'src="{html.escape(safe_src, quote=True)}"')
            alt_text = (attrs_dict.get('alt') or '').strip()
            attrs_out.append(f'alt="{html.escape(alt_text, quote=True)}"')
            title = (attrs_dict.get('title') or '').strip()
            if title:
                attrs_out.append(f'title="{html.escape(title, quote=True)}"')
            for dim_attr in ('width', 'height'):
                dim_val = str(attrs_dict.get(dim_attr) or '').strip()
                if dim_val.isdigit():
                    attrs_out.append(f'{dim_attr}="{dim_val}"')
            attrs_out.append('loading="lazy"')
            attrs_out.append('decoding="async"')

        elif tag in ('td', 'th'):
            for span_attr in ('colspan', 'rowspan'):
                val = str(attrs_dict.get(span_attr) or '').strip()
                if val.isdigit() and 1 <= int(val) <= 50:
                    attrs_out.append(f'{span_attr}="{val}"')
            if tag == 'th':
                scope = (attrs_dict.get('scope') or '').strip().lower()
                if scope in ('col', 'row', 'colgroup', 'rowgroup'):
                    attrs_out.append(f'scope="{scope}"')

        elif tag == 'video':
            safe_src = is_safe_media_src(attrs_dict.get('src', ''))
            if safe_src:
                attrs_out.append(f'src="{html.escape(safe_src, quote=True)}"')
            poster = is_safe_media_src(attrs_dict.get('poster', ''))
            if poster:
                attrs_out.append(f'poster="{html.escape(poster, quote=True)}"')
            attrs_out.append('controls')
            attrs_out.append('preload="metadata"')
            attrs_out.append('playsinline')

        elif tag == 'source':
            safe_src = is_safe_media_src(attrs_dict.get('src', ''))
            if not safe_src:
                return None
            attrs_out.append(f'src="{html.escape(safe_src, quote=True)}"')
            mime = (attrs_dict.get('type') or '').strip().lower()
            if mime in ('video/mp4', 'video/webm', 'video/ogg'):
                attrs_out.append(f'type="{mime}"')

        return (' ' + ' '.join(attrs_out)) if attrs_out else ''

    def _render_video_markup(self, video_url, caption='', wrapper_tag='figure'):
        kind, safe_url = build_safe_video_embed(video_url)
        if not kind or not safe_url:
            return ''
        escaped_url = html.escape(safe_url, quote=True)
        if kind == 'iframe':
            player_html = (
                f'<div class="editorial-video-frame">'
                f'<iframe src="{escaped_url}" loading="lazy" '
                f'allow="accelerometer; autoplay; clipboard-write; encrypted-media; gyroscope; picture-in-picture" '
                f'sandbox="allow-scripts allow-same-origin allow-presentation" '
                f'allowfullscreen title="ویدئوی مقاله"></iframe>'
                f'</div>'
            )
        else:
            player_html = (
                f'<div class="editorial-video-frame">'
                f'<video controls preload="metadata" playsinline>'
                f'<source src="{escaped_url}">'
                f'</video>'
                f'</div>'
            )
        caption_html = (
            f'<figcaption class="editorial-video-caption">{html.escape(caption.strip())}</figcaption>'
            if caption and caption.strip() and wrapper_tag == 'figure'
            else (
                f'<div class="editorial-video-caption">{html.escape(caption.strip())}</div>'
                if caption and caption.strip()
                else ''
            )
        )
        return f'<{wrapper_tag} class="editorial-video">{player_html}{caption_html}</{wrapper_tag}>'

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attrs_dict = {k.lower(): v for k, v in attrs if k}

        if self._skip_stack:
            if tag not in _VOID_TAGS:
                self._skip_stack.append(tag)
            return

        # حذف کامل تگ‌های خطرناک
        if tag in _SKIP_TAGS:
            if tag == 'iframe':
                kind, safe_url = build_safe_video_embed(attrs_dict.get('src', ''))
                if kind == 'iframe' and safe_url:
                    self._emit(
                        f'<div class="editorial-video-frame">'
                        f'<iframe src="{html.escape(safe_url, quote=True)}" loading="lazy" '
                        f'sandbox="allow-scripts allow-same-origin allow-presentation" '
                        f'allowfullscreen title="ویدئوی مقاله"></iframe>'
                        f'</div>'
                    )
                self._skip_stack.append(tag)
                return
            self._skip_stack.append(tag)
            return

        # کارت معرفی عطر داخل متن
        if self._perfume_embed_depth > 0:
            if tag not in _VOID_TAGS:
                self._perfume_embed_depth += 1
            return

        if tag == 'div' and 'rayha-perfume-embed' in _sanitize_classes(attrs_dict.get('class', '')).split():
            raw_pid = str(attrs_dict.get('data-perfume-id') or '').strip()
            custom_note = (attrs_dict.get('data-custom-note') or '').strip()
            if self.perfume_placeholders and raw_pid.isdigit():
                pid = int(raw_pid)
                token = f'<!--RAYHA_PERFUME_CARD_{len(self.perfume_embeds)}-->'
                self.perfume_embeds.append({
                    'token': token,
                    'perfume_id': pid,
                    'custom_note': custom_note[:250],
                })
                self.parts.append(token)
                self._perfume_embed_depth = 1
                return
            # اگر فقط پاک‌سازی بدون جایگذاری کارت انجام می‌شود، تگ استاندارد را حفظ کن
            if not self.perfume_placeholders and raw_pid.isdigit():
                note_attr = f' data-custom-note="{html.escape(custom_note[:250], quote=True)}"' if custom_note else ''
                self.parts.append(f'<div class="rayha-perfume-embed" data-perfume-id="{int(raw_pid)}"{note_attr}></div>')
                self._perfume_embed_depth = 1
                return

        # بلوک ویدئوی سفارشی
        if self._video_figure_depth > 0:
            if tag not in _VOID_TAGS:
                self._video_figure_depth += 1
            return

        if tag == 'figure' and 'editorial-video' in _sanitize_classes(attrs_dict.get('class', '')).split():
            video_url = (attrs_dict.get('data-video-url') or '').strip()
            caption = (attrs_dict.get('data-caption') or '').strip()
            if video_url:
                if self.inject_toc:  # در حالت رندر نهایی، به بازیکن امن تبدیل شود
                    rendered = self._render_video_markup(video_url, caption)
                    if rendered:
                        self.parts.append(rendered)
                else:
                    safe_kind, safe_url = build_safe_video_embed(video_url)
                    if safe_kind and safe_url:
                        cap_attr = f' data-caption="{html.escape(caption, quote=True)}"' if caption else ''
                        self.parts.append(
                            f'<figure class="editorial-video" data-video-url="{html.escape(video_url, quote=True)}"{cap_attr}></figure>'
                        )
                self._video_figure_depth = 1
                return

        # oembed از CKEditor MediaEmbed
        if self._oembed_depth > 0:
            if tag not in _VOID_TAGS:
                self._oembed_depth += 1
            return

        if tag == 'oembed':
            video_url = (attrs_dict.get('url') or '').strip()
            safe_kind, _ = build_safe_video_embed(video_url)
            if safe_kind:
                if self.inject_toc:
                    rendered = self._render_video_markup(video_url, wrapper_tag='div')
                    if rendered:
                        self.parts.append(rendered)
                else:
                    self.parts.append(f'<oembed url="{html.escape(video_url, quote=True)}"></oembed>')
            self._oembed_depth = 1
            return

        mapped_tag = _TAG_ALIASES.get(tag, tag)
        if mapped_tag not in _ALLOWED_TAGS:
            return

        # لینک بدون آدرس امن -> فقط متن
        if mapped_tag == 'a' and not is_safe_href(attrs_dict.get('href', '')):
            self.open_stack.append(('a', False, False))
            return

        attr_str = self._build_safe_attrs(mapped_tag, attrs_dict)
        if attr_str is None:
            if mapped_tag not in _VOID_TAGS:
                self.open_stack.append((mapped_tag, False, False))
            return

        # تزریق شناسه TOC روی H2, H3, H4
        if self.inject_toc and mapped_tag in _HEADING_TAGS:
            self._toc_counter += 1
            heading_id = f'sec-{self._toc_counter}'
            attr_str = f' id="{heading_id}"{attr_str}'
            self._current_heading = {
                'id': heading_id,
                'level': int(mapped_tag[1]),
                'text_parts': [],
            }

        wrapped_table = False
        if self.wrap_tables and mapped_tag == 'table':
            self._emit('<div class="article-table-responsive">')
            wrapped_table = True

        if mapped_tag in _VOID_TAGS:
            self._emit(f'<{mapped_tag}{attr_str}>')
        else:
            self._emit(f'<{mapped_tag}{attr_str}>')
            self.open_stack.append((mapped_tag, True, wrapped_table))

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if tag in _VOID_TAGS or tag in ('oembed',):
            self.handle_starttag(tag, attrs)
            if tag == 'oembed' and self._oembed_depth == 1:
                self._oembed_depth = 0
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._skip_stack:
            if tag in self._skip_stack:
                while self._skip_stack:
                    popped = self._skip_stack.pop()
                    if popped == tag:
                        break
            return

        if self._perfume_embed_depth > 0:
            self._perfume_embed_depth -= 1
            return

        if self._video_figure_depth > 0:
            self._video_figure_depth -= 1
            return

        if self._oembed_depth > 0:
            self._oembed_depth -= 1
            return

        if tag == 'iframe':
            return

        mapped_tag = _TAG_ALIASES.get(tag, tag)
        if mapped_tag in _VOID_TAGS or mapped_tag not in _ALLOWED_TAGS:
            return

        if any(item[0] == mapped_tag for item in self.open_stack):
            while self.open_stack:
                top_tag, emit_closing, wrapped_table = self.open_stack.pop()
                if top_tag in _HEADING_TAGS and self._current_heading:
                    text = ' '.join(''.join(self._current_heading['text_parts']).split())
                    if text:
                        self.toc_items.append({
                            'id': self._current_heading['id'],
                            'level': self._current_heading['level'],
                            'text': text,
                        })
                    self._current_heading = None

                if emit_closing:
                    self._emit(f'</{top_tag}>')
                if wrapped_table:
                    self._emit('</div>')
                if top_tag == mapped_tag:
                    break

    def handle_data(self, data):
        if self._skip_stack:
            return
        if self._perfume_embed_depth > 0 or self._oembed_depth > 0 or self._video_figure_depth > 0:
            return
        escaped = html.escape(data, quote=False)
        if self._current_heading is not None:
            self._current_heading['text_parts'].append(data)
        self._emit(escaped)

    def get_result(self):
        while self.open_stack:
            top_tag, emit_closing, wrapped_table = self.open_stack.pop()
            if top_tag in _HEADING_TAGS and self._current_heading:
                text = ' '.join(''.join(self._current_heading['text_parts']).split())
                if text:
                    self.toc_items.append({
                        'id': self._current_heading['id'],
                        'level': self._current_heading['level'],
                        'text': text,
                    })
                self._current_heading = None
            if emit_closing:
                self._emit(f'</{top_tag}>')
            if wrapped_table:
                self._emit('</div>')
        return ''.join(self.parts).strip()


def sanitize_magazine_html(raw_html):
    """پاک‌سازی امن HTML ذخیره‌شده در دیتابیس برای جلوگیری از XSS."""
    if not raw_html:
        return ''
    processor = _MagazineHTMLProcessor(
        inject_toc=False,
        wrap_tables=False,
        perfume_placeholders=False,
    )
    processor.feed(str(raw_html))
    processor.close()
    return processor.get_result()


def extract_plain_text(raw_html):
    """استخراج متن ساده بدون تگ‌های HTML و با حذف باقیمانده‌های کارت محصول."""
    if not raw_html:
        return ''
    cleaned = sanitize_magazine_html(raw_html)
    without_tags = re.sub(r'<[^>]+>', ' ', cleaned)
    unescaped = html.unescape(without_tags)
    return ' '.join(unescaped.split())


def estimate_reading_time(raw_html):
    """محاسبه خودکار زمان تقریبی مطالعه (حداقل ۱ دقیقه)."""
    plain = extract_plain_text(raw_html)
    if not plain:
        return 1
    words = len(plain.split())
    return max(1, math.ceil(words / _WORDS_PER_MINUTE_FA))


def extract_perfume_ids_from_html(raw_html):
    """استخراج شناسه‌های واقعی عطرهای اضافه‌شده به متن مقاله به ترتیب حضور."""
    if not raw_html:
        return []
    processor = _MagazineHTMLProcessor(
        inject_toc=False,
        wrap_tables=False,
        perfume_placeholders=True,
    )
    processor.feed(str(raw_html))
    processor.close()
    seen = set()
    ordered_ids = []
    for item in processor.perfume_embeds:
        pid = item['perfume_id']
        if pid not in seen:
            seen.add(pid)
            ordered_ids.append(pid)
    return ordered_ids


def render_article_content(raw_html):
    """
    رندر امن محتوای مقاله به همراه:
    1) پاک‌سازی XSS
    2) تولید فهرست مطالب (TOC) و تزریق شناسه‌های لنگر روی تیترها
    3) رندر جدول‌های ریسپانسیو
    4) جایگذاری زنده کارت عطرها از دیتابیس با یک کوئری تجمیعی (Zero N+1)
    """
    if not raw_html:
        return {
            'html': '',
            'toc_items': [],
            'embedded_perfumes': [],
        }

    processor = _MagazineHTMLProcessor(
        inject_toc=True,
        wrap_tables=True,
        perfume_placeholders=True,
    )
    processor.feed(str(raw_html))
    processor.close()
    rendered_html = processor.get_result()

    embedded_perfumes = []
    if processor.perfume_embeds:
        unique_ids = []
        seen_ids = set()
        for item in processor.perfume_embeds:
            pid = item['perfume_id']
            if pid not in seen_ids:
                seen_ids.add(pid)
                unique_ids.append(pid)

        perfumes_map = {
            p.pk: p
            for p in Perfume.objects.filter(pk__in=unique_ids)
            .select_related('gender', 'nature')
            .prefetch_related('variants', 'images')
        }

        seen_active = set()
        for item in processor.perfume_embeds:
            pid = item['perfume_id']
            perfume = perfumes_map.get(pid)
            if perfume and perfume.is_active and pid not in seen_active:
                seen_active.add(pid)
                embedded_perfumes.append(perfume)

            card_html = render_to_string(
                'magazine/partials/_article_perfume_card.html',
                {
                    'perfume': perfume,
                    'perfume_id': pid,
                    'custom_note': item['custom_note'],
                },
            )
            rendered_html = rendered_html.replace(item['token'], card_html, 1)

    return {
        'html': mark_safe(rendered_html),
        'toc_items': processor.toc_items,
        'embedded_perfumes': embedded_perfumes,
    }
