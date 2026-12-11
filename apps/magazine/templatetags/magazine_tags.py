"""تگ‌ها و فیلترهای کمکی قالب برای مجله عطر رایحا."""

from django import template

register = template.Library()


@register.filter
def strip_leading_slash(value):
    return str(value or '').lstrip('/')
