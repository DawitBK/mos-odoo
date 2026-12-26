from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPermissionChanges(TransactionCase):
    def test_a_revoked_approver_is_refused_on_the_next_call(self):
        """FR-PLT-014: no sign-out is needed for a role to be taken away."""
        env = self.env
        buyer = new_test_user(env, login='pc_buyer', groups='purchase.group_purchase_user,mos_core.group_mos_user')
        manager = new_test_user(env, login='pc_manager', groups='mos_approvals.group_mos_dept_manager,purchase.group_purchase_user')
        group = env.ref('mos_approvals.group_mos_dept_manager')
        env['mos.approval.rule'].create({'doc_type': 'purchase.order', 'sequence': 1, 'amount_from': 0, 'group_id': group.id})
        supplier = env['res.partner'].create({'name': 'Permission Co', 'supplier_rank': 1})
        product = env['product.product'].create({'name': 'Permission item', 'type': 'consu'})
        order = env['purchase.order'].with_user(buyer).create(
            {'partner_id': supplier.id, 'order_line': [Command.create({'product_id': product.id, 'product_qty': 1, 'price_unit': 100})]}
        )
        order.action_mos_submit_approval()
        step = order.mos_approval_request_id.step_ids.with_user(manager)
        manager.write({'group_ids': [Command.unlink(group.id)]})
        with self.assertRaises(AccessError):
            step.action_approve()
        self.assertEqual(order.mos_approval_state, 'pending')
