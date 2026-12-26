from odoo import api, fields, models, tools

# Failures worth another try: the server could not be reached, or refused for a reason Odoo cannot name. A missing or malformed
# address does not get better by waiting. Odoo leaves the type empty when it cannot connect at all.
TRANSIENT = ('mail_smtp', 'unknown', False)
MAX_ATTEMPTS = 5


class MailMail(models.Model):
    """Odoo leaves a failed message failed until somebody presses Retry. MOS messages are queued again by themselves, a limited
    number of times, and only while an outgoing mail server is configured, so nothing is used up while there is none."""

    _inherit = 'mail.mail'

    mos_retry = fields.Boolean('MOS message', readonly=True, copy=False, index=True)
    mos_attempts = fields.Integer('Retries', readonly=True, copy=False)

    @api.model
    def _mos_server_ready(self):
        return bool(self.env['ir.mail_server'].sudo().search_count([], limit=1)) or tools.config.get('smtp_server') not in (False, None, '', 'localhost')

    @api.model
    def _mos_queue(self, values):
        """Queue one MOS message and ask the mail queue to run now instead of at its next hourly turn."""
        company = self.env.company.sudo()
        if company.email:
            values.setdefault('email_from', company.email_formatted)
        mail = self.sudo().create(dict(values, mos_retry=True))
        self.env.ref('mail.ir_cron_mail_scheduler_action').sudo()._trigger()
        return mail

    @api.model
    def _mos_cron_retry(self):
        if not self._mos_server_ready():
            return 0
        failed = self.sudo().search([('mos_retry', '=', True), ('state', '=', 'exception'), ('failure_type', 'in', TRANSIENT), ('mos_attempts', '<', MAX_ATTEMPTS)])
        for mail in failed:
            mail.write({'state': 'outgoing', 'mos_attempts': mail.mos_attempts + 1})
        if failed:
            self.env.ref('mail.ir_cron_mail_scheduler_action').sudo()._trigger()
        return len(failed)
