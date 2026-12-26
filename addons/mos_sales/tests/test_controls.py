from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import SalesCommon


@tagged('post_install', '-at_install')
class TestSalesControls(SalesCommon):
    """What an order may promise, what a truck may take out, and what the customer is charged."""

    def _line(self, order):
        return order.order_line[:1]

    def _confirmed(self, **kw):
        order = self._order(**kw)
        order.with_user(self.rep).action_confirm()
        return order

    def _dispatched(self, order, loaded=None):
        delivery = self._truck(order, loaded=loaded)
        delivery.with_user(self.rep).action_dispatch()
        return delivery

    def _deposit(self, order, amount):
        return self.env['mos.receipt'].with_user(self.cashier).create({'customer_id': order.partner_id.id, 'sale_id': order.id, 'amount': amount, 'method': 'transfer', 'reference': 'DEP'})

    # -- what the customer is charged ----------------------------------------------------------------------
    def test_the_discount_of_the_order_line_reaches_the_invoice(self):
        order = self._order(qty=10000, price=1.0)
        self._line(order).discount = 10.0
        order.with_user(self.rep).action_confirm()
        invoice = self._dispatched(order).invoice_id
        self.assertEqual(invoice.net_amount, 9000.0)
        self.assertEqual(invoice.gross_amount, 10350.0)

    # -- credit --------------------------------------------------------------------------------------------
    def test_splitting_an_order_does_not_get_round_the_limit(self):
        """Two orders of 9,200 each fit a limit of 10,000 on their own; together they do not (BR-SAL-01)."""
        small = self.env['res.partner'].create({'name': 'Two Orders Shop', 'mos_credit_limit': 10000, 'mos_credit_mode': 'block'})
        first = self._confirmed(qty=8000, price=1.0, customer=small)
        self.assertEqual(small._mos_open_orders_value(), 9200.0)
        second = self._order(qty=8000, price=1.0, customer=small)
        self.assertTrue(second.mos_credit_exceeded)
        self.assertEqual(second.mos_exposure, 18400.0)
        with self.assertRaises(UserError):
            second.with_user(self.rep).action_confirm()
        # Once delivered, the invoice counts instead: the same money is not counted twice.
        self._dispatched(first)
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(small._mos_open_orders_value(), 0.0)
        self.assertEqual(second.mos_exposure, 18400.0)

    def test_the_limit_is_checked_again_when_the_goods_are_released(self):
        order = self._confirmed(qty=8000, price=1.0)
        self.customer.mos_credit_limit = 5000
        delivery = self.env['mos.delivery.order'].with_user(self.rep).create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-1001'})
        with self.assertRaisesRegex(UserError, 'cannot be released'):
            delivery.action_release()
        self.customer.mos_credit_limit = 50000
        delivery.action_release()
        self.assertEqual(delivery.state, 'released')

    def test_a_customer_on_hold_gets_no_order_and_no_goods(self):
        order = self._confirmed(qty=1000)
        self.customer.mos_credit_hold = True
        with self.assertRaises(UserError):
            self._order(qty=1).with_user(self.rep).action_confirm()
        delivery = self.env['mos.delivery.order'].with_user(self.rep).create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-1002'})
        with self.assertRaises(UserError):
            delivery.action_release()
        self.customer.mos_credit_hold = False
        delivery.action_release()

    def test_a_long_overdue_invoice_sends_the_next_order_for_approval(self):
        self.customer.write({'mos_customer_terms_days': 10, 'mos_overdue_block_days': 5})
        invoice = self._dispatched(self._confirmed(qty=1000, price=1.0)).invoice_id
        self.assertEqual(invoice.due_date, invoice.date + timedelta(days=10))
        self.assertFalse(self._order(qty=1000).mos_credit_exceeded)
        self.env.flush_all()
        today = fields.Date.context_today(self.env['mos.receipt'])
        self.env.cr.execute('UPDATE mos_customer_invoice SET due_date = %s WHERE id = %s', [today - timedelta(days=5), invoice.id])
        self.env.invalidate_all()
        self.assertFalse(self._order(qty=1000).mos_credit_exceeded, 'five days late is still allowed')
        self.env.cr.execute('UPDATE mos_customer_invoice SET due_date = %s WHERE id = %s', [today - timedelta(days=6), invoice.id])
        self.env.invalidate_all()
        late = self._order(qty=1000)
        self.assertTrue(late.mos_credit_exceeded)
        self.assertIn('overdue', late.mos_credit_reason.lower())

    # -- several trucks, several products ------------------------------------------------------------------
    def test_an_order_goes_out_on_as_many_trucks_as_it_needs(self):
        order = self._confirmed(qty=30000)
        first = self._dispatched(order, loaded=15000 + 20000)
        self.assertEqual(first.invoice_id.qty, 20000)
        second = self._truck(order, loaded=15000 + 9900, plate='AA-8888')
        self.assertEqual(second.ordered_qty, 10000, 'the second truck is told what is left')
        second.with_user(self.rep).action_dispatch()
        self.assertEqual(second.invoice_id.qty, 9900)
        third = self.env['mos.delivery.order'].with_user(self.rep).create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-3'})
        with self.assertRaises(UserError):
            third.action_release()  # 100 kg short of 10,000 is within the tolerance: the order is closed
        self.assertEqual(first.ordered_qty, 30000, 'what the first truck was released for does not change')
        self.assertEqual(sum(order.picking_ids.filtered(lambda p: p.state == 'done').move_ids.mapped('quantity')), 29900)

    def test_the_second_truck_cannot_take_what_the_first_already_took(self):
        order = self._confirmed(qty=20000)
        one, two = self._truck(order, loaded=15000 + 20000), self._truck(order, loaded=15000 + 20000, plate='AA-8888')
        one.with_user(self.rep).action_dispatch()
        with self.assertRaises(UserError):
            two.with_user(self.rep).action_dispatch()

    def test_each_product_of_an_order_leaves_with_its_own_delivery(self):
        bran = self.env['product.product'].create({'name': 'Bran', 'type': 'consu', 'is_storable': True, 'uom_id': self.flour.uom_id.id})
        self.env['stock.quant'].sudo()._update_available_quantity(bran, self.site.warehouse_id.lot_stock_id, 5000)
        order = self._order(qty=10000, price=1.0)
        order.write({'order_line': [Command.create({'product_id': bran.id, 'product_uom_qty': 4000, 'price_unit': 0.5})]})
        order.with_user(self.rep).action_confirm()
        Delivery = self.env['mos.delivery.order'].with_user(self.rep)
        one = Delivery.create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-1'})
        two = Delivery.create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-2'})
        self.assertEqual((one.product_id, one.ordered_qty), (self.flour, 10000))
        self.assertEqual((two.product_id, two.ordered_qty), (bran, 4000))
        for delivery, net in ((one, 10000), (two, 4000)):
            delivery.action_release()
            visit = delivery.visit_id.with_user(self.guard)
            visit.action_arrive()
            visit.action_start_weighing()
            visit.ticket_id.record_first(15000.0)
            visit.ticket_id.record_second(15000.0 + net)
            visit.ticket_id.with_user(self.verifier).verify_blind(15000.0, 15000.0 + net)
            delivery.action_dispatch()
        self.assertEqual((one.invoice_id.product_id, one.invoice_id.net_amount), (self.flour, 10000.0))
        self.assertEqual((two.invoice_id.product_id, two.invoice_id.net_amount), (bran, 2000.0))

    # -- deposits ------------------------------------------------------------------------------------------
    def test_a_deposit_order_leaves_only_when_paid_and_the_deposit_settles_its_invoice(self):
        order = self._order(qty=10000, price=1.0)
        order.mos_payment_condition = 'advance'
        order.with_user(self.rep).action_confirm()
        delivery = self.env['mos.delivery.order'].with_user(self.rep).create({'sale_id': order.id, 'site_id': self.site.id, 'plate': 'AA-1'})
        with self.assertRaisesRegex(UserError, 'before delivery'):
            delivery.action_release()
        self._deposit(order, 6000)
        with self.assertRaises(UserError):
            delivery.action_release()
        self._deposit(order, 6000)
        invoice = self._dispatched(order).invoice_id
        self.assertEqual((invoice.gross_amount, invoice.paid_amount, invoice.balance), (11500.0, 11500.0, 0.0))
        self.assertEqual(sorted(order.mos_deposit_ids.mapped('unallocated')), [0.0, 500.0])
        self.env.flush_all()
        self.assertEqual(self.env['mos.customer.balance'].search([('customer_id', '=', self.customer.id)]).balance, -500.0)

    def test_an_advance_is_set_off_by_hand_and_a_reversal_undoes_it(self):
        invoice = self._dispatched(self._confirmed(qty=10000, price=1.0)).invoice_id
        advance = self.env['mos.receipt'].with_user(self.cashier).create({'customer_id': self.customer.id, 'amount': 4000, 'method': 'transfer'})
        with self.assertRaises(UserError):
            advance.with_user(self.rep).action_allocate()
        advance.with_user(self.cashier).action_allocate()
        self.assertEqual((invoice.balance, advance.unallocated), (7500.0, 0.0))
        with self.assertRaises(UserError):
            advance.with_user(self.cashier).action_allocate()  # nothing left
        with self.assertRaises(UserError):
            advance.allocation_ids.sudo().write({'amount': 1})
        with self.assertRaises(UserError):
            advance.allocation_ids.sudo().unlink()
        self.env.flush_all()
        self.assertEqual(self.env['mos.customer.balance'].search([('customer_id', '=', self.customer.id)]).balance, 7500.0, 'the advance is not counted twice')
        finance = new_test_user(self.env, login='s_fin3', groups='mos_approvals.group_mos_finance_manager')
        advance.with_user(finance).action_reverse('Transfer was returned')
        self.assertEqual(invoice.balance, 11500.0)

    def test_a_deposit_belongs_to_the_customer_of_its_order(self):
        order = self._confirmed(qty=1000)
        other = self.env['res.partner'].create({'name': 'Somebody else'})
        with self.assertRaises(UserError):
            self.env['mos.receipt'].with_user(self.cashier).create({'customer_id': other.id, 'sale_id': order.id, 'amount': 10, 'method': 'transfer'})

    # -- cash sales ----------------------------------------------------------------------------------------
    def test_a_cash_sale_leaves_the_gate_only_when_it_is_paid(self):
        order = self._order(qty=1000, price=1.0)
        order.mos_payment_condition = 'cash'
        order.with_user(self.rep).action_confirm()
        delivery = self._dispatched(order)
        visit = delivery.visit_id.with_user(self.guard)
        with self.assertRaisesRegex(UserError, 'not paid'):
            visit.action_clear_exit()
        self.env['mos.receipt'].with_user(self.cashier).create({'customer_id': self.customer.id, 'invoice_id': delivery.invoice_id.id, 'amount': 1150, 'method': 'transfer'})
        self.env['ir.config_parameter'].sudo().set_bool('mos_sales.cash_needs_fiscal_receipt', True)
        with self.assertRaisesRegex(UserError, 'fiscal'):
            visit.action_clear_exit()
        delivery.invoice_id.fiscal_receipt_ref = 'FS-1'
        visit.action_clear_exit()

    def test_a_credit_sale_leaves_unpaid(self):
        delivery = self._dispatched(self._confirmed(qty=1000))
        delivery.visit_id.with_user(self.guard).action_clear_exit()
