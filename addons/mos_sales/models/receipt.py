from odoo import api, fields, models
from odoo.exceptions import UserError


class MosReceipt(models.Model):
    """Money received from a customer: against an invoice, or as an advance before delivery (FR-SAL-013).
    Gap-free numbered and immutable. A cash receipt belongs to the cashier's open session (FR-SAL-014)."""

    _name = 'mos.receipt'
    _inherit = ['mos.posted']
    _description = 'MOS customer receipt'
    _order = 'id desc'
    _mos_final_states = ('posted', 'reversed')
    _mos_editable_after_post = {'state', 'reversed_by_id', 'reversed_on', 'reverse_reason'}

    name = fields.Char(readonly=True, copy=False, default='New')
    customer_id = fields.Many2one('res.partner', required=True)
    invoice_id = fields.Many2one('mos.customer.invoice', domain="[('balance', '>', 0)]", help='Leave empty for an advance (cash before delivery).')
    sale_id = fields.Many2one('sale.order', string='Deposit for order', help='The order this deposit was paid for. It is set off against the invoices of that order as they are raised (FR-SAL-013).')
    allocation_ids = fields.One2many('mos.receipt.allocation', 'receipt_id', string='Set off against')
    unallocated = fields.Float(compute='_compute_unallocated', string='Not yet set off', help='The part of an advance that no invoice has used yet.')
    amount = fields.Float(required=True)
    date = fields.Date(default=fields.Date.context_today)
    method = fields.Selection([('cash', 'Cash'), ('transfer', 'Bank transfer'), ('cheque', 'Cheque'), ('wallet', 'Mobile money')], required=True, default='cash')
    reference = fields.Char(string='Slip or reference')
    session_id = fields.Many2one('mos.cash.session', readonly=True)
    received_by_id = fields.Many2one('res.users', default=lambda s: s.env.user, readonly=True)
    state = fields.Selection([('posted', 'Posted'), ('reversed', 'Reversed')], default='posted', readonly=True)
    reversed_by_id = fields.Many2one('res.users', readonly=True)
    reversed_on = fields.Date(readonly=True)
    reverse_reason = fields.Char(readonly=True)

    @api.depends('amount', 'invoice_id', 'state', 'allocation_ids.amount')
    def _compute_unallocated(self):
        for receipt in self:
            open_advance = receipt.state == 'posted' and not receipt.invoice_id
            receipt.unallocated = round(receipt.amount - sum(receipt.allocation_ids.mapped('amount')), 2) if open_advance else 0.0

    def _mos_allocate_to(self, invoices):
        """Set these advances off against the invoices, oldest first, until either runs out."""
        for receipt in self.sudo().sorted('id'):
            for invoice in invoices.sudo().filtered(lambda i: i.customer_id == receipt.customer_id and i.balance > 0.005).sorted('id'):
                amount = round(min(receipt.unallocated, invoice.balance), 2)
                if amount <= 0.005:
                    break
                self.env['mos.receipt.allocation'].sudo().create({'receipt_id': receipt.id, 'invoice_id': invoice.id, 'amount': amount})
                self.env['mos.audit.event'].record('advance_allocated', receipt, f'{receipt.name}: {amount} to {invoice.name}')

    def action_allocate(self):
        """Set an advance off against the open invoices of the customer, oldest first."""
        if not self.env.user.has_group('mos_sales.group_mos_sales_cashier') and not self.env.user.has_group('mos_core.group_mos_admin'):
            raise UserError(self.env._('Only a cashier can set an advance off against invoices.'))
        for receipt in self:
            if receipt.unallocated <= 0.005:
                raise UserError(self.env._('Nothing of this receipt is left to set off.'))
            open_invoices = self.env['mos.customer.invoice'].sudo().search([('customer_id', '=', receipt.customer_id.id), ('balance', '>', 0.005)], order='id')
            if not open_invoices:
                raise UserError(self.env._('%s has no unpaid invoice.', receipt.customer_id.display_name))
            receipt._mos_allocate_to(open_invoices)

    def action_reverse(self, reason=''):
        """A receipt that was wrong, or a cheque that bounced: the invoice owes the money again and the customer's balance rises (E55, FR-SAL-008).
        The number stays; only a finance manager other than the person who took the money reverses it."""
        user = self.env.user
        if not (user.has_group('mos_approvals.group_mos_finance_manager') or user.has_group('mos_core.group_mos_admin')):
            raise UserError(self.env._('Only a finance manager can reverse a receipt.'))
        if not (reason or '').strip():
            raise UserError(self.env._('Say why the receipt is reversed.'))
        for receipt in self:
            if receipt.state != 'posted':
                raise UserError(self.env._('This receipt is already reversed.'))
            if receipt.received_by_id == user and not user.has_group('mos_core.group_mos_admin'):
                raise UserError(self.env._('The person who took the money cannot reverse the receipt.'))
            if receipt.session_id and receipt.session_id.state == 'closed':
                raise UserError(self.env._('The cash session of this receipt is closed: a cash refund is made through a new entry, not by reversing the receipt.'))
            receipt.sudo().write({'state': 'reversed', 'reversed_by_id': user.id, 'reversed_on': fields.Date.context_today(self), 'reverse_reason': reason})
            self.env['mos.audit.event'].record('receipt_reversed', receipt, f'{receipt.name}: {receipt.amount} from {receipt.customer_id.display_name}: {reason}')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals['amount'] <= 0:
                raise UserError(self.env._('A receipt must be for more than zero.'))
            invoice = self.env['mos.customer.invoice'].browse(vals.get('invoice_id'))
            if invoice:
                if invoice.customer_id.id != vals['customer_id']:
                    raise UserError(self.env._('That invoice belongs to another customer.'))
                if vals['amount'] > invoice.balance + 0.005:
                    raise UserError(self.env._('The receipt is more than the %s still owed on the invoice; record the rest as an advance.', invoice.balance))
            order = self.env['sale.order'].sudo().browse(vals.get('sale_id'))
            if order and (invoice or order.partner_id.commercial_partner_id.id != vals['customer_id']):
                raise UserError(self.env._('A deposit is paid by the customer of its order, and not against an invoice.'))
            if vals.get('method', 'cash') == 'cash':
                session = self.env['mos.cash.session'].search([('user_id', '=', self.env.uid), ('state', '=', 'open')], limit=1)
                if not session:
                    raise UserError(self.env._('Open your cash session before taking cash.'))
                vals['session_id'] = session.id
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('mos.receipt')
        return super().create(vals_list)


