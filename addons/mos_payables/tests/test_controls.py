from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from .common import PayablesCommon


@tagged('post_install', '-at_install')
class TestPayablesControls(PayablesCommon):
    """What stops the mill paying twice, paying too much, or paying another way than was approved."""

    def _voucher(self, *invoices, **values):
        return self.env['mos.payment.voucher'].with_user(self.clerk).create(
            {'supplier_id': self.supplier.id, 'line_ids': [Command.create({'invoice_id': inv.id}) for inv in invoices], **values}
        )

    def _receive_more(self, po, qty):
        picking = po.picking_ids.filtered(lambda p: p.state not in ('done', 'cancel'))
        picking.move_ids.write({'quantity': qty, 'picked': True})
        picking.with_context(skip_backorder=True).button_validate()

    # -- the match (FR-AP-002..005, BR-AP-01) ---------------------------------------------------------------------------
    def test_the_same_goods_cannot_be_billed_twice_under_two_invoice_numbers(self):
        po = self._received_po()
        first = self._invoice(po, 40000, 10.0, ref='T-1')
        first.action_match()
        second = self._invoice(po, 40000, 10.0, ref='T-2')
        second.action_match()
        self.assertEqual((first.state, second.match_state, second.state), ('payable', 'exception', 'draft'))
        self.assertEqual((second.line_ids.billed_before_qty, second.qty_variance), (40000, 40000))
        with self.assertRaises(UserError):
            second.action_debit_excess()  # there is nothing left to pay on it
        first.action_cancel()
        second.action_match()
        self.assertEqual(second.state, 'payable', 'a cancelled invoice gives its goods back')

    def test_one_invoice_for_each_truck_of_an_order_matches(self):
        po = self.env['purchase.order'].create({'partner_id': self.supplier.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 50000, 'price_unit': 10.0})]})
        po.button_confirm()
        self._receive_more(po, 20000)
        one = self._invoice(po, 20000, 10.0, ref='TR-1')
        one.action_match()
        self._receive_more(po, 30000)
        two = self._invoice(po, 30000, 10.0, ref='TR-2')
        two.action_match()
        self.assertEqual((one.state, two.state, two.qty_variance), ('payable', 'payable', 0))

    def test_an_invoice_for_part_of_the_goods_matches_and_the_rest_can_be_billed_later(self):
        po = self._received_po()
        part = self._invoice(po, 15000, 10.0, ref='PT-1')
        part.action_match()
        rest = self._invoice(po, 25000, 10.0, ref='PT-2')
        rest.action_match()
        over = self._invoice(po, 1000, 10.0, ref='PT-3')
        over.action_match()
        self.assertEqual((part.state, rest.state, over.state), ('payable', 'payable', 'draft'))

    def test_goods_debited_back_are_not_counted_as_billed(self):
        po = self._received_po(qty=50000, received=38000)
        billed = self._invoice(po, 40000, 10.0, ref='DB-1')
        billed.action_match()
        billed.action_debit_excess()
        self.assertEqual(billed.line_ids.debited_qty, 2000)
        other = self._invoice(po, 1, 10.0, ref='DB-2')
        other.action_match()
        self.assertEqual(other.match_state, 'exception', '38,000 received and 38,000 billed: nothing is left')

    def test_the_excess_is_debited_only_once(self):
        inv = self._invoice(self._received_po(received=38000), 40000, 10.0)
        inv.action_match()
        inv.action_debit_excess()
        with self.assertRaises(UserError):
            inv.action_debit_excess()
        self.assertEqual(len(inv.debit_note_ids), 1)

    def test_a_price_below_the_order_is_held_too(self):
        inv = self._invoice(self._received_po(), 40000, 9.5)
        inv.action_match()
        self.assertEqual(inv.match_state, 'exception')
        near = self._invoice(self._received_po(), 40000, 9.95, ref='NEAR')
        near.action_match()
        self.assertEqual(near.state, 'payable', 'half a percent is inside the one percent tolerance')

    def test_an_amount_tolerance_holds_a_small_percentage_of_a_large_invoice(self):
        self.env['ir.config_parameter'].sudo().set_float('mos_payables.tolerance_price_amount', 1000.0)
        inv = self._invoice(self._received_po(), 40000, 10.05)  # half a percent, 2,000 in money
        inv.action_match()
        self.assertEqual(inv.match_state, 'exception')

    def test_a_matched_invoice_cannot_change(self):
        inv = self._payable()
        for change in (lambda: inv.line_ids.write({'unit_price': 99.0}), lambda: inv.write({'vat_pct': 0.0}), lambda: inv.write({'line_ids': [Command.clear()]})):
            with self.assertRaises(UserError):
                change()
        self.assertEqual(inv.net_amount, 400000.0)

    def test_an_approved_variance_cannot_be_changed_before_it_is_accepted(self):
        self.env['mos.approval.rule'].create({'doc_type': 'mos.supplier.invoice', 'amount_from': 0, 'group_id': self.env.ref('mos_approvals.group_mos_finance_manager').id})
        inv = self._invoice(self._received_po(), 40000, 10.5)
        inv.action_match()
        inv.action_mos_submit_approval()
        with self.assertRaises(UserError):
            inv.line_ids.write({'unit_price': 20.0})
        inv.mos_approval_request_id.step_ids.with_user(self.fin).action_approve('market price')
        with self.assertRaises(UserError):
            inv.line_ids.write({'unit_price': 20.0})

    # -- the voucher and the payment (FR-AP-007, 008, 013, 015) -----------------------------------------------------------
    def test_the_payment_uses_the_approved_method(self):
        voucher = self._voucher(self._payable())
        self.assertEqual(voucher.method, 'transfer')
        voucher.action_submit()
        cash = self.env['mos.paying.account'].create({'name': 'Cash box', 'kind': 'cash'})
        Payment = self.env['mos.payment'].with_user(self.cashier)
        with self.assertRaises(UserError):
            Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': cash.id, 'method': 'cash'})
        with self.assertRaises(UserError):
            voucher.write({'method': 'cash'})  # approved for a transfer
        with self.assertRaises(UserError):
            Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': cash.id})  # a transfer does not leave from a cash box
        self.assertEqual(Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': self.account.id}).method, 'transfer')

    def test_a_submitted_voucher_keeps_its_invoices(self):
        voucher = self._voucher(self._payable(ref='KEEP-1', qty=10000))
        other = self._payable(ref='KEEP-2', qty=10000)
        voucher.action_submit()
        with self.assertRaises(UserError):
            self.env['mos.payment.voucher.line'].with_user(self.clerk).create({'voucher_id': voucher.id, 'invoice_id': other.id})
        with self.assertRaises(UserError):
            voucher.line_ids.with_user(self.clerk).unlink()

    def test_a_cash_box_pays_no_more_than_its_limit(self):
        cash = self.env['mos.paying.account'].create({'name': 'Cash box', 'kind': 'cash', 'payment_limit': 5000})
        voucher = self._voucher(self._payable(), method='cash')
        voucher.action_submit()
        Payment = self.env['mos.payment'].with_user(self.cashier)
        with self.assertRaises(UserError):
            Payment.create({'voucher_id': voucher.id, 'amount': 5000.01, 'account_id': cash.id, 'method': 'cash'})
        Payment.create({'voucher_id': voucher.id, 'amount': 5000, 'account_id': cash.id, 'method': 'cash'})

    def test_a_bank_reference_is_used_once_for_an_account(self):
        voucher = self._voucher(self._payable())
        voucher.action_submit()
        Payment = self.env['mos.payment'].with_user(self.cashier)
        Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': self.account.id, 'reference': 'FT_100'})
        with self.assertRaises(UserError):
            Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': self.account.id, 'reference': 'ft_100 '})
        Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': self.account.id, 'reference': 'FTX100'})  # not a wildcard
        other = self.env['mos.paying.account'].create({'name': 'Second bank', 'kind': 'bank'})
        Payment.create({'voucher_id': voucher.id, 'amount': 1000, 'account_id': other.id, 'reference': 'FT_100'})

    def test_a_cheque_can_carry_a_later_date_and_ages_from_it(self):
        book = self.env['mos.cheque.book'].create({'account_id': self.account.id, 'prefix': 'PD', 'first_no': 1, 'last_no': 2})
        voucher = self._voucher(self._payable(), method='cheque')
        voucher.action_submit()
        later = fields.Date.today() + timedelta(days=20)
        pay = self.env['mos.payment'].with_user(self.cashier).create(
            {'voucher_id': voucher.id, 'amount': 1000, 'account_id': self.account.id, 'method': 'cheque', 'cheque_book_id': book.id, 'cheque_date': later}
        )
        self.assertEqual((pay.date, pay.cheque_leaf_id.issued_on), (fields.Date.context_today(pay), later))
        with self.assertRaises(UserError):
            pay.cheque_leaf_id.action_clear(fields.Date.today())

    def test_withholding_starts_at_the_threshold_of_the_whole_invoice(self):
        self.env['ir.config_parameter'].sudo().set_float('mos_payables.wht_threshold', 20000.0)
        small = self._invoice(self._received_po(qty=1999, received=1999), 1999, 10.0, ref='W-1')
        large = self._invoice(self._received_po(qty=2000, received=2000), 2000, 10.0, ref='W-2')
        self.assertEqual((small.wht_amount, large.wht_amount), (0.0, 400.0))
        self.env['ir.config_parameter'].sudo().set_float('mos_payables.wht_threshold', 0.0)
        small.line_ids.write({'qty': 1998})
        self.assertEqual(small.wht_amount, 0.0, 'an invoice keeps the threshold it was captured under')

    # -- segregation of duties (BR-AP-05, SOD-03, 04, 05) -----------------------------------------------------------------
    def test_the_buyer_and_the_receiver_cannot_approve_the_payment(self):
        manager = self.env.ref('mos_approvals.group_mos_finance_manager')
        self.env['mos.approval.rule'].create({'doc_type': 'mos.payment.voucher', 'amount_from': 0, 'group_id': manager.id})
        buyer, receiver = self.clerk.copy({'login': 'sod_buyer'}), self.clerk.copy({'login': 'sod_receiver'})
        (buyer | receiver).write({'group_ids': [Command.link(manager.id), Command.link(self.env.ref('purchase.group_purchase_manager').id), Command.link(self.env.ref('stock.group_stock_user').id)]})
        po = self.env['purchase.order'].with_user(buyer).create({'partner_id': self.supplier.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 100, 'price_unit': 10.0})]})
        po.button_confirm()
        picking = po.picking_ids.with_user(receiver)
        picking.move_ids.write({'quantity': 100, 'picked': True})
        picking.button_validate()
        self.assertEqual(picking.mos_received_by_id, receiver)
        inv = self._invoice(po, 100, 10.0, ref='SOD-1')
        inv.action_match()
        voucher = self._voucher(inv)
        voucher.action_submit()
        step = voucher.mos_approval_request_id.step_ids
        self.assertIn(self.fin, step.eligible_user_ids)
        self.assertFalse(step.eligible_user_ids & (buyer | receiver))
        for user in (buyer, receiver):
            with self.assertRaises(Exception):
                step.with_user(user).action_approve('ok')
        step.with_user(self.fin).action_approve('ok')
        self.assertEqual(voucher.state, 'approved')

    @mute_logger('odoo.sql_db')
    def test_an_invoice_is_on_one_live_voucher(self):
        inv = self._payable()
        self._voucher(inv)
        with self.assertRaises(IntegrityError), self.env.cr.savepoint():
            self._voucher(inv)
