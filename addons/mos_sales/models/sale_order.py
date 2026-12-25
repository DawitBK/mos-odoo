from odoo import api, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    """A customer's order. Credit exposure is checked before it can be confirmed, and again when a truck is released: open invoices,
    orders still to be delivered and this order together must stay inside the customer's limit, or the order goes through the approval
    matrix first (FR-SAL-004, 016, BR-SAL-01)."""

    _name = 'sale.order'
    _inherit = ['sale.order', 'mos.approvable']

    mos_exposure = fields.Float(compute='_compute_mos_exposure', string='Exposure with this order')
    mos_credit_exceeded = fields.Boolean(compute='_compute_mos_exposure', string='Over the credit limit')
    mos_credit_reason = fields.Char(compute='_compute_mos_exposure', string='Why the order needs approval')
    mos_payment_condition = fields.Selection(
        [('credit', 'On credit'), ('advance', 'Deposit before delivery'), ('cash', 'Cash sale: paid before the truck leaves')],
        string='Payment condition',
        compute='_compute_mos_payment_condition',
        store=True,
        readonly=False,
        precompute=True,
        help='A deposit order is released only when its deposits cover it; a cash sale leaves the gate only when its invoice is paid (FR-SAL-008, 013).',
    )
    mos_deposit_ids = fields.One2many('mos.receipt', 'sale_id', string='Deposits')
    mos_deposit_total = fields.Float(compute='_compute_mos_deposit_total', string='Deposits received')
    mos_delivery_ids = fields.One2many('mos.delivery.order', 'sale_id', string='Delivery orders')

    @api.depends('partner_id')
    def _compute_mos_payment_condition(self):
        for order in self:
            order.mos_payment_condition = order.partner_id.commercial_partner_id.mos_payment_condition or 'credit'

    @api.depends('mos_deposit_ids.amount', 'mos_deposit_ids.state')
    def _compute_mos_deposit_total(self):
        for order in self:
            order.mos_deposit_total = sum(order.sudo().mos_deposit_ids.filtered(lambda r: r.state == 'posted').mapped('amount'))

    def _mos_undelivered_value(self):
        """The part of the order, tax included, that has not left yet. An order with no open delivery is finished, even if short."""
        self.ensure_one()
        value = 0.0
        for line in self.order_line.filtered(lambda l: l.product_id and not l.display_type and l.product_uom_qty):
            if line.product_id.is_storable:
                left = sum(m.product_uom_qty for m in line.move_ids if m.state not in ('done', 'cancel') and m.location_dest_id.usage == 'customer')
            else:
                left = max(line.product_uom_qty - line.qty_delivered, 0.0)
            value += line.price_total * min(left / line.product_uom_qty, 1.0)
        return value

    @api.depends('amount_total', 'partner_id', 'partner_id.mos_credit_limit', 'partner_id.mos_credit_mode', 'partner_id.mos_overdue_block_days', 'mos_payment_condition')
    def _compute_mos_exposure(self):
        for order in self:
            partner = order.partner_id.commercial_partner_id
            mine = order.sudo()._mos_undelivered_value() if order.state == 'sale' else order.amount_total
            order.mos_exposure = partner.mos_owed + (partner._mos_open_orders_value(order._origin) if partner else 0.0) + mine
            checked = bool(partner) and partner.mos_credit_mode != 'none' and order.mos_payment_condition == 'credit'
            over = checked and order.mos_exposure > partner.mos_credit_limit + 0.005
            overdue = checked and partner._mos_has_overdue()
            order.mos_credit_exceeded = bool(over or overdue)
            reasons = []
            if over:
                reasons.append(self.env._('exposure %(exposure).2f is above the limit of %(limit).2f', exposure=order.mos_exposure, limit=partner.mos_credit_limit))
            if overdue:
                reasons.append(self.env._('an invoice is more than %s days overdue', partner.mos_overdue_block_days))
            order.mos_credit_reason = '; '.join(reasons)

    def _mos_approval_amount(self):
        self.ensure_one()
        return self.amount_total

    def _mos_approval_site(self):
        self.ensure_one()
        return self.env['mos.site'].sudo().search([('warehouse_id', '=', self.warehouse_id.id)], limit=1)

    def _mos_approval_required(self):
        self.ensure_one()
        if self.mos_credit_exceeded and self.partner_id.commercial_partner_id.mos_credit_mode == 'block':
            return True
        return bool(super()._mos_approval_required())

    def _mos_submit_possible(self):
        # An order over its credit limit but with no matching band still needs somebody: surface it clearly.
        self.ensure_one()
        return bool(self.env['mos.approval.rule'].sudo().matching('sale.order', self._mos_approval_amount(), self._mos_approval_site()))

    def action_mos_submit_approval(self):
        self._mos_check_hold()
        for order in self:
            if not order._mos_submit_possible():
                raise UserError(self.env._('The approval matrix has no rule for this order, so nobody can approve its credit exposure. Ask an administrator to add one.'))
        return super().action_mos_submit_approval()

    def _mos_check_hold(self):
        for order in self:
            partner = order.partner_id.commercial_partner_id
            if partner.mos_credit_hold:
                raise UserError(self.env._('%s is on credit hold: nothing is ordered or delivered until finance takes the hold off.', partner.display_name))

    def action_confirm(self):
        for order in self.filtered(lambda o: o.state in ('draft', 'sent')):
            order._mos_check_hold()
            order._mos_require_approved()
        return super().action_confirm()

    def action_mos_create_delivery(self):
        self.ensure_one()
        if self.state != 'sale':
            raise UserError(self.env._('Confirm the order before preparing a delivery.'))
        delivery = self.env['mos.delivery.order'].create({'sale_id': self.id})
        return {'type': 'ir.actions.act_window', 'res_model': 'mos.delivery.order', 'res_id': delivery.id, 'view_mode': 'form'}
