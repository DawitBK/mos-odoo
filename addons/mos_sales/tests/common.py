from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user


class SalesCommon(TransactionCase):
    """A mill with flour in stock, a customer with credit and one person in each role."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        warehouse = env['stock.warehouse'].search([], limit=1)
        cls.site = env['mos.site'].create({'name': 'Mill', 'code': 'SMILL', 'warehouse_id': warehouse.id})

        def user(login, groups):
            u = new_test_user(env, login=login, groups=groups)
            u.mos_site_ids = [Command.set(cls.site.ids)]
            return u

        cls.rep = user('s_rep', 'mos_sales.group_mos_sales_rep')
        cls.guard = user('s_guard', 'mos_gate.group_mos_gate_guard')
        cls.verifier = user('s_ver', 'mos_gate.group_mos_gate_verifier')
        cls.cashier = user('s_cash', 'mos_sales.group_mos_sales_cashier')
        cls.cashier2 = user('s_cash2', 'mos_sales.group_mos_sales_cashier')
        cls.manager = user('s_mgr', 'mos_approvals.group_mos_general_manager')
        cls.flour = env['product.product'].create(
            {'name': 'Bread flour', 'type': 'consu', 'is_storable': True, 'uom_id': env.ref('uom.product_uom_kgm').id, 'list_price': 1.0, 'standard_price': 0.5}
        )
        env['stock.quant'].sudo()._update_available_quantity(cls.flour, warehouse.lot_stock_id, 100000)
        cls.customer = env['res.partner'].create({'name': 'Bakery Chain', 'mos_credit_limit': 1000000, 'mos_credit_mode': 'block'})

    def _order(self, qty=20000, price=0.8, customer=None):
        order = self.env['sale.order'].with_user(self.rep).create(
            {
                'partner_id': (customer or self.customer).id,
                'warehouse_id': self.site.warehouse_id.id,
                'order_line': [Command.create({'product_id': self.flour.id, 'product_uom_qty': qty, 'price_unit': price})],
            }
        )
        return order

    def _truck(self, order, tare=15000.0, loaded=None, plate='AA-7777'):
        delivery = self.env['mos.delivery.order'].with_user(self.rep).create({'sale_id': order.id, 'site_id': self.site.id, 'plate': plate, 'driver_name': 'Abel'})
        delivery.action_release()
        visit = delivery.visit_id.with_user(self.guard)
        self.assertEqual(visit.state, 'expected')
        visit.action_arrive()
        visit.action_start_weighing()
        ticket = visit.ticket_id
        loaded = loaded if loaded is not None else tare + order.order_line.product_uom_qty
        ticket.record_first(tare)
        ticket.record_second(loaded)
        ticket.with_user(self.verifier).verify_blind(tare, loaded)
        return delivery
