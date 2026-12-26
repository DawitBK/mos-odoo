from odoo import Command, fields
from odoo.tests import TransactionCase, tagged


class ForeignOrder(TransactionCase):
    """A confirmed order of 1000 units at 5.00 in a currency of which one company unit buys 0.5: 10.00 each in company money."""

    def _foreign_po(self):
        currency = self.env['res.currency'].with_context(active_test=False).search([('name', 'in', ('EUR', 'USD')), ('id', '!=', self.env.company.currency_id.id)], limit=1)
        currency.active = True
        today = fields.Date.context_today(currency)
        self.env['res.currency.rate'].create({'currency_id': currency.id, 'name': today, 'rate': 0.5, 'company_id': self.env.company.id})
        supplier = self.env['res.partner'].create({'name': 'Overseas', 'supplier_rank': 1})
        self.product = self.env['product.product'].create({'name': 'Imported', 'type': 'consu', 'is_storable': True})
        po = self.env['purchase.order'].create(
            {'partner_id': supplier.id, 'currency_id': currency.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 1000, 'price_unit': 5.0})]}
        )
        po.button_confirm()
        return po


@tagged('post_install', '-at_install')
class TestAmendmentCurrency(ForeignOrder):
    def test_an_amendment_is_approved_on_its_value_in_company_currency(self):
        """FR-MD-008: the approval limits are in company money."""
        po = self._foreign_po()
        amendment = self.env['mos.po.amendment'].create(
            {'purchase_id': po.id, 'reason': 'More', 'line_ids': [Command.create({'po_line_id': po.order_line.id, 'new_qty': 2000, 'new_price': 5.0})]}
        )
        self.assertAlmostEqual(amendment.new_total, 10000.0, msg='shown in the order currency')
        self.assertAlmostEqual(amendment._mos_approval_amount(), 20000.0)
