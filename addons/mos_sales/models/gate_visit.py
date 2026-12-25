from odoo import fields, models


class MosGateVisit(models.Model):
    _inherit = 'mos.gate.visit'

    delivery_order_id = fields.Many2one('mos.delivery.order', string='Delivery order', readonly=True, copy=False)

    def _exit_blockers(self):
        problems = super()._exit_blockers()
        if self.purpose == 'outbound_do' and (not self.delivery_order_id or self.delivery_order_id.state != 'dispatched'):
            problems.append(self.env._('the delivery has not been dispatched'))
        order, invoice = self.delivery_order_id.sudo().sale_id, self.delivery_order_id.sudo().invoice_id
        if invoice and order.mos_payment_condition == 'cash':
            if invoice.balance > 0.005:
                problems.append(self.env._('the cash sale is not paid (%.2f is still owed)', invoice.balance))
            if not invoice.fiscal_receipt_ref and self.env['ir.config_parameter'].sudo().get_bool('mos_sales.cash_needs_fiscal_receipt'):
                problems.append(self.env._('the fiscal receipt number is missing'))
        return problems