class MosReceiptAllocation(models.Model):
    """The part of an advance that settles one invoice. Never changed: reversing the receipt undoes it."""

    _name = 'mos.receipt.allocation'
    _description = 'MOS advance set off against an invoice'
    _order = 'id'

    receipt_id = fields.Many2one('mos.receipt', required=True, ondelete='restrict', index=True)
    invoice_id = fields.Many2one('mos.customer.invoice', required=True, ondelete='restrict', index=True)
    date = fields.Date(default=fields.Date.context_today, readonly=True)
    amount = fields.Float(required=True)

    _positive = models.Constraint('CHECK(amount > 0)', 'An advance is set off for more than zero.')

    def write(self, vals):
        raise UserError(self.env._('A set-off cannot be changed: reverse the receipt instead.'))

    def unlink(self):
        if self.env.context.get('module'):  # uninstall
            return super().unlink()
        raise UserError(self.env._('A set-off cannot be changed: reverse the receipt instead.'))


class MosCashSession(models.Model):
    """A cashier's till: open with a float, take receipts, count at close, explain any difference (FR-SAL-014)."""

    _name = 'mos.cash.session'
    _inherit = ['mos.audited', 'mail.thread']
    _description = 'MOS cash session'
    _order = 'id desc'

    name = fields.Char(readonly=True, copy=False, default='New')
    user_id = fields.Many2one('res.users', required=True, default=lambda s: s.env.user, readonly=True)
    opened_at = fields.Datetime(default=fields.Datetime.now, readonly=True)
    closed_at = fields.Datetime(readonly=True)
    float_amount = fields.Float(string='Opening float', required=True)
    receipt_ids = fields.One2many('mos.receipt', 'session_id')
    cash_received = fields.Float(compute='_compute_expected', string='Cash received')
    expected_cash = fields.Float(compute='_compute_expected', string='Cash that should be in the till')
    counted_cash = fields.Float()
    variance = fields.Float(compute='_compute_expected')
    variance_reason = fields.Char()
    state = fields.Selection([('open', 'Open'), ('closed', 'Closed')], default='open', readonly=True, tracking=True)

    @api.depends('receipt_ids.amount', 'receipt_ids.state', 'float_amount', 'counted_cash', 'state')
    def _compute_expected(self):
        for s in self:
            s.cash_received = sum(s.receipt_ids.filtered(lambda r: r.method == 'cash' and r.state == 'posted').mapped('amount'))
            s.expected_cash = s.float_amount + s.cash_received
            s.variance = round(s.counted_cash - s.expected_cash, 2) if s.state == 'closed' else 0.0

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if self.search_count([('user_id', '=', vals.get('user_id', self.env.uid)), ('state', '=', 'open')]):
                raise UserError(self.env._('You already have an open cash session.'))
            if vals.get('name', 'New') == 'New':
                vals['name'] = self.env['ir.sequence'].next_by_code('mos.cash.session')
        return super().create(vals_list)

    def action_close_form(self):
        for s in self:
            s.action_close(s.counted_cash, s.variance_reason or '')

    def action_close(self, counted, reason=''):
        for s in self:
            if s.state != 'open':
                raise UserError(self.env._('This session is already closed.'))
            if s.user_id != self.env.user:
                raise UserError(self.env._('Only the cashier who opened the session can close it.'))
            variance = round(counted - s.expected_cash, 2)
            if abs(variance) > 0.005 and not reason:
                raise UserError(self.env._('The till is %(v)s off: write the reason before closing.', v=variance))
            s.write({'state': 'closed', 'closed_at': fields.Datetime.now(), 'counted_cash': counted, 'variance_reason': reason or False})
            self.env['mos.audit.event'].record('cash_session_closed', s, f'{s.name}: variance {variance}')
