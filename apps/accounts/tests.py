from datetime import timedelta
from unittest.mock import patch

from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import CustomUser, OTPCode

class OTPLoginRedirectTests(TestCase):
    def setUp(self):
        self.phone_number = '09123456789'
        self.login_url = reverse('accounts:login')
        self.verify_url = reverse('accounts:verify_otp')
        self.resend_url = reverse('accounts:resend_otp')
        self.complete_profile_url = reverse('accounts:complete_profile')

    def _login_and_get_raw_code(self, url, phone_number):
        with patch.object(OTPCode, 'send_otp', return_value=True) as mock_send:
            response = self.client.post(url, {'phone_number': phone_number})
        raw_code = mock_send.call_args[0][1]
        return response, raw_code

    def test_login_redirect_existing_user(self):
        """
        An existing user with a completed profile should be redirected to the 'next' URL
        after entering the correct OTP code.
        """
        # Create the user first
        CustomUser.objects.create(phone_number=self.phone_number, full_name='Test User')

        # Step 1: GET request to login with next parameter
        next_path = reverse('accounts:profile')
        response = self.client.get(f"{self.login_url}?next={next_path}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session.get('next'), next_path)

        # Step 2: POST request to login
        response, raw_code = self._login_and_get_raw_code(
            f"{self.login_url}?next={next_path}",
            self.phone_number,
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.verify_url)

        # Get the generated OTP record and confirm it is hashed
        otp = OTPCode.objects.filter(phone_number=self.phone_number, is_used=False).first()
        self.assertIsNotNone(otp)
        self.assertNotEqual(otp.code, raw_code)
        self.assertTrue(otp.check_code(raw_code))

        # Step 3: POST request to verify OTP
        response = self.client.post(self.verify_url, {
            'code': raw_code
        })
        self.assertEqual(response.status_code, 302)
        # Verify redirect to next_path
        self.assertRedirects(response, next_path)
        # Session 'next' should be popped/cleared
        self.assertNotIn('next', self.client.session)

    def test_login_redirect_new_user(self):
        """
        A new user (without a full name) should be redirected to complete profile,
        and then to the 'next' URL after completing their profile.
        """
        # Step 1: GET request to login with next parameter
        next_path = reverse('accounts:profile')
        response = self.client.get(f"{self.login_url}?next={next_path}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session.get('next'), next_path)

        # Step 2: POST request to login
        response, raw_code = self._login_and_get_raw_code(
            f"{self.login_url}?next={next_path}",
            self.phone_number,
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.verify_url)

        # Step 3: POST request to verify OTP
        with patch('apps.accounts.views.notify_admin_new_user'):
            response = self.client.post(self.verify_url, {
                'code': raw_code
            })
        self.assertEqual(response.status_code, 302)
        # Should redirect to complete profile
        self.assertRedirects(response, self.complete_profile_url)
        # Session 'next' should still be preserved
        self.assertEqual(self.client.session.get('next'), next_path)

        # Step 4: POST request to complete profile
        response = self.client.post(self.complete_profile_url, {
            'full_name': 'New Test User',
            'email': 'newuser@example.com'
        })
        self.assertEqual(response.status_code, 302)
        # Should redirect to next_path
        self.assertRedirects(response, next_path)
        # Session 'next' should be popped/cleared
        self.assertNotIn('next', self.client.session)

    def test_login_no_redirect(self):
        """
        If there is no 'next' URL in session, the user should be redirected
        to the homepage (core:home) by default.
        """
        # Create user
        CustomUser.objects.create(phone_number=self.phone_number, full_name='Test User')

        # GET request to login without next parameter
        response = self.client.get(self.login_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('next', self.client.session)

        # POST request to login
        response, raw_code = self._login_and_get_raw_code(
            self.login_url,
            self.phone_number,
        )
        self.assertEqual(response.status_code, 302)
        self.assertRedirects(response, self.verify_url)

        # POST request to verify OTP
        response = self.client.post(self.verify_url, {
            'code': raw_code
        })
        self.assertEqual(response.status_code, 302)
        # Should redirect to home page
        self.assertRedirects(response, reverse('core:home'))
        self.assertNotIn('next', self.client.session)

    def test_otp_code_is_stored_as_hash_not_plaintext(self):
        with patch.object(OTPCode, 'send_otp', return_value=True) as mock_send:
            otp, sent = OTPCode.create_otp(self.phone_number)
        raw_code = mock_send.call_args[0][1]

        self.assertTrue(sent)
        otp.refresh_from_db()
        self.assertNotEqual(otp.code, raw_code)
        self.assertEqual(len(otp.code), 64)
        self.assertTrue(otp.check_code(raw_code))
        self.assertFalse(otp.check_code('00000' if raw_code != '00000' else '11111'))

    def test_verify_and_consume_only_succeeds_once(self):
        with patch.object(OTPCode, 'send_otp', return_value=True) as mock_send:
            otp, sent = OTPCode.create_otp(self.phone_number)
        raw_code = mock_send.call_args[0][1]
        self.assertTrue(sent)

        self.assertEqual(OTPCode.verify_and_consume(self.phone_number, raw_code), 'valid')
        self.assertEqual(OTPCode.verify_and_consume(self.phone_number, raw_code), 'invalid')
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)

    def test_verify_and_consume_locks_after_max_attempts(self):
        with patch.object(OTPCode, 'send_otp', return_value=True) as mock_send:
            otp, sent = OTPCode.create_otp(self.phone_number)
        raw_code = mock_send.call_args[0][1]
        wrong_code = '00000' if raw_code != '00000' else '11111'
        self.assertTrue(sent)

        for _ in range(OTPCode.MAX_ATTEMPTS - 1):
            self.assertEqual(OTPCode.verify_and_consume(self.phone_number, wrong_code), 'invalid')

        self.assertEqual(
            OTPCode.verify_and_consume(self.phone_number, wrong_code),
            'too_many_attempts',
        )
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)
        self.assertEqual(otp.attempts, OTPCode.MAX_ATTEMPTS)
        self.assertEqual(OTPCode.verify_and_consume(self.phone_number, raw_code), 'invalid')

    def test_resend_otp_requires_post_and_renders_csrf_form(self):
        session = self.client.session
        session['otp_phone'] = self.phone_number
        session.save()

        get_response = self.client.get(self.resend_url)
        self.assertEqual(get_response.status_code, 405)

        verify_page = self.client.get(self.verify_url)
        self.assertEqual(verify_page.status_code, 200)
        self.assertContains(verify_page, f'action="{self.resend_url}"')
        self.assertContains(verify_page, 'csrfmiddlewaretoken')

    def test_login_does_not_show_success_when_sms_fails(self):
        with patch.object(OTPCode, 'send_otp', return_value=False):
            response = self.client.post(self.login_url, {'phone_number': self.phone_number})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('otp_phone', self.client.session)
        msgs = [(m.level_tag, str(m)) for m in get_messages(response.wsgi_request)]
        self.assertFalse(any(tag == 'success' for tag, _ in msgs))
        self.assertTrue(any(tag == 'error' for tag, _ in msgs))
        otp = OTPCode.objects.filter(phone_number=self.phone_number).latest('created_at')
        self.assertTrue(otp.is_used)

    def test_resend_does_not_show_success_when_sms_fails(self):
        session = self.client.session
        session['otp_phone'] = self.phone_number
        session.save()

        old_otp = OTPCode.objects.create(phone_number=self.phone_number)
        OTPCode.objects.filter(pk=old_otp.pk).update(
            created_at=timezone.now() - timedelta(seconds=61)
        )

        with patch.object(OTPCode, 'send_otp', return_value=False):
            response = self.client.post(self.resend_url)

        self.assertRedirects(response, self.verify_url)
        msgs = [(m.level_tag, str(m)) for m in get_messages(response.wsgi_request)]
        self.assertFalse(any(tag == 'success' for tag, _ in msgs))
        self.assertTrue(any(tag == 'error' for tag, _ in msgs))
