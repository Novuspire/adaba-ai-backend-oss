import html
import unittest
from pathlib import Path
from unittest.mock import patch

from configs.app import app_settings
from includes.services.messaging.email.renderer import render_email


class EmailTemplateTests(unittest.TestCase):
    def test_all_html_email_templates_use_plain_branding_and_footer(self):
        root = Path(__file__).resolve().parents[1]
        templates = sorted([*(root / 'users/templates').glob('*.html'),
                            *(root / 'cases/templates').glob('*.html')])
        self.assertTrue(templates)
        context = {'user_name': 'Fictional Tester', 'user_email': 'tester@example.invalid',
                   'otp_code': '000000', 'case_no': 'TEST-001', 'expires_in_minutes': 15}
        # Legacy APP_NAME values must not leak into email headers, content or footers.
        with patch.object(app_settings, 'name', 'Ã€dÃ bÃ AI'):
            for template in templates:
                with self.subTest(template=template.name):
                    rendered = html.unescape(render_email(template.name, context, template_dir=template.parent))
                    self.assertIn('Justice Intake', rendered)
                    self.assertIn('Copyright ', rendered)
                    self.assertIn('Justice Intake. All rights reserved.', rendered)
                    self.assertIn('<meta charset="UTF-8"', rendered)
                    self.assertTrue(rendered.isascii())

    def test_real_names_keep_unicode_and_are_html_escaped(self):
        rendered = render_email('password_reset.html', {
            'user_name': 'Zoë Ọlá <script>', 'otp_code': '000000',
        }, template_dir='users/templates')
        self.assertIn('Zoë Ọlá &lt;script&gt;', rendered)
        self.assertNotIn('ZoÃ', rendered)


class InvitationEmailBrandTests(unittest.IsolatedAsyncioTestCase):
    async def test_invitation_subject_and_body_use_the_same_plain_email_brand(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from users.routers.invitations import deliver
        from includes.services.messaging.email.schemas import EmailResponse
        service = AsyncMock()
        service.send_simple.return_value = EmailResponse(success=True, provider='resend')
        with patch('users.routers.invitations.get_email_service', return_value=service), \
             patch('users.routers.invitations.email_settings.provider', 'resend'), \
             patch.object(app_settings, 'frontend_url', 'https://example.invalid'), \
             patch.object(app_settings, 'name', 'Ã€dÃ bÃ AI'):
            await deliver(SimpleNamespace(email='tester@example.invalid', role='lawyer'), 'fictional-token')
        message = service.send_simple.call_args.kwargs
        self.assertEqual(message['subject'], 'Justice Intake - invitation')
        self.assertIn('join Justice Intake as a lawyer', message['text'])
        self.assertTrue(message['text'].isascii())
