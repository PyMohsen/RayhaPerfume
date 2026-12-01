import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from django import template
from django.utils.safestring import mark_safe

register = template.Library()

_VOID_TAGS = frozenset({'br', 'hr'})
_SKIP_TAGS = frozenset({
    'script', 'style', 'iframe', 'object', 'embed',
    'svg', 'math', 'noscript', 'template',
})
_BLOCK_BREAK_TAGS = frozenset({'div', 'section', 'article', 'header', 'footer'})
_BLOCK_HTML_TAGS = frozenset({
    'p', 'ul', 'ol', 'blockquote', 'h3', 'h4', 'br', 'table', 'pre', 'hr',
})
_TAG_ALIASES = {'h1': 'h4', 'h2': 'h4', 'h5': 'h4', 'h6': 'h4'}
_ALLOWED_TAGS = frozenset({
    'p', 'br', 'hr', 'strong', 'b', 'em', 'i', 'u',
    'ul', 'ol', 'li', 'blockquote', 'h3', 'h4',
    'a', 'code', 'pre', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
})
_ALLOWED_SCHEMES = frozenset({'', 'http', 'https', 'mailto', 'tel'})
_BULLET_LINE_RE = re.compile(r'^(?:[-*•])\s+(.+)$')


def _is_safe_href(raw_href):
    """بررسی امن بودن آدرس لینک و مسدودسازی اسکیماهای خطرناک مانند javascript: و data:."""
    if not raw_href:
        return ''
    cleaned = re.sub(r'[\x00-\x20\x7f]+', '', raw_href).strip()
    if not cleaned:
        return ''
    if cleaned.startswith('//'):
        return ''
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        return ''
    return raw_href.strip()


