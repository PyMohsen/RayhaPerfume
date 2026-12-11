"""Pure, unit-testable validation helpers for environment-driven settings."""

from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured


def parse_csrf_trusted_origins(raw_value, *, is_production):
    """Parse ``CSRF_TRUSTED_ORIGINS`` and enforce HTTPS in production.

    Development and test keep the previous permissive behaviour: any non-empty
    comma-separated values are accepted so local hosts over plain HTTP work.
    Production must only trust absolute HTTPS origins, otherwise a compromised
    or misconfigured plaintext origin could satisfy Django's CSRF origin check.
    """
    origins = [origin.strip() for origin in (raw_value or '').split(',') if origin.strip()]

    if not is_production:
        return origins

    if not origins:
        raise ImproperlyConfigured(
            'CSRF_TRUSTED_ORIGINS must be explicitly set in production.'
        )

    for origin in origins:
        parsed = urlparse(origin)
        if parsed.scheme != 'https' or not parsed.netloc:
            raise ImproperlyConfigured(
                'CSRF_TRUSTED_ORIGINS entries must be absolute https:// origins in '
                f'production (rejected: {origin!r}).'
            )

    return origins
