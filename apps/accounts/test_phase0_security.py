"""Phase 0 security regression tests: safe login redirects and OTP exposure."""

import io
from contextlib import redirect_stdout
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from apps.accounts.models import CustomUser, OTPCode
from apps.accounts.views import _safe_next_url
from config.settings_validation import parse_csrf_trusted_origins


@override_settings(SECURE_SSL_REDIRECT=False, OTP_CONSOLE_DEBUG=False)
class SafeNextUrlTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            phone_number='09120000101',
            full_name='Redirect User',
        )
        self.login_url = reverse('accounts:login')
        self.verify_url = reverse('accounts:verify_otp')

    def test_unsafe_next_values_are_not_stored(self):
        unsafe_values = (
            'https://evil.example/steal',
            'http://evil.example/steal',
            '//evil.example/steal',
            '////evil.example/steal',
            '\\\\evil.example\\steal',
            '/\\evil.example',
            'javascript:alert(1)',
            'data:text/html,<script>alert(1)</script>',
            'data:image/png;base64,AAAA',
            'ftp://evil.example/steal',
            'https:////evil.example',
            'https://',
            'http://',
            '///evil.example/steal',
            '/\t/evil.example',
            '\x00evil.example',
            ' \t ',
        )
        for candidate in unsafe_values:
            response = self.client.get(self.login_url, {'next': candidate})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(
                'next',
                self.client.session,
                msg=f'Unsafe next value was stored: {candidate!r}',
            )

    def test_safe_relative_next_is_stored(self):
        target = reverse('cart:detail')
        response = self.client.get(self.login_url, {'next': target})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session.get('next'), target)

    def test_unsafe_next_does_not_redirect_after_login(self):
        with patch.object(OTPCode, 'send_otp', return_value=True):
            self.client.get(self.login_url, {'next': 'https://evil.example/steal'})
            self.client.post(self.login_url, {'phone_number': self.user.phone_number})
            otp = OTPCode.objects.filter(phone_number=self.user.phone_number).latest('created_at')
            response = self.client.post(self.verify_url, {'code': otp.code})

        self.assertRedirects(response, reverse('core:home'))

    def test_safe_next_redirects_after_login(self):
        target = reverse('cart:detail')
        with patch.object(OTPCode, 'send_otp', return_value=True):
            self.client.get(self.login_url, {'next': target})
            self.client.post(self.login_url, {'phone_number': self.user.phone_number})
            otp = OTPCode.objects.filter(phone_number=self.user.phone_number).latest('created_at')
            response = self.client.post(self.verify_url, {'code': otp.code})

        self.assertRedirects(response, target)


@override_settings(SECURE_SSL_REDIRECT=False, OTP_CONSOLE_DEBUG=False)
class OTPExposureTests(TestCase):
    def setUp(self):
        self.phone_number = '09120000102'

    def test_otp_is_not_printed_to_console_when_console_debug_is_off(self):
        otp = OTPCode.objects.create(phone_number=self.phone_number)
        output = io.StringIO()

        with patch('requests.post') as post, redirect_stdout(output):
            post.return_value.status_code = 200
            post.return_value.json.return_value = {'status': 1, 'data': 1}
            OTPCode.send_otp(self.phone_number, otp.code)

        self.assertNotIn(otp.code, output.getvalue())

    def test_model_string_does_not_contain_code(self):
        otp = OTPCode.objects.create(phone_number=self.phone_number)

        self.assertNotIn(otp.code, str(otp))

    def test_admin_changelist_and_change_page_do_not_show_code(self):
        admin_user = CustomUser.objects.create_superuser(
            phone_number='09120000103',
            password='test-password-123',
        )
        otp = OTPCode.objects.create(phone_number=self.phone_number)
        self.client.force_login(admin_user)

        changelist = self.client.get(reverse('admin:accounts_otpcode_changelist'))
        change_page = self.client.get(
            reverse('admin:accounts_otpcode_change', args=[otp.pk])
        )

        self.assertEqual(changelist.status_code, 200)
        self.assertEqual(change_page.status_code, 200)
        self.assertNotContains(changelist, otp.code)
        self.assertNotContains(change_page, otp.code)


class RedirectTargetValidationTests(TestCase):
    """Direct unit coverage for ``_safe_next_url`` edge cases."""

    def test_external_protocol_relative_and_malformed_targets_are_rejected(self):
        request = RequestFactory().get('/', HTTP_HOST='example.com')
        for candidate in (
            'https://evil.example/steal',
            'http://evil.example/steal',
            '//evil.example/steal',
            '///evil.example/steal',
            '\\\\evil.example\\steal',
            'javascript:alert(1)',
            'data:text/html,<script>alert(1)</script>',
            'ftp://evil.example/steal',
            'https://',
            'http://',
            '',
            None,
        ):
            self.assertIsNone(_safe_next_url(request, candidate), msg=repr(candidate))

    def test_same_host_relative_targets_are_accepted(self):
        request = RequestFactory().get('/', HTTP_HOST='example.com')
        self.assertEqual(_safe_next_url(request, '/cart/'), '/cart/')
        self.assertEqual(_safe_next_url(request, 'orders/'), 'orders/')
        self.assertEqual(
            _safe_next_url(request, 'https://example.com/orders/'),
            'https://example.com/orders/',
        )

    def test_insecure_or_cross_host_targets_are_rejected_when_request_is_secure(self):
        request = RequestFactory().get('/', secure=True, HTTP_HOST='example.com')
        self.assertEqual(_safe_next_url(request, '/orders/'), '/orders/')
        self.assertEqual(
            _safe_next_url(request, 'https://example.com/orders/'),
            'https://example.com/orders/',
        )
        self.assertIsNone(_safe_next_url(request, 'http://example.com/orders/'))
        self.assertIsNone(_safe_next_url(request, 'https://evil.example/orders/'))


class CsrfTrustedOriginsValidationTests(TestCase):
    """Production must trust only absolute HTTPS CSRF origins."""

    def test_development_accepts_http_and_https(self):
        self.assertEqual(
            parse_csrf_trusted_origins(
                'http://localhost:8000, https://example.com',
                is_production=False,
            ),
            ['http://localhost:8000', 'https://example.com'],
        )
        self.assertEqual(parse_csrf_trusted_origins('', is_production=False), [])

    def test_production_accepts_https_origins(self):
        self.assertEqual(
            parse_csrf_trusted_origins(
                'https://example.com,https://www.example.com',
                is_production=True,
            ),
            ['https://example.com', 'https://www.example.com'],
        )

    def test_production_rejects_missing_or_non_https_origins(self):
        for raw in (
            '',
            'http://example.com',
            'https://example.com,http://other.example',
            'example.com',
            'https://',
            'ftp://example.com',
        ):
            with self.assertRaises(ImproperlyConfigured, msg=repr(raw)):
                parse_csrf_trusted_origins(raw, is_production=True)
