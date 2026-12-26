from odoo import Command, api, fields, models
from odoo.exceptions import UserError, ValidationError


class MosOpeningBalance(models.Model):
    """What suppliers and customers still owed at go-live (FR-PLT-047), one line per unpaid document. Lines are loaded with the standard
    import (its Test is the dry run, and a file loads completely or not at all), checked, and posted by finance. Posting makes an ordinary
    open invoice, so it is aged, paid and shown on statements like any other, but it is not a purchase or a sale: it stays out of the VAT
    register, the journal export and the sales figures."""

    _name = 'mos.opening.balance'
    _description = 'MOS opening balance'
    _order = 'side, partner_id, date'
    _rec_name = 'reference'

    side = fields.Selection([('supplier', 'We owe the supplier'), ('customer', 'The customer owes us')], required=True)
    partner_id = fields.Many2one('res.partner', required=True, string='Supplier or customer')
    reference = fields.Char(required=True, string='Invoice number')
    date = fields.Date(required=True, string='Invoice date')
    amount = fields.Float(required=True, string='Still unpaid', digits=(16, 2))
    state = fields.Selection([('draft', 'Draft'), ('posted', 'Posted')], default='draft', required=True, readonly=True, copy=False)
    supplier_invoice_id = fields.Many2one('mos.supplier.invoice', readonly=True, copy=False)
    customer_invoice_id = fields.Many2one('mos.customer.invoice', readonly=True, copy=False)

    _once = models.Constraint('unique(side, partner_id, reference)', 'This invoice number is already listed for this supplier or customer.')

    @api.constrains('amount', 'date')
    def _check_values(self):
        for line in self:
            if line.amount <= 0:
                raise ValidationError(self.env._('%s: the unpaid amount must be above zero.', line.reference))
            if line.date > fields.Date.context_today(line):
                raise ValidationError(self.env._('%s: the invoice date is in the future.', line.reference))

    def write(self, vals):
        if any(line.state == 'posted' for line in self):
            raise UserError(self.env._('A posted opening balance cannot be changed.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_posted(self):
        if any(line.state == 'posted' for line in self):
            raise UserError(self.env._('A posted opening balance cannot be deleted.'))

    def action_post(self):
        user = self.env.user
        if not (user.has_group('mos_approvals.group_mos_finance_manager') or user.has_group('mos_core.group_mos_admin')):
            raise UserError(self.env._('Only the finance manager can post opening balances.'))
        product = self.env.ref('mos_finance_plus.product_opening_balance')
        for line in self.filtered(lambda b: b.state == 'draft'):
            if line.side == 'supplier':
                invoice = self.env['mos.supplier.invoice'].sudo().create(
                    {
                        'mos_opening': True,
                        'supplier_id': line.partner_id.id,
                        'supplier_ref': line.reference,
                        'invoice_date': line.date,
                        'vat_pct': 0.0,
                        'wht_pct': 0.0,
                        'line_ids': [Command.create({'product_id': product.id, 'qty': 1.0, 'unit_price': line.amount})],
                    }
                )
                invoice.write({'state': 'payable', 'match_state': 'matched'})
                link = {'supplier_invoice_id': invoice.id}
            else:
                invoice = self.env['mos.customer.invoice'].sudo().create(
                    {'mos_opening': True, 'name': f'OB-{line.reference}', 'customer_id': line.partner_id.id, 'date': line.date, 'product_id': product.id, 'qty': 1.0, 'unit_price': line.amount, 'vat_pct': 0.0}
                )
                link = {'customer_invoice_id': invoice.id}
            line.write(dict(link, state='posted'))
            self.env['mos.audit.event'].record('opening_balance_posted', line, f'{line.partner_id.name} {line.reference}: {line.amount:,.2f}')


class MosSupplierInvoice(models.Model):
    _inherit = 'mos.supplier.invoice'

    mos_opening = fields.Boolean('Opening balance', readonly=True, copy=False)
    purchase_id = fields.Many2one(required=False)

    @api.constrains('purchase_id', 'mos_opening', 'supplier_id')  # supplier_id: set on every create
    def _check_order(self):
        for invoice in self:
            if not invoice.purchase_id and not invoice.mos_opening:
                raise ValidationError(self.env._('A supplier invoice needs its purchase order.'))

    def _mos_check_dates(self):
        # What was owed at go-live is older than any backdating window.
        return super(MosSupplierInvoice, self.filtered(lambda i: not i.mos_opening))._mos_check_dates()

    def action_match(self):
        if any(self.mapped('mos_opening')):
            raise UserError(self.env._('An opening balance has no order to match.'))
        return super().action_match()


class MosCustomerInvoice(models.Model):
    _inherit = 'mos.customer.invoice'

    def _mos_check_dates(self):
        return super(MosCustomerInvoice, self.filtered(lambda i: not i.mos_opening))._mos_check_dates()
