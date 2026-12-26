from odoo import fields
from odoo.tests import tagged

from odoo.addons.mos_procurement.tests.test_currency import ForeignOrder


@tagged('post_install', '-at_install')
class TestCurrencyGrni(ForeignOrder):
    def test_goods_received_not_invoiced_is_valued_in_company_currency(self):
        """FR-MD-008."""
        po = self._foreign_po()
        picking = po.picking_ids
        picking.move_ids.write({'quantity': 1000, 'picked': True})
        picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids).button_validate()
        report = self.env['mos.grni'].create({'as_of': fields.Date.today()})
        report.action_build()
        self.assertAlmostEqual(report.line_ids.filtered(lambda l: l.order_id == po).received_value, 10000.0)
