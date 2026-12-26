from unittest.mock import patch

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestMailRetry(TransactionCase):
    def _queue(self, to='person@example.test'):
        return self.env['mail.mail']._mos_queue({'subject': 'Test', 'email_to': to, 'email_from': 'mos@example.test', 'body_html': '<p>x</p>', 'auto_delete': False})

    def _server(self):
        return self.env['ir.mail_server'].create({'name': 'Catcher', 'smtp_host': 'mail.invalid', 'smtp_port': 25})

    def _send_with_server_down(self, mail):
        with patch.object(self.registry['ir.mail_server'], '_connect__', side_effect=OSError('connection refused')):
            mail.send()

    def test_a_failed_message_is_tried_again_a_limited_number_of_times(self):
        self._server()
        mail = self._queue()
        for attempt in range(1, 6):
            self._send_with_server_down(mail)
            self.assertEqual(mail.state, 'exception')
            self.assertEqual(self.env['mail.mail']._mos_cron_retry(), 1)
            self.assertEqual((mail.state, mail.mos_attempts), ('outgoing', attempt))
        self._send_with_server_down(mail)
        self.assertEqual(self.env['mail.mail']._mos_cron_retry(), 0, 'it stops after five retries')
        self.assertEqual(mail.state, 'exception')

    def test_nothing_is_used_up_while_there_is_no_mail_server(self):
        self.env['ir.mail_server'].search([]).unlink()
        mail = self._queue()
        self._send_with_server_down(mail)
        self.assertEqual(self.env['mail.mail']._mos_cron_retry(), 0)
        self.assertEqual((mail.state, mail.mos_attempts), ('exception', 0))
        self._server()
        self.assertEqual(self.env['mail.mail']._mos_cron_retry(), 1)
        self.assertEqual(mail.state, 'outgoing')

    def test_a_bad_address_and_other_peoples_messages_are_left_alone(self):
        self._server()
        bad = self._queue('not-an-address')
        bad.write({'state': 'exception', 'failure_type': 'mail_email_invalid'})
        other = self.env['mail.mail'].create({'subject': 'Not ours', 'state': 'exception', 'failure_type': 'mail_smtp'})
        self.assertEqual(self.env['mail.mail']._mos_cron_retry(), 0)
        self.assertEqual((bad.state, other.state), ('exception', 'exception'))
