from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user


class PayablesCommon(TransactionCase):
    """A supplier, the three people of the payables desk, and received orders to bill."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.clerk = new_test_user(env, login='pay_clerk', groups='mos_payables.group_mos_ap_clerk')
        cls.cashier = new_test_user(env, login='pay_cashier', groups='mos_payables.group_mos_cashier')
        cls.fin = new_test_user(env, login='pay_fin', groups='mos_approvals.group_mos_finance_manager')
        cls.supplier = env['res.partner'].create({'name': 'Highland Union', 'supplier_rank': 1, 'mos_vat_pct': 15.0, 'mos_wht_pct': 2.0})
        cls.product = env['product.product'].create(
            {'name': 'Durum', 'type': 'consu', 'is_storable': True, 'uom_id': env.ref('uom.product_uom_kgm').id, 'standard_price': 10}
        )
        cls.account = env['mos.paying.account'].create({'name': 'Main bank', 'kind': 'bank'})

    def _received_po(self, qty=40000, price=10.0, received=40000):
        po = self.env['purchase.order'].create(
            {'partner_id': self.supplier.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': qty, 'price_unit': price})]}
        )
        po.button_confirm()
        picking = po.picking_ids
        picking.move_ids.write({'quantity': received, 'picked': True})
        picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids).button_validate()
        return po

    def _invoice(self, po, qty, price, ref='INV-001'):
        return self.env['mos.supplier.invoice'].with_user(self.clerk).create(
            {'supplier_id': self.supplier.id, 'supplier_ref': ref, 'purchase_id': po.id, 'product_id': self.product.id, 'qty': qty, 'unit_price': price}
        )

    def _payable(self, ref='INV-100', qty=40000):
        inv = self._invoice(self._received_po(qty=qty, received=qty), qty, 10.0, ref=ref)
        inv.action_match()
        return inv
