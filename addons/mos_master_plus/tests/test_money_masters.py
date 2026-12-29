from datetime import date

from odoo import Command
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMoneyMasters(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.supplier = env['res.partner'].create({'name': 'Terms Co', 'supplier_rank': 1, 'mos_payment_terms_days': 45, 'mos_vat_pct': 15.0, 'mos_wht_pct': 2.0})
        cls.product = env['product.product'].create({'name': 'Term wheat', 'type': 'consu', 'is_storable': True, 'uom_id': env.ref('uom.product_uom_kgm').id})

    def _invoice(self):
        order = self.env['purchase.order'].create(
            {'partner_id': self.supplier.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 1000, 'price_unit': 10.0})]}
        )
        order.button_confirm()
        return self.env['mos.supplier.invoice'].create(
            {'supplier_id': self.supplier.id, 'supplier_ref': 'T-1', 'purchase_id': order.id, 'invoice_date': '2026-01-20', 'product_id': self.product.id, 'qty': 1000, 'unit_price': 10.0}
        )

    def test_the_due_date_follows_the_suppliers_terms(self):
        """FR-MD-006: days counted from the invoice date (the other two bases are not built)."""
        self.assertEqual(self._invoice().due_date, date(2026, 3, 6))

    def test_vat_and_withholding_on_an_invoice(self):
        """FR-MD-007: rates come from the records, not the code (thresholds and effective dates are not built)."""
        invoice = self._invoice()
        self.assertEqual((invoice.net_amount, invoice.vat_amount, invoice.wht_amount, invoice.payable_amount), (10000.0, 1500.0, 200.0, 11300.0))

    def test_tonnes_and_kilograms_convert(self):
        """FR-MD-001: same-dimension units convert by their factors."""
        kg, tonne = self.env.ref('uom.product_uom_kgm'), self.env.ref('uom.product_uom_ton')
        self.assertEqual(tonne._compute_quantity(1.0, kg), 1000.0)