class _FAQAnswerSanitizer(HTMLParser):
    """پاک‌ساز امن HTML پاسخ‌های سؤالات متداول با لیست مجاز تگ‌ها."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.open_stack = []
        self._skip_stack = []
        self.has_block_html = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self._skip_stack:
            if tag not in _VOID_TAGS:
                self._skip_stack.append(tag)
            return

        if tag in _SKIP_TAGS:
            self._skip_stack.append(tag)
            return

        mapped_tag = _TAG_ALIASES.get(tag, tag)
        if mapped_tag not in _ALLOWED_TAGS:
            if mapped_tag in _BLOCK_BREAK_TAGS:
                self.parts.append('\n')
            return

        if mapped_tag in _BLOCK_HTML_TAGS:
            self.has_block_html = True

        attr_str = ''
        if mapped_tag == 'a':
            attr_dict = {k.lower(): v for k, v in attrs if k}
            safe_href = _is_safe_href(attr_dict.get('href', ''))
            if not safe_href:
                # لینک بدون آدرس امن به‌صورت متن ساده رندر می‌شود تا تگ بی‌اثر نماند
                self.open_stack.append(('a', False))
                return
            attrs_out = [f'href="{html.escape(safe_href, quote=True)}"']
            title = (attr_dict.get('title') or '').strip()
            if title:
                attrs_out.append(f'title="{html.escape(title, quote=True)}"')
            target = (attr_dict.get('target') or '').strip()
            parsed_href = urlsplit(safe_href)
            if target == '_blank' or parsed_href.scheme.lower() in ('http', 'https'):
                attrs_out.append('target="_blank"')
                attrs_out.append('rel="noopener noreferrer"')
            attr_str = ' ' + ' '.join(attrs_out)

        if mapped_tag in _VOID_TAGS:
            self.parts.append(f'<{mapped_tag}>')
        else:
            self.parts.append(f'<{mapped_tag}{attr_str}>')
            self.open_stack.append((mapped_tag, True))

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self._skip_stack or tag in _SKIP_TAGS:
            return
        mapped_tag = _TAG_ALIASES.get(tag, tag)
        if mapped_tag in _VOID_TAGS:
            self.has_block_html = True
            self.parts.append(f'<{mapped_tag}>')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self._skip_stack:
            if tag in self._skip_stack:
                while self._skip_stack:
                    popped = self._skip_stack.pop()
                    if popped == tag:
                        break
            return

        mapped_tag = _TAG_ALIASES.get(tag, tag)
        if mapped_tag in _VOID_TAGS:
            return
        if mapped_tag not in _ALLOWED_TAGS:
            if mapped_tag in _BLOCK_BREAK_TAGS:
                self.parts.append('\n')
            return

        if any(item[0] == mapped_tag for item in self.open_stack):
            while self.open_stack:
                top_tag, emit_closing = self.open_stack.pop()
                if emit_closing:
                    self.parts.append(f'</{top_tag}>')
                if top_tag == mapped_tag:
                    break

    def handle_data(self, data):
        if self._skip_stack:
            return
        self.parts.append(html.escape(data, quote=True))

    def get_sanitized_html(self):
        while self.open_stack:
            top_tag, emit_closing = self.open_stack.pop()
            if emit_closing:
                self.parts.append(f'</{top_tag}>')
        return ''.join(self.parts).strip()


def _format_plain_multiline(escaped_text):
    """تبدیل متن ساده چندخطی (با پشتیبانی از پاراگراف و لیست نقطه‌ای) به HTML امن."""
    normalized = escaped_text.replace('\r\n', '\n').replace('\r', '\n').strip()
    if not normalized:
        return ''

    blocks = re.split(r'\n\s*\n', normalized)
    html_blocks = []

    for block in blocks:
        lines = [line.strip() for line in block.split('\n') if line.strip()]
        if not lines:
            continue

        prose_buffer = []
        list_buffer = []

        def flush_prose():
            if prose_buffer:
                html_blocks.append(f'<p>{"<br>".join(prose_buffer)}</p>')
                prose_buffer.clear()

        def flush_list():
            if list_buffer:
                items = ''.join(f'<li>{item}</li>' for item in list_buffer)
                html_blocks.append(f'<ul>{items}</ul>')
                list_buffer.clear()

        for line in lines:
            match = _BULLET_LINE_RE.match(line)
            if match:
                flush_prose()
                list_buffer.append(match.group(1).strip())
            else:
                flush_list()
                prose_buffer.append(line)

        flush_prose()
        flush_list()

    return ''.join(html_blocks)


@register.filter(name='faq_answer_html')
def faq_answer_html(value):
    """رندر امن و قالب‌بندی‌شده پاسخ‌های چندخطی و غنی برای صفحه سؤالات متداول."""
    if not value:
        return ''

    sanitizer = _FAQAnswerSanitizer()
    sanitizer.feed(str(value))
    sanitizer.close()
    cleaned = sanitizer.get_sanitized_html()
    if not cleaned:
        return ''

    if sanitizer.has_block_html:
        return mark_safe(cleaned)
    return mark_safe(_format_plain_multiline(cleaned))


def extract_faq_plain_text(value):
    """تبدیل پاسخ FAQ به متن ساده ایمن برای متا و Structured Data (JSON-LD)."""
    if not value:
        return ''
    sanitizer = _FAQAnswerSanitizer()
    sanitizer.feed(str(value))
    sanitizer.close()
    cleaned = sanitizer.get_sanitized_html()
    without_tags = re.sub(r'<[^>]+>', ' ', cleaned)
    unescaped = html.unescape(without_tags)
    return ' '.join(unescaped.split())


_SVG_PATHS = {
    'sparkles': (
        '<path d="M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"/>'
        '<path d="M20 3v4"/><path d="M22 5h-4"/><path d="M4 17v2"/><path d="M5 18H3"/>'
    ),
    'truck': (
        '<path d="M14 18V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2"/>'
        '<path d="M15 18H9"/>'
        '<path d="M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14"/>'
        '<circle cx="17" cy="18" r="2"/><circle cx="7" cy="18" r="2"/>'
    ),
    'shield-check': (
        '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>'
        '<path d="m9 12 2 2 4-4"/>'
    ),
    'credit-card': (
        '<rect width="20" height="14" x="2" y="5" rx="2"/>'
        '<line x1="2" x2="22" y1="10" y2="10"/>'
    ),
    'shopping-bag': (
        '<path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z"/>'
        '<path d="M3 6h18"/>'
        '<path d="M16 10a4 4 0 0 1-8 0"/>'
    ),
    'refresh-cw': (
        '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/>'
        '<path d="M21 3v5h-5"/>'
        '<path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/>'
        '<path d="M8 16H3v5"/>'
    ),
    'package': (
        '<path d="m7.5 4.27 9 5.15"/>'
        '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/>'
        '<path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'
    ),
    'droplet': (
        '<path d="M12 22a7 7 0 0 0 7-7c0-2-1-3.9-3-5.5s-3.5-4-4-6.5c-.5 2.5-2 4.9-4 6.5C6 11.1 5 13 5 15a7 7 0 0 0 7 7z"/>'
    ),
    'gift': (
        '<rect x="3" y="8" width="18" height="4" rx="1"/>'
        '<path d="M12 8v13"/>'
        '<path d="M19 12v7a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-7"/>'
        '<path d="M7.5 8a2.5 2.5 0 0 1 0-5A4.8 8 0 0 1 12 8a4.8 8 0 0 1 4.5-5 2.5 2.5 0 0 1 0 5"/>'
    ),
    'headphones': (
        '<path d="M3 14h3a2 2 0 0 1 2 2v3a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-7a9 9 0 0 1 18 0v7a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3"/>'
    ),
    'user': (
        '<path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/>'
        '<circle cx="12" cy="7" r="4"/>'
    ),
    'help-circle': (
        '<circle cx="12" cy="12" r="10"/>'
        '<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/>'
        '<path d="M12 17h.01"/>'
    ),
}


@register.simple_tag
def render_faq_icon(icon_name):
    """رندر امن آیکون SVG دسته‌بندی یا ایموجی انتخاب‌شده بدون امکان تزریق HTML."""
    key = (icon_name or '').strip()
    if key in _SVG_PATHS:
        paths = _SVG_PATHS[key]
        return mark_safe(
            '<svg class="faq-cat-svg" width="22" height="22" viewBox="0 0 24 24" '
            'fill="none" stroke="currentColor" stroke-width="1.8" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            f'{paths}</svg>'
        )

    # اگر مقدار ایموجی یا علامت تک‌کاراکتری ایمن باشد به‌صورت escape‌شده نمایش داده می‌شود
    if key and len(key) <= 4 and not re.search(r'[<>&"\'a-zA-Z0-9]', key):
        return mark_safe(
            f'<span class="faq-cat-emoji" aria-hidden="true">{html.escape(key)}</span>'
        )

    paths = _SVG_PATHS['sparkles']
    return mark_safe(
        '<svg class="faq-cat-svg" width="22" height="22" viewBox="0 0 24 24" '
        'fill="none" stroke="currentColor" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
        f'{paths}</svg>'
    )
