from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged('post_install', '-at_install')
class TestApprovals(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env
        cls.buyer = new_test_user(env, login='ap_buyer', groups='purchase.group_purchase_user,mos_core.group_mos_user')
        cls.dept1 = new_test_user(env, login='ap_dept1', groups='mos_approvals.group_mos_dept_manager,purchase.group_purchase_user')
        cls.dept2 = new_test_user(env, login='ap_dept2', groups='mos_approvals.group_mos_dept_manager')
        cls.fin = new_test_user(env, login='ap_fin', groups='mos_approvals.group_mos_finance_manager')
        cls.gm = new_test_user(env, login='ap_gm', groups='mos_approvals.group_mos_general_manager')
        cls.supplier = env['res.partner'].create({'name': 'Grain Co', 'supplier_rank': 1})
        cls.product = env['product.product'].create({'name': 'Wheat', 'type': 'consu', 'is_storable': True, 'standard_price': 1})
        g = env.ref
        Rule = env['mos.approval.rule']
        # 0 to 50,000: the department manager. Above 50,000: the department manager, then finance (who may escalate to the GM).
        Rule.create({'doc_type': 'purchase.order', 'sequence': 10, 'amount_from': 0, 'group_id': g('mos_approvals.group_mos_dept_manager').id, 'sla_hours': 4})
        Rule.create({'doc_type': 'purchase.order', 'sequence': 20, 'amount_from': 50000.01, 'group_id': g('mos_approvals.group_mos_finance_manager').id, 'fallback_group_id': g('mos_approvals.group_mos_general_manager').id})

    def _po(self, amount, user=None):
        user = user or self.buyer
        return self.env['purchase.order'].with_user(user).create(
            {'partner_id': self.supplier.id, 'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 1, 'price_unit': amount})]}
        )

    def _step(self, po, user):
        return po.mos_approval_request_id.step_ids.filtered(lambda s: s.state == 'pending').with_user(user)

    def test_small_order_needs_one_approval_and_cannot_be_confirmed_before(self):
        po = self._po(20000)
        self.assertTrue(po._mos_approval_required())
        with self.assertRaises(UserError):
            po.with_user(self.buyer).button_confirm()
        po.action_mos_submit_approval()
        self.assertEqual(po.mos_approval_state, 'pending')
        request = po.mos_approval_request_id
        self.assertEqual(len(request.step_ids), 1)
        self._step(po, self.dept1).action_approve('ok')
        self.assertEqual(po.mos_approval_state, 'approved')
        po.with_user(self.buyer).button_confirm()
        self.assertEqual(po.state, 'purchase')

    def test_large_order_runs_stages_in_order(self):
        po = self._po(80000)
        po.action_mos_submit_approval()
        request = po.mos_approval_request_id
        self.assertEqual(request.step_ids.mapped('sequence'), [1, 2])
        with self.assertRaises(AccessError):
            self._step(po, self.fin).action_approve()  # not their turn: stage 2 is still waiting, stage 1 is pending for dept
        self._step(po, self.dept1).action_approve()
        self.assertEqual(po.mos_approval_state, 'pending')
        self._step(po, self.fin).action_approve()
        self.assertEqual(po.mos_approval_state, 'approved')
        self.assertEqual(request.state, 'approved')

    def test_nobody_approves_their_own_document_or_two_stages(self):
        # The submitter is also a department manager: segregation of duties leaves nobody for stage 1.
        manager_buyer = new_test_user(self.env, login='ap_both', groups='mos_approvals.group_mos_dept_manager,purchase.group_purchase_user')
        self.dept1.group_ids -= self.env.ref('mos_approvals.group_mos_dept_manager')
        self.dept2.group_ids -= self.env.ref('mos_approvals.group_mos_dept_manager')
        po = self._po(10000, manager_buyer)
        with self.assertRaises(UserError):
            po.with_user(manager_buyer).action_mos_submit_approval()
        self.assertEqual(po.mos_approval_state, 'none')
        self.assertFalse(self.env['mos.approval.request'].search([('res_id', '=', po.id)]))

    def test_same_person_cannot_approve_two_stages(self):
        both = new_test_user(self.env, login='ap_dual', groups='mos_approvals.group_mos_dept_manager,mos_approvals.group_mos_finance_manager')
        self.fin.group_ids -= self.env.ref('mos_approvals.group_mos_finance_manager')  # only 'both' can do stage 2
        po = self._po(80000)
        po.action_mos_submit_approval()
        self._step(po, both).action_approve()  # stage 1
        with self.assertRaises(AccessError):
            self._step(po, both).action_approve()  # stage 2: the same person
        self.assertEqual(po.mos_approval_state, 'pending')

    def test_reject_and_return_need_a_comment_and_close_the_request(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(UserError):
            self._step(po, self.dept1).action_reject('')
        self._step(po, self.dept1).action_return('Wrong price')
        self.assertEqual(po.mos_approval_state, 'returned')
        self.assertEqual(po.mos_approval_request_id.state, 'returned')
        po.action_mos_submit_approval()  # a returned document can go round again, as a new request
        self.assertEqual(po.mos_approval_state, 'pending')
        self._step(po, self.dept2).action_reject('Not needed')
        self.assertEqual(po.mos_approval_state, 'rejected')

    def test_history_is_immutable(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        request = po.mos_approval_request_id
        step = self._step(po, self.dept1)
        step.action_approve('fine')
        decided = request.step_ids[0]
        with self.assertRaises(UserError):
            decided.sudo().write({'comment': 'changed'})
        with self.assertRaises(UserError):
            decided.sudo().unlink()
        with self.assertRaises(UserError):
            request.sudo().unlink()
        with self.assertRaises(UserError):
            request.sudo().write({'amount': 1})

    def test_delegation_lets_a_delegate_decide_on_behalf(self):
        po = self._po(10000)
        stand_in = new_test_user(self.env, login='ap_stand_in', groups='mos_core.group_mos_user')
        self.env['mos.approval.delegation'].with_user(self.dept1).create(
            {'delegate_id': stand_in.id, 'date_to': fields.Datetime.now() + timedelta(days=3), 'doc_type': 'purchase.order', 'max_amount': 20000}
        )
        self.env['mos.approval.delegation'].with_user(self.dept2).create(
            {'delegate_id': stand_in.id, 'date_to': fields.Datetime.now() + timedelta(days=3), 'doc_type': 'purchase.order', 'max_amount': 20000}
        )
        po.action_mos_submit_approval()
        step = self._step(po, stand_in)
        self.assertTrue(step, 'the delegate sees the task')
        step.action_approve('covering')
        decided = po.mos_approval_request_id.step_ids[0]
        self.assertEqual(decided.decided_by_id, stand_in)
        self.assertIn(decided.on_behalf_of_id, self.dept1 | self.dept2)

    def test_delegation_respects_its_ceiling(self):
        stand_in = new_test_user(self.env, login='ap_ceiling', groups='mos_core.group_mos_user')
        for manager in (self.dept1, self.dept2):
            self.env['mos.approval.delegation'].with_user(manager).create(
                {'delegate_id': stand_in.id, 'date_to': fields.Datetime.now() + timedelta(days=3), 'max_amount': 5000}
            )
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(AccessError):
            self._step(po, stand_in).action_approve()

    def _escalate(self, step):
        self.env.flush_all()  # a pending due date would otherwise be written over the one set here
        self.env.cr.execute('UPDATE mos_approval_step SET due_at = %s WHERE id = %s', [fields.Datetime.now() - timedelta(hours=1), step.id])
        self.env.invalidate_all()
        self.env['mos.approval.step']._cron_escalate()
        self.assertTrue(step.sudo().escalated)

    def test_a_delegation_does_not_get_round_segregation_of_duties(self):
        """The person who raised the order, and the one who approved the stage before, stay excluded when somebody hands them his approvals."""
        both = new_test_user(self.env, login='ap_stage1', groups='mos_approvals.group_mos_dept_manager')
        for user in (self.buyer, both):
            self.env['mos.approval.delegation'].with_user(self.fin).create({'delegate_id': user.id, 'date_to': fields.Datetime.now() + timedelta(days=3)})
        self.env['mos.approval.delegation'].with_user(self.dept1).create({'delegate_id': self.buyer.id, 'date_to': fields.Datetime.now() + timedelta(days=3)})
        po = self._po(80000)
        # Submitted by a colleague: the buyer created the order but is not its requester.
        colleague = new_test_user(self.env, login='ap_colleague', groups='purchase.group_purchase_user,mos_core.group_mos_user')
        po.with_user(colleague).action_mos_submit_approval()
        step = po.sudo().mos_approval_request_id.step_ids[0]
        self.assertNotIn(self.buyer, step.eligible_user_ids)
        with self.assertRaises(AccessError):
            step.with_user(self.buyer).action_approve('my own order')
        step.with_user(both).action_approve('first stage')
        second = po.sudo().mos_approval_request_id.step_ids[1]
        self.assertNotIn(both, second.eligible_user_ids)
        with self.assertRaises(AccessError):
            second.with_user(both).action_approve('second stage, for finance')
        second.with_user(self.fin).action_approve()
        self.assertEqual(po.mos_approval_state, 'approved')

    def test_escalation_does_not_reach_the_creator_of_the_document(self):
        self.buyer.group_ids += self.env.ref('mos_approvals.group_mos_general_manager')
        colleague = new_test_user(self.env, login='ap_colleague2', groups='purchase.group_purchase_user,mos_core.group_mos_user')
        po = self._po(80000)
        po.with_user(colleague).action_mos_submit_approval()
        self._step(po.sudo(), self.dept1).action_approve()
        step = po.sudo().mos_approval_request_id.step_ids[1]
        self._escalate(step)
        self.assertNotIn(self.buyer, step.eligible_user_ids)
        with self.assertRaises(AccessError):
            step.with_user(self.buyer).action_approve()

    def test_a_delegation_made_after_escalation_keeps_the_fallback_role(self):
        po = self._po(80000)
        po.action_mos_submit_approval()
        self._step(po.sudo(), self.dept1).action_approve()
        step = po.sudo().mos_approval_request_id.step_ids[1]
        self._escalate(step)
        self.env['mos.approval.delegation'].with_user(self.dept1).create({'delegate_id': self.dept2.id, 'date_to': fields.Datetime.now() + timedelta(days=1)})
        self.assertIn(self.gm, step.eligible_user_ids)

    def _approved(self, amount):
        po = self._po(amount)
        po.action_mos_submit_approval()
        self._step(po, self.dept1).action_approve()
        self.assertEqual(po.mos_approval_state, 'approved')
        return po

    def test_an_approval_covers_only_what_was_approved(self):
        """Approve a small order, then raise its price, add a line or change the supplier: each has to be approved again."""
        other = self.env['res.partner'].create({'name': 'Other Grain Co', 'supplier_rank': 1})
        changes = (
            lambda po: po.order_line.write({'price_unit': 40000}),
            lambda po: po.write({'order_line': [Command.create({'product_id': self.product.id, 'product_qty': 1, 'price_unit': 5})]}),
            lambda po: po.write({'partner_id': other.id}),
            lambda po: po.order_line.write({'price_unit': 10}),
        )
        for change in changes:
            po = self._approved(20000)
            change(po.with_user(self.buyer))
            with self.assertRaisesRegex(UserError, 'approv'):
                po.with_user(self.buyer).button_confirm()
        unchanged = self._approved(20000)
        unchanged.order_line.write({'price_unit': 20000, 'name': 'Wheat, delivered'})
        unchanged.with_user(self.buyer).button_confirm()
        self.assertEqual(unchanged.state, 'purchase')

    def test_the_lines_of_a_waiting_order_are_locked_too(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(UserError):
            po.order_line.with_user(self.buyer).write({'price_unit': 1})
        with self.assertRaises(UserError):
            self.env['purchase.order.line'].with_user(self.buyer).create({'order_id': po.id, 'product_id': self.product.id, 'product_qty': 1, 'price_unit': 1})

    def test_an_approval_does_not_cover_a_higher_amount(self):
        po = self._approved(20000)
        po.mos_approval_request_id.invalidate_recordset()
        self.env.cr.execute('UPDATE mos_approval_request SET amount = 100 WHERE id = %s', [po.mos_approval_request_id.id])
        po.mos_approval_request_id.invalidate_recordset()
        with self.assertRaisesRegex(UserError, 'approved for'):
            po.with_user(self.buyer).button_confirm()

    def test_overdue_step_escalates_to_the_fallback_role(self):
        po = self._po(80000)
        po.action_mos_submit_approval()
        self._step(po, self.dept1).action_approve()
        step = self.env['mos.approval.step'].sudo().search([('request_id', '=', po.mos_approval_request_id.id), ('state', '=', 'pending')])
        self.assertEqual(len(step), 1)
        self.assertNotIn(self.gm, step.eligible_user_ids)
        self.env.cr.execute('UPDATE mos_approval_step SET due_at = %s WHERE id = %s', [fields.Datetime.now() - timedelta(hours=1), step.id])
        step.invalidate_recordset()
        self.env['mos.approval.step']._cron_escalate()
        step.invalidate_recordset()
        self.assertTrue(step.escalated)
        self.assertIn(self.gm, step.eligible_user_ids)
        self._step(po, self.gm).action_approve('escalated approval')
        self.assertEqual(po.mos_approval_state, 'approved')

    def test_bulk_approval_only_where_the_rule_allows_it(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(UserError):
            self._step(po, self.dept1).action_bulk_approve()
        self.env['mos.approval.rule'].search([('sequence', '=', 10)]).write({'allow_bulk': True})
        po2 = self._po(11000)
        po2.action_mos_submit_approval()
        steps = self.env['mos.approval.step'].with_user(self.dept1).search([('state', '=', 'pending'), ('request_id.doc_name', '=', po2.display_name)])
        steps.action_bulk_approve()
        self.assertEqual(po2.mos_approval_state, 'approved')

    def test_recall_by_the_submitter_only(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(AccessError):
            po.mos_approval_request_id.with_user(self.dept1).action_recall()
        po.mos_approval_request_id.with_user(self.buyer).action_recall()
        self.assertEqual(po.mos_approval_state, 'cancelled')
        self.assertEqual(po.mos_approval_request_id.state, 'cancelled')

    def test_submitted_order_is_locked_while_it_waits(self):
        po = self._po(10000)
        po.action_mos_submit_approval()
        with self.assertRaises(UserError):
            po.write({'partner_id': self.env['res.partner'].create({'name': 'Other'}).id})

    # -- the "I agree" statements (FR-PLT-025) ---------------------------------------------------------------------
    def test_attestation_is_off_until_it_is_switched_on(self):
        po = self._po(20000)
        self.assertIsNone(po.action_mos_submit_approval(), 'submitted at once, no dialog')
        self.assertFalse(po.mos_approval_request_id.submit_attestation)

    def test_submitter_must_agree_and_the_statement_is_kept(self):
        self.env['ir.config_parameter'].sudo().set_str('mos_approvals.require_attestation', 'True')
        po = self._po(20000)
        dialog = po.action_mos_submit_approval()
        self.assertEqual(dialog['res_model'], 'mos.approval.submit')
        self.assertEqual(po.mos_approval_state, 'none', 'nothing happened yet')
        wizard = self.env['mos.approval.submit'].with_user(self.buyer).create({'res_model': 'purchase.order', 'res_id': po.id})
        with self.assertRaises(UserError):
            wizard.action_confirm()  # the box is not ticked
        wizard.agree = True
        wizard.action_confirm()
        self.assertEqual(po.mos_approval_state, 'pending')
        self.assertIn('complete and correct', po.mos_approval_request_id.submit_attestation)

    def test_approver_must_agree_to_approve_but_not_to_reject(self):
        self.env['ir.config_parameter'].sudo().set_str('mos_approvals.require_attestation', 'True')
        self.env['ir.config_parameter'].sudo().set_str('mos_approvals.attestation_approve', 'I checked the prices.')
        po = self._po(20000)
        po.with_context(mos_attestation='x').action_mos_submit_approval()
        step = self._step(po, self.dept1)
        with self.assertRaises(UserError):
            step.action_approve('ok')  # no statement given
        wizard = self.env['mos.approval.decide'].with_user(self.dept1).create({'step_id': step.id, 'outcome': 'approved'})
        self.assertTrue(wizard.attestation_required)
        self.assertEqual(wizard.attestation_text, 'I checked the prices.')
        with self.assertRaises(UserError):
            wizard.action_confirm()
        wizard.agree = True
        wizard.action_confirm()
        self.assertEqual(po.mos_approval_state, 'approved')
        self.assertEqual(po.mos_approval_request_id.step_ids.attestation, 'I checked the prices.')
        other = self._po(20000)
        other.with_context(mos_attestation='x').action_mos_submit_approval()
        self._step(other, self.dept1).action_reject('too dear')  # rejecting needs no statement
        self.assertEqual(other.mos_approval_state, 'rejected')

    def test_bulk_approval_is_off_while_statements_are_required(self):
        self.env['ir.config_parameter'].sudo().set_str('mos_approvals.require_attestation', 'True')
        po = self._po(20000)
        po.with_context(mos_attestation='x').action_mos_submit_approval()
        with self.assertRaises(UserError):
            self._step(po, self.dept1).action_bulk_approve()
