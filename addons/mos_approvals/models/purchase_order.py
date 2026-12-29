from odoo import api, models
from odoo.exceptions import UserError


class PurchaseOrder(models.Model):
    _name = 'purchase.order'
    _inherit = ['purchase.order', 'mos.approvable']

    def _mos_approval_amount(self):
        self.ensure_one()
        return self.currency_id._convert(self.amount_total, self.company_id.currency_id, self.company_id, self.date_order or self.create_date) if self.currency_id else self.amount_total

    def _mos_approval_site(self):
        self.ensure_one()
        return self.env['mos.site'].sudo().search([('warehouse_id', '=', self.picking_type_id.warehouse_id.id)], limit=1)

    def button_confirm(self):
        # A purchase order inside an approval band cannot be confirmed until its chain has approved it.
        for order in self.filtered(lambda o: o.state in ('draft', 'sent')):
            order._mos_require_approved()
        return super().button_confirm()

    def _mos_check_not_pending(self):
        for order in self:
            if order.mos_approval_state == 'pending':
                raise UserError(self.env._('%s is waiting for approval and cannot be edited; recall it first.', order.display_name))

    def write(self, vals):
        # Once submitted, the content is locked until the chain decides (a returned document opens again). A new supplier after the
        # approval is a different order: it is approved again.
        if self.env.context.get('mos_approval_internal'):
            return super().write(vals)
        if {'order_line', 'partner_id', 'amount_total', 'date_order'} & set(vals):
            self._mos_check_not_pending()
        if 'partner_id' in vals:
            self.filtered(lambda o: o.state in ('draft', 'sent') and o.partner_id.id != vals['partner_id'])._mos_void_approval('another supplier')
        return super().write(vals)


class PurchaseOrderLine(models.Model):
    _inherit = 'purchase.order.line'

    _mos_approved_content = ('product_id', 'product_qty', 'price_unit', 'discount', 'product_uom_id')

    def _mos_content_changes(self, vals):
        """The lines whose approved content these values really change; an order that is already confirmed has its own amendment rules."""
        def value(line, name):
            return line[name].id if line._fields[name].type == 'many2one' else line[name]

        names = [name for name in self._mos_approved_content if name in vals and name in self._fields]
        return self.filtered(lambda l: l.order_id.state in ('draft', 'sent') and any(value(l, name) != vals[name] for name in names))

    def write(self, vals):
        changed = self._mos_content_changes(vals)
        changed.order_id._mos_check_not_pending()
        result = super().write(vals)
        changed.order_id._mos_void_approval('its lines changed')
        return result

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        orders = lines.order_id.filtered(lambda o: o.state in ('draft', 'sent'))
        orders._mos_check_not_pending()
        orders._mos_void_approval('a line was added')
        return lines
