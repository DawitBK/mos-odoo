from datetime import timedelta

from odoo import fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    mos_credit_limit = fields.Float(string='Credit limit', help='Zero means no credit: every order is paid before release.')
    mos_credit_mode = fields.Selection(
        [('none', 'No check'), ('warn', 'Warn'), ('block', 'Block until approved')],
        string='Credit check',
        default='block',
        help='What happens when open invoices plus a new order exceed the limit.',
    )
    mos_credit_hold = fields.Boolean(string='Credit hold', tracking=True, help='Set by hand: no new order is approved and no delivery is released for this customer until it is taken off.')
    mos_customer_terms_days = fields.Integer(string='Customer payment terms (days)', help='How many days after the invoice date the customer has to pay.')
    mos_overdue_block_days = fields.Integer(string='Overdue days before orders need approval', help='A new order needs approval when an invoice is unpaid this many days after its due date. Zero means no check.')
    mos_payment_condition = fields.Selection(
        [('credit', 'On credit'), ('advance', 'Deposit before delivery'), ('cash', 'Cash sale: paid before the truck leaves')], string='Payment condition', default='credit', help='Proposed on each new order of this customer.'
    )
    mos_owed = fields.Float(compute='_compute_mos_owed', string='Owes us')

    def _compute_mos_owed(self):
        rows = self.env['mos.customer.balance'].sudo()._read_group([('customer_id', 'in', self.ids)], ['customer_id'], ['balance:sum'])
        owed = {c.id: b for c, b in rows}
        for p in self:
            p.mos_owed = owed.get(p.id, 0.0)

    def _mos_open_orders_value(self, except_order=None):
        """What confirmed credit orders still have to deliver, tax included. It counts in the exposure, so splitting an order does not
        get round the limit (FR-SAL-004, BR-SAL-01)."""
        self.ensure_one()
        orders = self.env['sale.order'].sudo().search([('partner_id', 'child_of', self.id), ('state', '=', 'sale'), ('mos_payment_condition', '=', 'credit')])
        if except_order:
            orders -= except_order
        return sum(order._mos_undelivered_value() for order in orders)

    def _mos_has_overdue(self):
        self.ensure_one()
        days = self.mos_overdue_block_days
        if not days:
            return False
        limit = fields.Date.context_today(self) - timedelta(days=days)
        return bool(self.env['mos.customer.invoice'].sudo().search_count([('customer_id', '=', self.id), ('balance', '>', 0.005), ('due_date', '<', limit)], limit=1))
