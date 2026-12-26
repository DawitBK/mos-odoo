from odoo.tests import tagged

from odoo.addons.mos_procurement.tests.test_currency import ForeignOrder


@tagged('post_install', '-at_install')
class TestCurrencyReports(ForeignOrder):
    """Reports in company currency use the rate stored on the order (FR-MD-008, FR-INV-022)."""

    def test_outstanding_history_and_valuation_are_in_company_currency(self):
        po = self._foreign_po()
        self.env.flush_all()
        self.assertAlmostEqual(self.env['mos.po.outstanding'].search([('order_id', '=', po.id)]).value_outstanding, 10000.0)
        self.assertAlmostEqual(self.env['mos.price.history'].search([('order_id', '=', po.id)]).price, 10.0)
        picking = po.picking_ids
        picking.move_ids.write({'quantity': 1000, 'picked': True})
        picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids).button_validate()
        self.env.flush_all()
        row = self.env['mos.receipt.valuation'].search([('order_id', '=', po.id)])
        self.assertEqual((round(row.unit_price, 4), round(row.value, 2)), (10.0, 10000.0))
